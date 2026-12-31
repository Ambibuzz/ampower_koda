# Copyright (c) 2026, Ambibuzz Technologies LLP and contributors
# Uninstalls a request's target app from the site and removes it from the bench.
"""The same result as ``bench uninstall-app`` followed by ``bench remove-app``.

``bench remove-app`` itself is not used: it reloads services, which would kill
the job doing this.

Every step is skipped when it is already done, so a removal that was
interrupted is finished by starting it again.
"""

import datetime
import json
import os
import shlex
import shutil
import subprocess

import frappe
from frappe.utils import get_sites
from frappe.utils.synchronization import filelock

from ampower_koda.agent.app_lock import AppBeingInstalled, AppInUse, app_being_removed, no_app_install
from ampower_koda.agent.errors import log_agent_error
from ampower_koda.agent.executor import (
    BUSY_STATUSES,
    DOCTYPE_NAME,
    _append_receipt,
    _bench_root,
    _run_bench_command,
)
from ampower_koda.agent.fetch_app import (
    is_on_bench,
    packages_installed_from,
    uninstall_packages,
    unregister,
)
from ampower_koda.agent.git_ops import bench_apps_dir
from ampower_koda.agent.graph import _get_bench_env
from ampower_koda.agent.install_mark import clear_marks_of_all_sites, other_sites_with_half_install, read_mark

PROTECTED_APPS = ("frappe", "ampower_koda")

#: These requests have changes that are not pushed yet.
UNDELIVERED_STATUSES = ("Awaiting Bench Approval", "Awaiting Push Approval")

#: Room for the backup, the uninstall and the package removal, each with its own limit.
REMOVAL_TIMEOUT = 3600
SITE_CHECK_TIMEOUT = 120
MIGRATE_LOCK_TIMEOUT = 30


class RemovalRefused(Exception):
    """The app must stay, for a reason the user can act on."""


def removal_job_id(app_name: str) -> str:
    return f"koda-remove-app-{app_name}"


def removal_problem(app_name: str) -> str:
    """Why the app must not be removed now, or "" when it may be."""
    if app_name in PROTECTED_APPS:
        return f"App '{app_name}' cannot be removed: Koda needs it."
    if not app_name.isidentifier() or not (is_on_bench(app_name) or _has_app_folder(app_name)):
        return f"App '{app_name}' is not on this bench."

    dependents = _apps_requiring(app_name)
    if dependents:
        return f"App '{app_name}' is required by: {', '.join(dependents)}. Remove those first."

    requests = blocking_requests(app_name)
    if requests:
        return f"These requests still need app '{app_name}': {_describe_requests(requests)}"
    return ""


def _describe_requests(requests: list[tuple[str, str]]) -> str:
    shown = ", ".join(f"{name} ({status})" for name, status in requests)
    return f"{shown}. Wait for them to finish, push their work, or cancel them, then try again."


def blocking_requests(app_name: str) -> list[tuple[str, str]]:
    """This site's requests that are queued or running in the app, or hold work that is not pushed."""
    return _started_requests((*BUSY_STATUSES, *UNDELIVERED_STATUSES, "Queued"), app_name)


def running_requests() -> list[tuple[str, str]]:
    """This site's requests, in any app, that have a job in the queue or running."""
    return _started_requests((*BUSY_STATUSES, "Queued"))


def _started_requests(statuses: tuple[str, ...], app_name: str = "") -> list[tuple[str, str]]:
    from ampower_koda.agent.api import _reconcile_if_dead  # api.py imports this module

    candidates = frappe.get_all(
        DOCTYPE_NAME,
        filters={"status": ["in", statuses]},
        fields=["name", "status", "target_app_name", "agent_run_id"],
        order_by="creation",
    )
    started = []
    for request in candidates:
        if app_name and (request.target_app_name or "").strip() != app_name:
            continue
        # "Queued" is also the status of a request that was never started.
        if request.status == "Queued" and not request.agent_run_id:
            continue
        doc = frappe.get_doc(DOCTYPE_NAME, request.name)
        _reconcile_if_dead(doc)
        if doc.status in statuses:
            started.append((doc.name, doc.status))
    return started


def report_blocking_requests(app_name: str) -> dict:
    """What a removal started on another site asks this site, through ``bench execute``."""
    return {
        "blocking_requests": blocking_requests(app_name),
        # The app may have been installed there since the first look, which was before the lock.
        "is_installed": _is_installed_here(app_name),
    }


def _folder_exists(app_name: str) -> bool:
    return os.path.lexists(os.path.join(bench_apps_dir(), app_name))


def _has_app_folder(app_name: str) -> bool:
    return os.path.isfile(os.path.join(bench_apps_dir(), app_name, app_name, "hooks.py"))


def _apps_requiring(app_name: str) -> list[str]:
    dependents = []
    for other_app in frappe.get_all_apps(with_internal_apps=False):
        if other_app == app_name:
            continue
        try:
            required_apps = frappe.get_hooks("required_apps", app_name=other_app) or []
        except ImportError:
            # Already broken, so this removal cannot break it.
            continue
        # An entry can be a name, "owner/name" or a URL.
        names = [entry.rstrip("/").split("/")[-1].removesuffix(".git") for entry in required_apps]
        if app_name in names:
            dependents.append(other_app)
    return dependents


def _apps_of_other_sites() -> dict[str, list[str]]:
    other_sites = [site for site in get_sites() if site != frappe.local.site]
    return {site: _apps_installed_on(site) for site in other_sites}


def _refuse_if_on_another_site(app_name: str, apps_of_other_sites: dict[str, list[str]]) -> None:
    for site, installed_apps in apps_of_other_sites.items():
        if app_name in installed_apps:
            raise _refusal_for_installed_app(app_name, site)


def _refusal_for_installed_app(app_name: str, site: str) -> RemovalRefused:
    return RemovalRefused(
        f"App '{app_name}' is also installed on site '{site}'. Uninstall it there first: "
        f"bench --site {site} uninstall-app {app_name}"
    )


def _refuse_if_needed_on_another_site(app_name: str, sites_with_koda: list[str]) -> None:
    """Requests can work in an app that is not installed on their site, so each site's requests are read too."""
    for site in sites_with_koda:
        answer = _ask_site(
            site,
            "ampower_koda.agent.remove_app.report_blocking_requests",
            "--kwargs",
            json.dumps({"app_name": app_name}),
        )
        if not isinstance(answer, dict) or "blocking_requests" not in answer:
            raise RemovalRefused(
                f"Could not read the requests of site '{site}', so one of them may still need the app. "
                f"Repair or migrate that site (bench --site {site} migrate), then try again."
            )
        if answer["is_installed"]:
            raise _refusal_for_installed_app(app_name, site)
        requests = answer["blocking_requests"]
        if requests:
            raise RemovalRefused(
                f"These requests on site '{site}' still need app '{app_name}': {_describe_requests(requests)}"
            )


def _apps_installed_on(site: str) -> list[str]:
    installed_apps = _ask_site(site, "frappe.get_installed_apps")
    # Every site has frappe, so a list without it is not an answer.
    if not isinstance(installed_apps, list) or "frappe" not in installed_apps:
        raise RemovalRefused(
            f"Could not read which apps site '{site}' has, so removing one could break it. "
            "Repair that site or remove its folder, then try again."
        )
    return installed_apps


def _ask_site(site: str, function: str, *arguments: str):
    """Call a function on another site and return its result, or None when the site gives no answer.

    Another site has its own database, so it is asked in a process of its own.
    """
    try:
        result = subprocess.run(
            ["bench", "--site", site, "execute", function, *arguments],
            cwd=_bench_root(),
            env=_get_bench_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=SITE_CHECK_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    # The result is one line of JSON. Warnings can be printed around it.
    for line in reversed(result.stdout.splitlines()):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return None


def _is_installed_here(app_name: str) -> bool:
    # A new transaction, and not through Frappe's cache: another process does the uninstall.
    frappe.db.commit()
    installed = frappe.db.get_value("DefaultValue", {"defkey": "installed_apps"}, "defvalue")
    return app_name in json.loads(installed or "[]")


def run_app_removal(request_name: str, app_name: str, requested_by: str) -> None:
    """Background job. Every step's result is added to the bench log of ``request_name``."""
    frappe.set_user("Administrator")

    def report(message: str, state: str) -> None:
        _append_receipt(request_name, message)
        frappe.publish_realtime(
            "koda_app_removal",
            {"request_name": request_name, "message": message, "state": state},
            user=requested_by,
        )

    try:
        # Without its folder the app works on no site, so there is nothing to ask them. They could not
        # answer either: bench commands fail while apps.txt lists an app that cannot be imported.
        had_folder = _folder_exists(app_name)
        # Asking the sites is slow, so what can be asked before requests are kept waiting is asked here.
        apps_of_other_sites = _apps_of_other_sites() if had_folder else {}
        _refuse_if_on_another_site(app_name, apps_of_other_sites)
        sites_with_koda = [site for site, apps in apps_of_other_sites.items() if "ampower_koda" in apps]
        # An install restarts the bench, which would stop this job.
        with no_app_install(), app_being_removed(app_name):
            # Only now, and in a new transaction: see app_lock.
            frappe.db.commit()
            if _folder_exists(app_name) and not had_folder:
                raise RemovalRefused("Its code was just added to this bench again. Start the removal again.")
            problem = removal_problem(app_name)
            if problem:
                raise RemovalRefused(problem)
            _refuse_if_needed_on_another_site(app_name, sites_with_koda)
            half_installed_on = other_sites_with_half_install(app_name)
            if half_installed_on:
                raise RemovalRefused(
                    f"Its install on site '{half_installed_on[0]}' is not finished, so part of it is in that site's "
                    "database. Finish the install there first, or remove the app from there."
                )
            report(f"Removing app '{app_name}'...", "running")
            _uninstall_from_site(request_name, app_name, requested_by)
            archived_folder = _remove_from_bench(request_name, app_name)
            clear_marks_of_all_sites(app_name)
    except (RemovalRefused, AppInUse, AppBeingInstalled) as exc:
        report(f"App '{app_name}' was not removed. {exc}", "failed")
    except Exception as exc:
        frappe.db.rollback()
        log_agent_error("Agent App Removal", frappe.get_traceback())
        report(
            f"Removing app '{app_name}' stopped: {exc}\nStart the removal again to finish it.", "failed")
    else:
        if archived_folder:
            kept_code = f"Its code, including changes that were not pushed, is in {archived_folder}."
        else:
            kept_code = "Its folder was already gone, so there was no code to keep."
        report(
            f"App '{app_name}' was removed. {kept_code} "
            "Restart the bench's processes, so that none keeps using the old app.",
            "done",
        )


def _uninstall_from_site(request_name: str, app_name: str, requested_by: str) -> None:
    """Back up the database, then uninstall the app, which deletes its tables."""
    site = shlex.quote(frappe.local.site)
    # A migration on this site, by a request or by hand, would recreate what is being deleted.
    with filelock("bench_migrate", timeout=MIGRATE_LOCK_TIMEOUT):
        # An install that stopped halfway leaves DocTypes on a site that does not list the app yet.
        is_half_installed = bool((read_mark(app_name) or {}).get("is_site_install_open"))
        if not _is_installed_here(app_name) and not is_half_installed:
            return
        force = " --force" if is_half_installed else ""
        # uninstall-app's own backup is skipped when there is one from the last hours.
        for command in (
            f"bench --site {site} backup",
            f"bench --site {site} uninstall-app {app_name} --yes --no-backup{force}",
        ):
            receipt, failure = _run_bench_command(
                requested_by, request_name, command, _bench_root(), _get_bench_env())
            _append_receipt(request_name, receipt)
            if failure:
                raise RuntimeError(f"{failure}. See the bench log.")
        # uninstall-app also exits with 0 when it refuses.
        if _is_installed_here(app_name):
            raise RuntimeError("Frappe did not uninstall the app from the site. See the bench log.")


def _remove_from_bench(request_name: str, app_name: str) -> str:
    """Take the app off the bench and return the folder its code was moved to, or "" if it had no folder."""
    app_folder = os.path.join(bench_apps_dir(), app_name)
    package_names = packages_installed_from(app_folder)

    # Before anything is taken away, because an app listed there is taken to be complete.
    unregister(app_name)
    if package_names:
        uninstall_packages(package_names)
    else:
        _append_receipt(
            request_name,
            f"No Python package is recorded as installed from {app_folder}, so none was uninstalled.",
        )

    if not os.path.lexists(app_folder):
        return ""
    archive = os.path.join(os.path.dirname(bench_apps_dir()), "archived", "apps")
    os.makedirs(archive, exist_ok=True)
    name = f"{app_name}-{datetime.date.today()}"
    destination = os.path.join(archive, name)
    copy_number = 1
    while os.path.lexists(destination):
        copy_number += 1
        destination = os.path.join(archive, f"{name}-{copy_number}")
    shutil.move(app_folder, destination)
    return destination
