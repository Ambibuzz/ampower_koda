# Copyright (c) 2026, Ambibuzz Technologies LLP and contributors
# Gets a request's target app from GitHub when the bench does not have it.
"""The same work as ``bench get-app``, with two differences.

Only git receives the GitHub token: pip and yarn run code from the repository
and its dependencies, and ``bench get-app`` would pass the token on to them.
And services are not reloaded, because that would kill the job doing this.

The app is not installed on the site: that changes the database.
"""

import importlib
import importlib.util
import os
import shutil
import subprocess
import sys

import frappe
from frappe.utils.synchronization import filelock

from ampower_koda.agent.atomic import atomic_write, read_bytes
from ampower_koda.agent.git_ops import (
    CLONE_TIMEOUT,
    bench_apps_dir,
    clone_app,
    github_access_problem,
    is_checkout_of,
    make_importable,
    redact,
    run_git_stdout,
)
from ampower_koda.agent.run_control import check_active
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
            if not is_checkout_of(app_folder, repo_url):
                raise ValueError(
                    f"App '{app_name}' is not registered on this bench, but {app_folder} exists and is not "
                    "a checkout of the request's repository. Move it away or correct the GitHub Repo URL."
                )
        else:
            check_active(reserve=CLONE_TIMEOUT)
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

    show_step(
        f"App '{app_name}' was added to this bench. Restart the bench's processes when no "
        "request is running, so that every worker can load it. To install it on a site, restart first, "
        "then run clear-cache and install-app: with an old cache, Frappe can skip the app's DocTypes."
    )


def _set_up(app_name: str, app_folder: str, show_step) -> None:
    """Install the app's dependencies, then register it on the bench."""
    untracked_before = _untracked_paths(app_folder)
    environment = command_environment()

    show_step(f"Installing Python packages for '{app_name}'...")
    _run_step(_pip_install_command(app_folder), app_folder, environment)

    if os.path.isfile(os.path.join(app_folder, "package.json")):
        show_step(f"Installing JavaScript packages for '{app_name}'...")
        yarn = shutil.which("yarn", path=environment.get("PATH")) or "yarn"
        # --pure-lockfile: yarn.lock belongs to the app's authors.
        _run_step([yarn, "install", "--check-files", "--pure-lockfile"], app_folder, environment)

    _ignore_locally(app_folder, _untracked_paths(app_folder) - untracked_before)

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
    check_active(reserve=INSTALL_STEP_TIMEOUT)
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


def uninstall_package(app_name: str) -> None:
    """Remove the app from the bench's Python environment. Its dependencies stay: other apps may use them."""
    if importlib.util.find_spec("pip"):
        command = [sys.executable, "-m", "pip", "uninstall", "--yes", app_name]
    else:
        command = ["uv", "pip", "uninstall", app_name, "--python", sys.executable]
    _run_step(command, bench_apps_dir(), command_environment())


def _untracked_paths(app_folder: str) -> set[str]:
    _, out = run_git_stdout(
        ["ls-files", "--others", "--exclude-standard", "--directory", "-z"], cwd=app_folder)
    return {path for path in out.split("\0") if path}


def _ignore_locally(app_folder: str, paths: set[str]) -> None:
    """Hide what the install generated (egg-info, node_modules) from git, in this checkout only.

    Untracked files would otherwise look like someone's uncommitted work and
    stop the run, or be committed with the agent's change.
    """
    if not paths:
        return
    exclude_file = os.path.join(app_folder, ".git", "info", "exclude")
    os.makedirs(os.path.dirname(exclude_file), exist_ok=True)
    with open(exclude_file, "a", encoding="utf-8", newline="\n") as stream:
        stream.write("\n# Generated when Koda installed this app\n")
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
