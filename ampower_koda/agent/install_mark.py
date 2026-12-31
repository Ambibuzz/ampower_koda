# Copyright (c) 2026, Ambibuzz Technologies LLP and contributors
# Remembers that the user asked for an app to be installed on this site, until that is done.
"""One small file per app in the site's folder.

An app can be on the bench and not on the site because someone wants it so, or
because its install stopped halfway. Only the second kind has a mark.
"""

import json
import os

import frappe
from frappe.utils import get_sites

from ampower_koda.agent.atomic import atomic_write, read_bytes


def _file_name(app_name: str) -> str:
    return f"koda-install-{app_name}.json"


def _path(app_name: str) -> str:
    return frappe.get_site_path(_file_name(app_name))


def read_mark(app_name: str) -> dict | None:
    """What is known about the unfinished install, or None when there is none."""
    content = read_bytes(_path(app_name))
    return None if content is None else json.loads(content)


def write_mark(app_name: str, mark: dict) -> None:
    path = _path(app_name)
    atomic_write(path, json.dumps(mark).encode(), expected=read_bytes(path))


def update_mark(app_name: str, **changes) -> None:
    write_mark(app_name, {**(read_mark(app_name) or {}), **changes})


def clear_mark(app_name: str) -> None:
    if os.path.exists(_path(app_name)):
        os.remove(_path(app_name))


def other_sites_with_half_install(app_name: str) -> list[str]:
    """Sites where the app's own install step began and did not finish, so that part of the app is there."""
    sites = []
    for site in get_sites():
        content = read_bytes(_path_on_site(site, app_name))
        if site != frappe.local.site and content and json.loads(content).get("is_site_install_open"):
            sites.append(site)
    return sites


def clear_marks_of_all_sites(app_name: str) -> None:
    for site in get_sites():
        path = _path_on_site(site, app_name)
        if os.path.exists(path):
            os.remove(path)


def _path_on_site(site: str, app_name: str) -> str:
    return os.path.join(frappe.local.sites_path, site, _file_name(app_name))
