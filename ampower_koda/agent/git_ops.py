# Copyright (c) 2026, Ambibuzz Technologies LLP and contributors
# Git and GitHub operations for the agent — all functions accept explicit parameters

import base64
import hashlib
import importlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import requests as http_requests

import frappe

from ampower_koda.agent.errors import log_agent_error


def worktree_signature(repo_root: str) -> str:
    """Hash the full working-tree content vs HEAD to detect net file changes.

    Uses content diffs (not just file names) so a follow-up that patches a file
    already in the changed set is still detected. Includes untracked file
    contents so newly created files count too.
    """
    parts = []
    # Full content diff of tracked files (staged + unstaged) against HEAD.
    ok, out = run_git(["diff", "HEAD"], cwd=repo_root)
    if ok and out:
        parts.append(out)

    # Untracked files: include their contents, not just their names.
    ok, untracked = run_git(["ls-files", "--others", "--exclude-standard"], cwd=repo_root)
    if ok and untracked:
        for rel in sorted(untracked.splitlines()):
            rel = rel.strip()
            if not rel:
                continue
            parts.append(f"\n### UNTRACKED {rel}\n")
            try:
                with open(os.path.join(repo_root, rel), "r", encoding="utf-8", errors="replace") as fh:
                    parts.append(fh.read())
            except OSError:
                parts.append(f"(unreadable: {rel})")

    payload = "\n".join(parts)
    return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()


def bench_apps_dir() -> str:
    """The bench's ``apps`` folder."""
    return os.path.dirname(os.path.dirname(frappe.get_app_path("frappe")))


def make_importable(app_name: str) -> None:
    """Let this process import an app that was added to the bench after the process started.

    Python reads the installed apps' paths only at startup, so workers and web
    processes that were already running cannot find a newer app by themselves.
    """
    if not app_name.isidentifier() or app_name in sys.modules:
        return
    spec = importlib.util.find_spec(app_name)
    if spec and spec.origin:
        return
    app_folder = os.path.join(bench_apps_dir(), app_name)
    if os.path.isfile(os.path.join(app_folder, app_name, "__init__.py")):
        sys.path.append(app_folder)
        importlib.invalidate_caches()


def get_repo_root(app_name: str) -> str:
    """
    Identifies the root directory of the Git repository for a given app. 
    This is the base path for all Git operations.
    """
    if not app_name:
        frappe.throw("Target App Name is required")
    make_importable(app_name)
    app_path = frappe.get_app_path(app_name)
    return os.path.dirname(app_path)


#: The user[:password]@ part of any URL, e.g. https://x-access-token:TOKEN@github.com.
_URL_CREDENTIALS = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s@]+@")

#: ``git clean`` arguments that keep every ``.koda/`` directory: its config and
#: regression tests are meant to be committed, so they are no longer ignored.
KODA_CLEAN_EXCLUDES = ("-e", ".koda/")


def redact(text: str, secrets=()) -> str:
    """Remove URL credentials and each known secret value from text.

    Every log message, exception text and returned output of a git command goes
    through this, so a token cannot reach the Error Log, the UI or a realtime event.
    """
    text = _URL_CREDENTIALS.sub(r"\1***@", str(text or ""))
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _token_env(token: str) -> tuple[dict, tuple[str, ...]]:
    """Environment that authenticates HTTPS git requests to GitHub with ``token``.

    The token travels as an http.extraHeader set through GIT_CONFIG_* variables
    (git 2.31+), so it is never part of the command line that the operating
    system shows to other processes. Returns the environment and the secret
    forms (raw and base64) to redact.
    """
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
    }
    return env, (token, basic)


def run_git(cmd: list[str], cwd: str | None = None, *, env: dict | None = None,
            secrets=(), timeout: int = 120) -> tuple[bool, str]:
    """
    Executes a Git command in the specified directory.
    Returns a success flag and the combined output of the command.
    Output and log messages are redacted (see ``redact``) on every path.
    """
    try:
        result = subprocess.run(
            ["git"] + cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        out = ((result.stdout or "").strip() + "\n" + (result.stderr or "").strip()).strip()
        return result.returncode == 0, redact(out, secrets)
    except subprocess.TimeoutExpired:
        log_agent_error("Agent Git: command timeout",
                        redact(f"cmd={' '.join(cmd)}\ncwd={cwd}", secrets))
        return False, "Git command timed out"
    except Exception as e:
        log_agent_error(
            "Agent Git: command failed",
            redact(f"cmd={' '.join(cmd)}\ncwd={cwd}\n{e}\n{frappe.get_traceback()}", secrets),
        )
        return False, redact(str(e), secrets)


def _parse_github_repo(url: str) -> tuple[str, str] | None:
    """Parse GitHub URL to owner and repo. Returns (owner, repo) or None."""
    m = re.match(r"https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if m:
        return m.group(1), m.group(2).rstrip("/")
    m = re.match(r"git@github\.com:([^/]+)/([^/]+?)(?:\.git)?$", url)
    if m:
        return m.group(1), m.group(2)
    return None


def github_access_problem(repo_url: str, token: str) -> str:
    """Why this URL and token cannot be used with GitHub, or "" when they look usable."""
    if not repo_url:
        return "GitHub URL not provided"

    token = (token or "").strip()
    if not token:
        return "GitHub token not provided in the Agent Request"

    # Safety check: if it looks like a URL, it's definitely not a token
    if token.startswith("http"):
        # Help the user by pointing out the likely mistake
        return (
            f"Invalid GitHub token: The token field seems to contain a URL ('{redact(token[:30])}...'). "
            "Please ensure you enter a valid Personal Access Token (PAT) in the 'GitHub Token' field."
        )

    if not _parse_github_repo(repo_url):
        return f"Invalid GitHub URL: {redact(repo_url)}"
    return ""


def is_checkout_of(folder: str, repo_url: str) -> bool:
    """True if one of the remotes of the git checkout in ``folder`` is this GitHub repository."""
    wanted = _parse_github_repo(repo_url)
    if not wanted or not os.path.exists(os.path.join(folder, ".git")):
        return False
    ok, out = run_git_stdout(["config", "--get-regexp", r"^remote\..*\.url$"], cwd=folder)
    if not ok:
        return False
    wanted = tuple(part.lower() for part in wanted)
    for line in out.splitlines():
        remote_url = _URL_CREDENTIALS.sub(r"\1", line.partition(" ")[2].strip())
        found = _parse_github_repo(remote_url)
        if found and tuple(part.lower() for part in found) == wanted:
            return True
    return False


#: A full clone of a large app takes longer than other git commands.
CLONE_TIMEOUT = 600


def clone_app(app_name: str, repo_url: str, token: str, base_branch: str) -> tuple[bool, str]:
    """Clone the app's GitHub repository into the bench's ``apps`` folder.

    The clone is made in a temporary folder and moved into place only once it
    is complete and contains the app. The token is given to git alone: it is
    not saved in the clone.
    """
    problem = github_access_problem(repo_url, token)
    if problem:
        return False, problem
    owner, repo = _parse_github_repo(repo_url)

    destination = os.path.join(bench_apps_dir(), app_name)
    if os.path.lexists(destination):
        return False, f"{destination} already exists"

    env, secrets = _token_env(token.strip())
    temporary = tempfile.mkdtemp(prefix=".koda-clone-", dir=bench_apps_dir())
    checkout = os.path.join(temporary, app_name)
    try:
        ok, out = run_git(
            ["clone", "--quiet", f"--branch={base_branch}", f"https://github.com/{owner}/{repo}.git", checkout],
            cwd=temporary, env=env, secrets=secrets, timeout=CLONE_TIMEOUT,
        )
        if not ok:
            return False, f"Could not clone branch '{base_branch}' of {owner}/{repo}: {out}"

        if not os.path.isfile(os.path.join(checkout, app_name, "hooks.py")):
            found = [name for name in sorted(os.listdir(checkout))
                     if os.path.isfile(os.path.join(checkout, name, "hooks.py"))]
            hint = f" It contains: {', '.join(found)}." if found else " It is not a Frappe app."
            return False, f"{owner}/{repo} does not contain an app named '{app_name}'.{hint}"

        os.rename(checkout, destination)
        return True, destination
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def update_checkout(folder: str, repo_url: str, token: str, branch: str) -> str:
    """Bring the checked-out ``branch`` up to date with GitHub. Returns why that cannot be done, or "".

    The branch is only ever moved forward: local commits are never dropped.
    The caller has checked the URL and token, and that ``branch`` is checked
    out without changes.
    """
    owner, repo = _parse_github_repo(repo_url)
    env, secrets = _token_env(token.strip())
    # By URL: the remote that matches the repository can have any name.
    ok, out = run_git(
        ["fetch", "--quiet", "--no-tags", f"https://github.com/{owner}/{repo}.git", f"refs/heads/{branch}"],
        cwd=folder, env=env, secrets=secrets, timeout=CLONE_TIMEOUT,
    )
    if not ok:
        return f"Could not get branch '{branch}' of {owner}/{repo} to compare it with: {out}"

    ok, out = run_git_stdout(["rev-list", "--left-right", "--count", "HEAD...FETCH_HEAD"], cwd=folder)
    if not ok:
        return f"Could not compare branch '{branch}' with GitHub."
    only_here, only_on_github = (int(count) for count in out.split())
    if only_here:
        return f"Its branch '{branch}' has {only_here} commit(s) that are not on GitHub. Push them first."
    if only_on_github:
        ok, out = run_git(["merge", "--quiet", "--ff-only", "FETCH_HEAD"], cwd=folder)
        if not ok:
            return f"Could not update branch '{branch}' to the version on GitHub: {out}"
    return ""


def configure_git_identity(
    app_name: str,
    git_user_name: str = "AI Agent",
    git_user_email: str = "ai-agent@ampower.com",
) -> tuple[bool, str]:
    """
    Configures the local Git identity for the repository. 
    This ensures that all commits made by the agent are clearly attributed.
    """
    name = (git_user_name or "AI Agent").strip()
    email = (git_user_email or "ai-agent@ampower.com").strip()
    root = get_repo_root(app_name)
    ok1, out1 = run_git(["config", "user.name", name], cwd=root)
    ok2, out2 = run_git(["config", "user.email", email], cwd=root)
    if not ok1 or not ok2:
        return False, f"git config failed: {out1} {out2}"
    return True, f"{name} <{email}>"


def create_branch(app_name: str, branch_name: str, base_branch: str = "main") -> tuple[bool, str]:
    """
    Creates and switches to a new working branch starting from the base branch.
    This provides a safe sandbox for the agent's changes.
    """
    root = get_repo_root(app_name)
    start = base_branch
    fetched, _ = run_git(["fetch", "origin", base_branch], cwd=root)
    remote_base = f"origin/{base_branch}"
    if fetched and run_git(["rev-parse", "--verify", "--quiet", f"{remote_base}^{{commit}}"], cwd=root)[0]:
        # Branch from the fetched remote base when the local base is missing or
        # only behind it. A local base with commits of its own is kept as is.
        has_local, _ = run_git(["rev-parse", "--verify", "--quiet", f"{base_branch}^{{commit}}"], cwd=root)
        behind, _ = run_git(["merge-base", "--is-ancestor", base_branch, remote_base], cwd=root)
        if not has_local or behind:
            start = remote_base
    # --no-track: the working branch must not pull from, or push to, the base.
    ok, out = run_git(["checkout", "--no-track", "-b", branch_name, start], cwd=root)
    if not ok:
        return False, f"Failed to create branch '{branch_name}' from '{start}': {out}"
    return ok, out


def commit_changes(app_name: str, message: str, git_user_name: str = "AI Agent", git_user_email: str = "ai-agent@ampower.com") -> tuple[bool, str]:
    """
    Stages all modified and new files and records them in a new commit.
    This finalizes the implementation phase on the local machine.
    """
    root = get_repo_root(app_name)

    ok, out = configure_git_identity(app_name, git_user_name, git_user_email)
    if not ok:
        return False, out

    ok, out = run_git(["add", "-A"], cwd=root)
    if not ok:
        return False, out
    ok, out = run_git(["status", "--short"], cwd=root)
    if not ok:
        return False, f"git status failed: {out}"
    if not out.strip():
        return False, "No changes to commit"
    ok, out = run_git(["commit", "-m", message], cwd=root)
    return ok, out


def ignored_regression_tests(app_name: str) -> list[str]:
    """Regression tests under the app's .koda/tests that git ignores, so no commit carries them.

    Koda's own marker no longer ignores them; a repository rule (e.g. `.koda/`
    in the root .gitignore) still can, and deploy reports that rather than
    overriding the team's rule.
    """
    root = get_repo_root(app_name)
    tests = os.path.join(frappe.get_app_path(app_name), ".koda", "tests")
    if not os.path.isdir(tests):
        return []
    ok, out = run_git_stdout(["ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--",
                              os.path.relpath(tests, root).replace(os.sep, "/")], cwd=root)
    if not ok:
        return []
    return [p for p in out.split("\0") if p and "__pycache__" not in p.split("/")]


def push_branch(app_name: str, branch_name: str, repo_url: str, token: str) -> tuple[bool, str]:
    """
    Uploads the local branch to the remote GitHub repository
    using the provided credentials. The token is scrubbed from
    any returned output to prevent it from leaking into logs or
    realtime events.
    """
    problem = github_access_problem(repo_url, token)
    if problem:
        return False, problem
    owner, repo = _parse_github_repo(repo_url)

    # The URL carries no credentials: the token goes in the environment.
    remote = f"https://github.com/{owner}/{repo}.git"
    root = get_repo_root(app_name)
    env, secrets = _token_env(token.strip())
    return run_git(["push", remote, branch_name], cwd=root, env=env, secrets=secrets)


def create_pull_request(
    title: str,
    body: str,
    head_branch: str,
    repo_url: str,
    token: str,
    base_branch: str = "main",
) -> tuple[bool, str, str | None, int | None]:
    """
    Uses the GitHub API to create a new Pull Request for the pushed branch. 
    This is the final step in the agent's collaborative workflow.
    """

    if not token or not repo_url:
        return False, "GitHub token or repo URL not provided", None, None
    parsed = _parse_github_repo(repo_url)
    if not parsed:
        return False, f"Invalid GitHub URL: {repo_url}", None, None
    owner, repo = parsed
    api_url = f"https://api.github.com/repos/{owner}/{repo}/pulls"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json",
        "Content-Type": "application/json",
    }
    payload = {
        "title": title,
        "body": body,
        "head": head_branch,
        "base": base_branch,
    }
    try:
        resp = http_requests.post(api_url, headers=headers, json=payload, timeout=30)
        data = resp.json()
        if resp.status_code == 201:
            pr_url = data.get("html_url")
            pr_number = data.get("number")
            return True, "PR created", pr_url, pr_number
        msg = data.get("message", resp.text)
        return False, msg, None, None
    except Exception as e:
        log_agent_error(
            "Agent Git: create pull request",
            redact(f"repo={repo_url}\n{e}\n{frappe.get_traceback()}", (token,)),
        )
        return False, redact(str(e), (token,)), None, None


def get_pull_request(repo_url: str, token: str, number: int) -> tuple[bool, dict | str]:
    """Fetch one pull request from the GitHub API: (True, data) or (False, reason)."""
    parsed = _parse_github_repo(repo_url or "")
    if not (token and parsed and number):
        return False, "GitHub token, repo URL or PR number not available"
    owner, repo = parsed
    try:
        resp = http_requests.get(
            f"https://api.github.com/repos/{owner}/{repo}/pulls/{int(number)}",
            headers={"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"},
            timeout=30,
        )
        data = resp.json()
        if resp.status_code == 200 and isinstance(data, dict):
            return True, data
        return False, str(data.get("message", resp.text) if isinstance(data, dict) else resp.text)
    except Exception as e:
        log_agent_error("Agent Git: get pull request",
                        redact(f"repo={repo_url}\n{e}\n{frappe.get_traceback()}", (token,)))
        return False, redact(str(e), (token,))


def generate_branch_name(request_name: str, branch_prefix: str = "ai-agent/", app_name: str = "") -> str:
    """
    Generates a unique and safe Git branch name based on the request.
    If the name is already taken, it appends a version suffix to avoid conflicts.
    """
    prefix = (branch_prefix or "ai-agent/").strip()
    safe = re.sub(r"[^a-zA-Z0-9-]", "-", request_name).strip("-")
    base_name = f"{prefix}{safe}"

    if not app_name:
        return base_name

    try:
        root = get_repo_root(app_name)
    except Exception as e:
        log_agent_error(
            "Agent Git: generate branch name",
            f"app={app_name}\n{e}\n{frappe.get_traceback()}",
        )
        return base_name

    # Local and remote-tracking names both count: a pushed branch whose local
    # copy was deleted must not be reused. refs/remotes/<remote>/ is stripped.
    ok, local = run_git_stdout(["for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads"], cwd=root)
    ok_remote, remote = run_git_stdout(["for-each-ref", "--format=%(refname:lstrip=3)", "refs/remotes"], cwd=root)
    if not (ok and ok_remote):
        return base_name

    existing = {b.strip() for b in (local + "\n" + remote).splitlines() if b.strip()}
    if base_name not in existing:
        return base_name

    for v in range(100):
        candidate = f"{base_name}_v{v}"
        if candidate not in existing:
            return candidate

    return base_name


def get_current_branch(app_name: str) -> str:
    """
    Identifies the name of the branch that is currently active in the repository.
    """
    root = get_repo_root(app_name)
    ok, out = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root)
    return out.strip() if ok else ""


def run_git_stdout(cmd: list[str], cwd: str | None = None) -> tuple[bool, str]:
    """Run git and return stdout only (stderr excluded — suitable for diff parsing)."""
    try:
        result = subprocess.run(
            ["git"] + cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=120,
        )
        return result.returncode == 0, (result.stdout or "")
    except subprocess.TimeoutExpired:
        log_agent_error("Agent Git: stdout command timeout", redact(f"cmd={' '.join(cmd)}\ncwd={cwd}"))
        return False, ""
    except Exception as e:
        log_agent_error(
            "Agent Git: stdout command failed",
            redact(f"cmd={' '.join(cmd)}\ncwd={cwd}\n{e}\n{frappe.get_traceback()}"),
        )
        return False, ""


def branch_exists(app_name: str, branch_name: str) -> bool:
    """Return True if the given branch or ref exists in the repo."""
    if not branch_name:
        return False
    root = get_repo_root(app_name)
    ok, out = run_git_stdout(["rev-parse", "--verify", branch_name], cwd=root)
    return ok and bool(out.strip())


def list_changed_files(
    app_name: str, base_branch: str, branch_name: str
) -> tuple[bool, list[dict]]:
    """
    List files changed between base_branch and branch_name.
    Returns ([{"status": "M|A|D|R", "path": "relative/path"}, ...]).
    """
    if not branch_name:
        return False, []
    root = get_repo_root(app_name)
    base = (base_branch or "main").strip()
    ok, out = run_git_stdout(
        ["diff", "--name-status", base, branch_name],
        cwd=root,
    )
    if not ok:
        return False, []

    files = []
    for line in out.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0][0].upper()
        path = parts[-1].strip()
        if path:
            files.append({"status": status, "path": path})
    return True, files


def diff_file(
    app_name: str, base_branch: str, branch_name: str, file_path: str
) -> tuple[bool, str]:
    """Return unified diff for a single file between base and branch (untruncated)."""
    if not branch_name or not file_path:
        return False, ""
    root = get_repo_root(app_name)
    base = (base_branch or "main").strip()
    ok, out = run_git_stdout(
        ["diff", base, branch_name, "--", file_path],
        cwd=root,
    )
    return ok, out


def checkout_base(app_name: str, base_branch: str = "main") -> tuple[bool, str]:
    """
    Discards all uncommitted changes and returns the repository to its 
    base branch. This is the primary 'reset' tool for the user.
    Also pulls the latest changes from remote after switching branches.
    """
    root = get_repo_root(app_name)

    ok, out = run_git(["reset", "--hard", "HEAD"], cwd=root)
    if not ok:
        return False, f"git reset --hard failed: {out}"
    # No -x: ignored files (node_modules, a gitignored .env) are not changes to
    # discard, and -x wiped them with every reset. .koda/ holds the app's Koda
    # config and regression tests, which are not ignored but are not discarded either.
    ok, out = run_git(["clean", "-fd", *KODA_CLEAN_EXCLUDES], cwd=root)
    if not ok:
        return False, f"git clean failed: {out}"

    current = get_current_branch(app_name)
    if current == base_branch:
        done = f"Already on {base_branch}"
    else:
        ok, out = run_git(["checkout", base_branch], cwd=root)
        if not ok:
            return False, f"checkout {base_branch} failed: {out}"
        done = f"Checked out {base_branch}"

    if not run_git(["remote", "get-url", "origin"], cwd=root)[0]:
        return True, f"{done}; no 'origin' remote, so nothing was pulled"
    # --ff-only: a diverged base fails here instead of leaving a merge or conflicts.
    ok, out = run_git(["pull", "--ff-only", "origin", base_branch], cwd=root)
    if not ok:
        return False, f"{done}, but pulling origin/{base_branch} failed: {out}"
    return True, f"{done}, pulled latest"


def list_worktree_changes(app_name: str, base_branch: str) -> tuple[bool, list[dict]]:
    """
    List files that differ between base_branch and the current working tree:
    committed, staged and unstaged edits plus untracked (not ignored) files.
    Only meaningful while the request branch is checked out.
    Returns (ok, [{"status": "M|A|D|...", "path": "relative/path"}, ...]).
    """
    root = get_repo_root(app_name)
    base = (base_branch or "main").strip()
    # -z keeps paths with spaces or non-ASCII names unquoted; --no-renames
    # reports a rename as its delete and its add, one path per entry.
    ok, out = run_git_stdout(["diff", "--name-status", "--no-renames", "-z", base], cwd=root)
    if not ok:
        return False, []
    files = []
    fields = out.split("\0")
    for i in range(0, len(fields) - 1, 2):
        status, path = fields[i].strip(), fields[i + 1]
        if status and path:
            files.append({"status": status[0].upper(), "path": path})

    ok, out = run_git_stdout(["ls-files", "--others", "--exclude-standard", "-z"], cwd=root)
    if ok:
        files.extend({"status": "A", "path": path} for path in out.split("\0") if path)
    return True, files


def diff_worktree_file(app_name: str, base_branch: str, file_path: str) -> tuple[bool, str]:
    """Return the unified diff of one file from base_branch to the working tree (untruncated).

    An untracked file has no base or index entry, so it is diffed against /dev/null.
    """
    if not file_path:
        return False, ""
    root = get_repo_root(app_name)
    base = (base_branch or "main").strip()
    ok, out = run_git_stdout(["diff", "--no-renames", base, "--", file_path], cwd=root)
    if not ok or out.strip():
        return ok, out

    ok, untracked = run_git_stdout(
        ["ls-files", "--others", "--exclude-standard", "--", file_path], cwd=root
    )
    if not ok or not untracked.strip():
        return True, ""
    cmd = ["diff", "--no-index", "--", "/dev/null", file_path]
    try:
        # --no-index exits 1 when the files differ, which is the expected case here.
        result = subprocess.run(["git"] + cmd, cwd=root, capture_output=True, text=True, timeout=120)
        return result.returncode in (0, 1), (result.stdout or "")
    except subprocess.TimeoutExpired:
        log_agent_error("Agent Git: stdout command timeout", f"cmd={' '.join(cmd)}\ncwd={root}")
        return False, ""
    except Exception as e:
        log_agent_error(
            "Agent Git: stdout command failed",
            f"cmd={' '.join(cmd)}\ncwd={root}\n{e}\n{frappe.get_traceback()}",
        )
        return False, ""
