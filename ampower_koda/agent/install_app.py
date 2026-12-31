# Copyright (c) 2026, Ambibuzz Technologies LLP and contributors
# Installs a request's missing target app: on the bench first, then on this site.
"""The bench is restarted between the two halves.

Processes that were already running cannot load a new app, and every page of a
site fails while one of its installed apps cannot be loaded. So the app is
installed on the site only once none of those processes is left.

The restart stops the worker, so the second half runs in a process of its own.
A mark (see install_mark) stays until everything is done. An install that
stopped is finished by starting it again, which skips what is already done.
"""

import json
import os
import shlex
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import frappe
import psutil
from frappe.utils import get_sites

from ampower_koda.agent.app_lock import (
    AppBeingInstalled, AppBeingRemoved, app_in_use, app_install, no_app_install,
)
from ampower_koda.agent.errors import log_agent_error
from ampower_koda.agent.executor import (
    DOCTYPE_NAME,
    SERVICE_RESTART_TIMEOUT,
    _append_receipt,
    _bench_root,
    _run_bench_command,
)
from ampower_koda.agent.fetch_app import ensure_app_on_bench, fetch_problem, is_on_bench, new_files_hidden_from_git
from ampower_koda.agent.git_ops import bench_apps_dir
from ampower_koda.agent.graph import _get_bench_env
from ampower_koda.agent.install_mark import clear_mark, read_mark, update_mark, write_mark
from ampower_koda.agent.remove_app import _ask_site, _is_installed_here, running_requests

#: Room for the clone, both package installs and four bench commands, each with its own limit.
INSTALL_TIMEOUT = 5400
#: How long processes may take to end after the restart command has returned.
RESTART_GRACE_SECONDS = 20


class InstallStopped(Exception):
    """The install cannot go on, for a reason the user can act on."""


class RestartNeeded(InstallStopped):
    """This bench cannot restart itself."""


def install_job_id(app_name: str) -> str:
    return f"koda-install-app-{app_name}"


def app_state(app_name: str) -> str:
    """What Start Agent has to do about the app: "ready", "missing", "unfinished" or "installing"."""
    unfinished = app_name.isidentifier() and read_mark(app_name) is not None
    if unfinished and _is_install_running():
        return "installing"
    if app_name and not is_on_bench(app_name):
        return "missing"
    return "unfinished" if unfinished else "ready"


def _is_install_running() -> bool:
    try:
        with no_app_install(wait=0):
            return False
    except AppBeingInstalled:
        return True


def reinstalls_app(app_name: str) -> bool:
    """Whether finishing the install runs install-app again for an app that the site already lists."""
    return _is_site_install_open(app_name) and _is_installed_here(app_name)


def _is_site_install_open(app_name: str) -> bool:
    if not app_name.isidentifier():
        return False
    return bool((read_mark(app_name) or {}).get("is_site_install_open"))


def install_problem(app_name: str, repo_url: str, token: str) -> str:
    """Why the install must not start now, or "" when it may."""
    state = app_state(app_name)
    if state == "installing":
        return f"App '{app_name}' is already being installed."
    if state == "ready":
        return f"App '{app_name}' is already on this bench."
    if state == "missing":
        problem = fetch_problem(app_name, repo_url, token)
        if problem:
            return f"App '{app_name}' cannot be installed: {problem}"
    if state == "missing" or _is_restart_needed(app_name):
        # The other sites are asked by the job: that takes seconds for each of them.
        return _describe_running_requests(frappe.local.site, running_requests())
    return ""


def _is_restart_needed(app_name: str) -> bool:
    processes_without_app = read_mark(app_name).get("processes_without_app")
    return processes_without_app is None or bool(_still_running(processes_without_app))


def _describe_running_requests(site: str, requests: list) -> str:
    if not requests:
        return ""
    shown = ", ".join(f"{name} ({status})" for name, status in requests)
    return (
        f"Installing an app restarts the bench, which would stop these requests of site '{site}': {shown}. "
        "Wait for them to finish or cancel them, then try again."
    )


def report_running_requests() -> dict:
    """What an install started on another site asks this site, through ``bench execute``."""
    # A bare empty list would not be printed, and would look like a site that cannot answer.
    return {"running_requests": running_requests()}


def _refuse_while_requests_run(request_name: str) -> None:
    """Called with the install lock held: requests that start later are refused, so one look is enough."""
    # A new transaction, to see requests that started before the lock was taken.
    frappe.db.commit()
    problem = _describe_running_requests(frappe.local.site, running_requests())
    if problem:
        raise InstallStopped(problem)
    for site in get_sites():
        if site == frappe.local.site:
            continue
        answer = _ask_site(site, "ampower_koda.agent.install_app.report_running_requests")
        if isinstance(answer, dict):
            problem = _describe_running_requests(site, answer["running_requests"])
        elif "ampower_koda" in (_ask_site(site, "frappe.get_installed_apps") or []):
            problem = (
                f"Could not read the requests of site '{site}', so one of them may be running. "
                f"Repair or migrate that site (bench --site {site} migrate), then try again."
            )
        else:
            # One dead site must not block every install, and a request can hardly run on it.
            _append_receipt(request_name, f"Site '{site}' has no Koda or cannot be read: its requests were not checked.")
        if problem:
            raise InstallStopped(problem)


def bench_processes() -> dict[str, str]:
    """This bench's web, worker and scheduler processes: process id -> when it started.

    The start is in the kernel's own ticks where it has them. A clock time
    shifts when the computer's clock is corrected.
    """
    bench_folders = (_bench_root(), os.path.join(_bench_root(), "sites"))
    found = {}
    for process in psutil.process_iter():
        try:
            if process.cwd() not in bench_folders or not _serves_the_bench(process.cmdline()):
                continue
            found[str(process.pid)] = _started_at(process)
        except psutil.Error:
            # Ended meanwhile, or another user's.
            continue
    return found


def _serves_the_bench(command_line: list[str]) -> bool:
    if any("frappe.app:application" in argument for argument in command_line):
        return True
    return "frappe" in command_line and any(
        word in command_line for word in ("serve", "worker", "worker-pool", "schedule"))


def _started_at(process: psutil.Process) -> str:
    try:
        after_name = Path(f"/proc/{process.pid}/stat").read_text().rpartition(")")[2]
    except OSError:
        return str(process.create_time())
    return after_name.split()[19]


def _still_running(processes: dict[str, str]) -> list[str]:
    running_now = bench_processes()
    return [process_id for process_id, started in processes.items() if running_now.get(process_id) == started]


@contextmanager
def _reported(request_name: str, app_name: str, requested_by: str):
    """Yields ``show_step``, and turns whatever stops the install into a message on the request."""
    current_step = "starting"

    def show_step(message: str) -> None:
        nonlocal current_step
        current_step = message
        update_mark(app_name, last_step=message)
        _report(request_name, requested_by, message, "running")

    try:
        yield show_step
    except RestartNeeded as exc:
        _report(request_name, requested_by, str(exc), "restart")
    except (InstallStopped, AppBeingInstalled, AppBeingRemoved) as exc:
        _report(request_name, requested_by, f"App '{app_name}' was not installed. {exc}", "failed")
    except Exception as exc:
        frappe.db.rollback()
        log_agent_error("Agent App Install", frappe.get_traceback())
        _report(
            request_name,
            requested_by,
            f"Installing app '{app_name}' stopped at: {current_step}\n{exc}\n"
            "When this is corrected, click Start Agent to continue the install.",
            "failed",
        )


def _report(request_name: str, requested_by: str, message: str, state: str) -> None:
    _append_receipt(request_name, message)
    frappe.publish_realtime(
        "koda_app_install",
        {"request_name": request_name, "message": message, "state": state},
        user=requested_by,
    )


def run_app_install(request_name: str, app_name: str, requested_by: str) -> None:
    """Background job. The request itself is not changed, only its bench log."""
    frappe.set_user("Administrator")
    with (
        _reported(request_name, app_name, requested_by) as show_step,
        app_install() as install_lock,
        app_in_use(app_name) as app_lock,
    ):
        if read_mark(app_name) is None:
            raise InstallStopped("It was removed after this install was asked for.")
        if not is_on_bench(app_name):
            # The app was taken off the bench since. What its install left in the database is still there.
            write_mark(app_name, {"is_site_install_open": _is_site_install_open(app_name)})
        if _is_restart_needed(app_name):
            _refuse_while_requests_run(request_name)
            try:
                _install_on_bench(request_name, app_name, show_step)
            finally:
                if not is_on_bench(app_name) and not _is_site_install_open(app_name):
                    # Nothing to finish. Without this, an app that is added by hand later would look unfinished.
                    clear_mark(app_name)
            _continue_in_own_process(request_name, app_name, requested_by, (install_lock, app_lock))
        else:
            _install_on_site(request_name, app_name, requested_by, show_step)


def _install_on_bench(request_name: str, app_name: str, show_step) -> None:
    doc = frappe.get_doc(DOCTYPE_NAME, request_name)
    ensure_app_on_bench(
        app_name,
        repo_url=(doc.github_repo_url or "").strip(),
        token=doc.get_password("github_token", raise_exception=False) or "",
        base_branch=(doc.base_branch or "main").strip(),
        show_step=show_step,
    )
    if read_mark(app_name).get("processes_without_app") is None:
        update_mark(app_name, processes_without_app=bench_processes())


def _continue_in_own_process(request_name: str, app_name: str, requested_by: str, locks: tuple[int, int]) -> None:
    """Start the second half. It inherits both locks, so nothing can come in between."""
    arguments = {"request_name": request_name, "app_name": app_name, "requested_by": requested_by}
    log_path = os.path.join(_bench_root(), "logs", "koda-app-install.log")
    with open(log_path, "a", encoding="utf-8") as log:
        subprocess.Popen(
            ["bench", "--site", frappe.local.site, "execute", "ampower_koda.agent.install_app.restart_and_finish",
             "--kwargs", json.dumps(arguments)],
            cwd=_bench_root(),
            env=_get_bench_env(),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            pass_fds=locks,
        )


def restart_and_finish(request_name: str, app_name: str, requested_by: str) -> None:
    """The second half, in the process started by _continue_in_own_process."""
    frappe.set_user("Administrator")
    with _reported(request_name, app_name, requested_by) as show_step:
        show_step("Restarting the bench...")
        _restart_bench(request_name, app_name)
        _install_on_site(request_name, app_name, requested_by, show_step)


def _restart_bench(request_name: str, app_name: str) -> None:
    """Restart this bench's processes and make sure that none from before is left."""
    # Not `supervisorctl restart all`: that also restarts other benches, and Redis with the queued jobs.
    try:
        result = subprocess.run(
            ["bench", "restart"],
            cwd=_bench_root(),
            env=_get_bench_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=SERVICE_RESTART_TIMEOUT,
        )
        output = f"{result.stdout}\n{result.stderr}".strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        output = str(exc)
    _append_receipt(request_name, f"$ bench restart\n{output}\n")

    # The command also succeeds when there is no process manager, so only the processes count.
    processes_without_app = read_mark(app_name)["processes_without_app"]
    deadline = time.monotonic() + RESTART_GRACE_SECONDS
    while _still_running(processes_without_app):
        if time.monotonic() >= deadline:
            raise RestartNeeded(
                f"App '{app_name}' is on the bench, but not on this site yet: this bench has to be restarted "
                "first, and Koda could not do that. Restart the bench, then click Start Agent to finish the install. "
                "Background jobs can fail until then. "
                f"Still running from before: process {', '.join(_still_running(processes_without_app))}."
            )
        time.sleep(0.5)


def _install_on_site(request_name: str, app_name: str, requested_by: str, show_step) -> None:
    site = shlex.quote(frappe.local.site)

    def run(step: str, command: str) -> None:
        show_step(step)
        receipt, failure = _run_bench_command(requested_by, request_name, command, _bench_root(), _get_bench_env())
        _append_receipt(request_name, receipt)
        if failure:
            raise RuntimeError(f"{failure}. See the bench log.")

    app_folder = os.path.join(bench_apps_dir(), app_name)
    if os.path.isdir(os.path.join(app_folder, app_name, "public")):
        with new_files_hidden_from_git(app_folder):
            run(f"Building the assets of '{app_name}'...", f"bench build --app {app_name}")

    # Frappe lists an app as installed before its install is complete, so one that Koda
    # did not see finish is installed again. The form says so before the user agrees.
    was_interrupted = _is_site_install_open(app_name)
    if was_interrupted or not _is_installed_here(app_name):
        # With an old list of modules, Frappe skips the app's DocTypes without an error.
        run(f"Clearing the cache of site '{frappe.local.site}'...", f"bench --site {site} clear-cache")
        update_mark(app_name, is_site_install_open=True)
        force = " --force" if was_interrupted else ""
        run(f"Installing '{app_name}' on site '{frappe.local.site}'...",
            f"bench --site {site} install-app {app_name}{force}")
        if not _is_installed_here(app_name):
            raise RuntimeError("Frappe did not install the app on the site. See the bench log.")
        update_mark(app_name, is_site_install_open=False)

    run(f"Migrating site '{frappe.local.site}'...", f"bench --site {site} migrate")
    missing = _doctypes_not_on_site(app_name)
    if missing:
        raise RuntimeError(f"These DocTypes of the app are not on the site: {', '.join(missing)}.")

    clear_mark(app_name)
    _report(
        request_name,
        requested_by,
        f"App '{app_name}' is installed on site '{frappe.local.site}', and the site is migrated. "
        "Click Start Agent again to start this request.",
        "done",
    )


def _doctypes_not_on_site(app_name: str) -> list[str]:
    # A new transaction: other processes did the install.
    frappe.db.commit()
    package = Path(bench_apps_dir(), app_name, app_name)
    missing = []
    for module in (package / "modules.txt").read_text(encoding="utf-8").split("\n"):
        for path in sorted((package / frappe.scrub(module.strip())).glob("doctype/*/*.json")):
            if not module.strip() or path.stem != path.parent.name:
                continue
            doctype = json.loads(path.read_text(encoding="utf-8"))
            has_table = not doctype.get("issingle") and not doctype.get("is_virtual")
            if not frappe.db.exists("DocType", doctype["name"]) or (
                    has_table and not frappe.db.table_exists(doctype["name"], cached=False)):
                missing.append(doctype["name"])
    return missing
