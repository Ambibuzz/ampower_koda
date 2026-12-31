# Copyright (c) 2026, Ambibuzz Technologies LLP and contributors
# Gets a request's target app from GitHub when the bench does not have it.
"""The same work as ``bench get-app``, with two differences.

Only git receives the GitHub token: pip and yarn run code from the repository
and its dependencies, and ``bench get-app`` would pass the token on to them.
And services are not reloaded, because that would kill the job doing this.

The app is not installed on a site here: see install_app.
"""

import importlib
import importlib.metadata
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from urllib.parse import urlsplit
from urllib.request import url2pathname

import frappe
from frappe.utils.synchronization import filelock

from ampower_koda.agent.atomic import atomic_write, read_bytes
from ampower_koda.agent.git_ops import (
    bench_apps_dir,
    clone_app,
    github_access_problem,
    is_checkout_of,
    make_importable,
    redact,
    run_git_stdout,
    update_checkout,
)
from ampower_koda.agent.tools import command_environment

INSTALL_STEP_TIMEOUT = 600
#: How long a request waits while another one is getting an app.
LOCK_TIMEOUT = 600
#: Held while the bench's list of apps changes.
BENCH_APPS_LOCK = "koda-get-app"


def is_on_bench(app_name: str) -> bool:
    return app_name in frappe.get_all_apps(with_internal_apps=False)


def fetch_problem(app_name: str, repo_url: str, token: str) -> str:
    """Why the app cannot be fetched, as far as can be told without contacting GitHub; "" if nothing is wrong."""
    # The name becomes a folder and a Python package.
    if not (app_name.isascii() and app_name.isidentifier()):
        return f"'{app_name}' is not a valid app name. Use the app's Python name, e.g. my_app."
    return github_access_problem(repo_url, token)


def ensure_app_on_bench(app_name: str, *, repo_url: str, token: str, base_branch: str, show_step) -> None:
    """Clone and set up the app unless the bench already has it. Raises when it cannot be done.

    ``show_step`` is called with a short message before each slow step.
    """
    if not app_name or is_on_bench(app_name):
        return
    problem = fetch_problem(app_name, repo_url, token)
    if problem:
        raise ValueError(f"App '{app_name}' is not on this bench and cannot be fetched: {problem}")

    with filelock(BENCH_APPS_LOCK, is_global=True, timeout=LOCK_TIMEOUT):
        # Another request may have fetched it while this one waited.
        if is_on_bench(app_name):
            return

        app_folder = os.path.join(bench_apps_dir(), app_name)
        cloned_now = False
        if os.path.lexists(app_folder):
            # Left by an interrupted run, or cloned by hand: finish setting it up.
            show_step(f"App '{app_name}' has a folder on this bench. Comparing it with GitHub...")
            problem = _make_folder_current(app_folder, repo_url, token, base_branch)
            if problem:
                raise ValueError(
                    f"App '{app_name}' is not registered on this bench, but {app_folder} exists. {problem} "
                    "Correct this or move the folder away, then start again. Nothing was installed."
                )
        else:
            show_step(f"App '{app_name}' is not on this bench. Getting it from GitHub...")
            cloned_now, result = clone_app(app_name, repo_url, token, base_branch)
            if not cloned_now:
                raise RuntimeError(f"Could not get app '{app_name}'. {result}")

        try:
            _set_up(app_name, app_folder, show_step)
        except Exception:
            # Start clean next time, so a fix pushed to GitHub is picked up.
            if cloned_now:
                shutil.rmtree(app_folder, ignore_errors=True)
            raise

    show_step(f"App '{app_name}' was added to this bench.")


def _make_folder_current(app_folder: str, repo_url: str, token: str, base_branch: str) -> str:
    """Bring a folder that is already there to the code the request asks for. Returns why that cannot be done, or "".

    The folder can hold someone's work, so nothing in it is ever discarded.
    """
    if not is_checkout_of(app_folder, repo_url):
        return "It is not a checkout of the request's repository. The GitHub Repo URL may be wrong."

    on_a_branch, branch = run_git_stdout(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=app_folder)
    if not on_a_branch:
        return f"It has no branch checked out. The request needs branch '{base_branch}'."
    if branch.strip() != base_branch:
        return f"It is on branch '{branch.strip()}', and the request needs branch '{base_branch}'."

    status_read, status = run_git_stdout(["status", "--porcelain", "--untracked-files=no"], cwd=app_folder)
    if not status_read:
        return "Its uncommitted changes could not be read."
    if status.strip():
        return f"It has uncommitted changes:\n{status.rstrip()}\n"
    untracked = sorted(path for path in _untracked_paths(app_folder) if not _is_made_by_an_install(path))
    if untracked:
        return f"It has files that are not in git: {', '.join(untracked[:10])}."

    problem = update_checkout(app_folder, repo_url, token, base_branch)
    if problem:
        return problem
    # The folder of a repository can have another name than the app in it. Listed on the
    # bench under the wrong name, it would make bench commands fail on every site.
    app_name = os.path.basename(app_folder)
    if not os.path.isfile(os.path.join(app_folder, app_name, "hooks.py")):
        return f"It does not contain an app named '{app_name}'."
    return ""


def _is_made_by_an_install(path: str) -> bool:
    folders = path.split("/")
    if "/public/dist/" in path:
        return True
    # Building an app can import it, and not every app ignores the __pycache__ this leaves.
    return any(name in ("node_modules", "__pycache__") or name.endswith(".egg-info") for name in folders)


def _set_up(app_name: str, app_folder: str, show_step) -> None:
    """Install the app's dependencies, then register it on the bench."""
    environment = command_environment()
    with new_files_hidden_from_git(app_folder):
        show_step(f"Installing Python packages for '{app_name}'...")
        _run_step(_pip_install_command(app_folder), app_folder, environment)

        if os.path.isfile(os.path.join(app_folder, "package.json")):
            show_step(f"Installing JavaScript packages for '{app_name}'...")
            yarn = shutil.which("yarn", path=environment.get("PATH")) or "yarn"
            # --pure-lockfile: yarn.lock belongs to the app's authors.
            _run_step([yarn, "install", "--check-files", "--pure-lockfile"], app_folder, environment)

    importlib.invalidate_caches()
    make_importable(app_name)
    # Last, because an app listed here is taken to be complete.
    _register(app_name)


def _pip_install_command(app_folder: str) -> list[str]:
    arguments = ["install", "--quiet", "--upgrade", "-e", app_folder]
    if importlib.util.find_spec("pip"):
        return [sys.executable, "-m", "pip", *arguments]
    # Benches created with uv have no pip in their environment.
    return ["uv", "pip", *arguments, "--python", sys.executable]


def _run_step(command: list[str], folder: str, environment: dict) -> None:
    shown = " ".join(command)
    try:
        result = subprocess.run(
            command,
            cwd=folder,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=INSTALL_STEP_TIMEOUT,
        )
    except FileNotFoundError:
        raise RuntimeError(f"`{command[0]}` is not installed on this server.") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"`{shown}` did not finish within {INSTALL_STEP_TIMEOUT} seconds.") from None
    if result.returncode != 0:
        output = redact(f"{result.stdout}\n{result.stderr}".strip())
        raise RuntimeError(f"`{shown}` failed (exit {result.returncode}):\n{output[-2000:]}")


def packages_installed_from(app_folder: str) -> list[str]:
    """The Python packages that were installed from this folder with ``pip install -e``.

    An app's package can have another name than the app, and a package with the
    app's name can be an unrelated one. Only the folder identifies it.
    """
    # Another process may have installed or removed packages since this worker started.
    importlib.invalidate_caches()
    wanted = os.path.realpath(app_folder)
    names = set()
    for package in importlib.metadata.distributions():
        source_folder = _editable_source_folder(package)
        if source_folder and os.path.realpath(source_folder) == wanted:
            names.add(package.metadata["Name"])
    return sorted(names)


def _editable_source_folder(package: importlib.metadata.Distribution) -> str:
    """The folder an editable package was installed from, or "" for any other package."""
    try:
        record = json.loads(package.read_text("direct_url.json") or "{}")
    except ValueError:
        return ""
    if not record.get("dir_info", {}).get("editable"):
        return ""
    source = urlsplit(record.get("url", ""))
    if source.scheme != "file":
        return ""
    return url2pathname(source.path)


def uninstall_packages(package_names: list[str]) -> None:
    """Remove packages from the bench's Python environment. Their dependencies stay: other apps may use them."""
    if importlib.util.find_spec("pip"):
        command = [sys.executable, "-m", "pip", "uninstall", "--yes", *package_names]
    else:
        command = ["uv", "pip", "uninstall", *package_names, "--python", sys.executable]
    _run_step(command, bench_apps_dir(), command_environment())


def _untracked_paths(app_folder: str) -> set[str]:
    ok, out = run_git_stdout(
        ["ls-files", "--others", "--exclude-standard", "--directory", "-z"], cwd=app_folder)
    if not ok:
        raise RuntimeError(f"Could not list the untracked files of {app_folder}.")
    return {path for path in out.split("\0") if path}


@contextmanager
def new_files_hidden_from_git(app_folder: str):
    """Hide the files that an install step creates in the app's checkout, also when the step fails."""
    # What an interrupted install left behind is not someone's file, so it gets hidden as well.
    untracked_before = {path for path in _untracked_paths(app_folder) if not _is_made_by_an_install(path)}
    try:
        yield
    finally:
        _ignore_locally(app_folder, _untracked_paths(app_folder) - untracked_before)


def _ignore_locally(app_folder: str, paths: set[str]) -> None:
    """Hide what the install generated (egg-info, node_modules) from git, in this checkout only.

    Untracked files would otherwise look like someone's uncommitted work and
    stop the run, or be committed with the agent's change.
    """
    exclude_file = os.path.join(app_folder, ".git", "info", "exclude")
    os.makedirs(os.path.dirname(exclude_file), exist_ok=True)
    with open(exclude_file, "a", encoding="utf-8", newline="\n") as stream:
        stream.write("\n# Generated when Koda installed this app\n")
        # Python adds these later, whenever the app is loaded, and not every app ignores them.
        stream.write("__pycache__/\n")
        for path in sorted(paths):
            stream.write(f"/{path}\n")


def _register(app_name: str) -> None:
    """Add the app to the bench's list of apps, ``sites/apps.txt``."""
    apps_file = os.path.join(frappe.local.sites_path, "apps.txt")
    current = read_bytes(apps_file) or b""
    # Bench writes this file without a final newline.
    separator = b"" if not current or current.endswith(b"\n") else b"\n"
    atomic_write(apps_file, current + separator + app_name.encode() + b"\n", expected=current)


def unregister(app_name: str) -> None:
    """Take the app off the bench's list of apps, if it is there."""
    apps_file = os.path.join(frappe.local.sites_path, "apps.txt")
    with filelock(BENCH_APPS_LOCK, is_global=True, timeout=LOCK_TIMEOUT):
        current = read_bytes(apps_file) or b""
        other_apps = [line for line in current.splitlines(keepends=True) if line.strip() != app_name.encode()]
        remaining = b"".join(other_apps)
        if remaining != current:
            atomic_write(apps_file, remaining, expected=current)
