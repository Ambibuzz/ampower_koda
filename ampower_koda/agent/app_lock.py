# Copyright (c) 2026, Ambibuzz Technologies LLP and contributors
# Keeps an app on the bench while a request works in it.
"""One lock per app, shared by every site of the bench.

Any number of requests may use an app at once; removing it needs the app alone.
The operating system releases the lock when its process ends, so a killed
worker never leaves an app locked.

Neither side can miss the other:

- A start commits its request's status, then takes the lock for a moment.
- A removal takes the lock, then reads the requests' statuses.

Whichever is second sees the first.

A second lock covers the whole bench, because an install restarts it: an install
holds it alone, a removal shares it with others, and a start checks it in the
same order as the app's own lock.
"""

import os
import time
from contextlib import contextmanager

import frappe
from frappe.utils import get_bench_path

#: A removal that finds a request in its way lets go within moments, and so does a start.
LOCK_WAIT_SECONDS = 10
LOCK_RETRY_SECONDS = 0.1


class AppBeingRemoved(Exception):
    """The app is being removed from the bench."""


class AppInUse(Exception):
    """A request is working in the app."""


class AppBeingInstalled(Exception):
    """An app is being installed on this bench."""


@contextmanager
def app_in_use(app_name: str, *, wait: float | None = None):
    """Keep the app on the bench for the duration. Raises AppBeingRemoved if it is being removed.

    Yields the lock's file descriptor: a process that inherits it keeps the lock.
    """
    # Only an app with a valid name can be on the bench, or be removed.
    if not (app_name or "").isidentifier():
        yield None
        return
    with _locked(f"koda-app-{app_name}", exclusive=False, wait=wait) as descriptor:
        if descriptor is None:
            raise AppBeingRemoved(
                f"App '{app_name}' is being removed from this bench. Try again when the removal has finished."
            )
        yield descriptor


@contextmanager
def app_being_removed(app_name: str, *, wait: float | None = None):
    """Keep every request out of the app for the duration. Raises AppInUse if one is working in it."""
    with _locked(f"koda-app-{app_name}", exclusive=True, wait=wait) as descriptor:
        if descriptor is None:
            raise AppInUse(
                f"App '{app_name}' is in use by a running request, or is already being installed or removed. "
                "The request may belong to another site of this bench."
            )
        yield


@contextmanager
def app_install(*, wait: float | None = None):
    """Keep installs, removals and starts out for the duration. Yields the lock's file descriptor."""
    with _locked("koda-install", exclusive=True, wait=wait) as descriptor:
        if descriptor is None:
            raise AppBeingInstalled(
                "Another app is being installed on this bench or removed from it. Try again when that has finished."
            )
        yield descriptor


@contextmanager
def no_app_install(*, wait: float | None = None):
    """Keep installs out for the duration. Raises AppBeingInstalled if one is running."""
    with _locked("koda-install", exclusive=False, wait=wait) as descriptor:
        if descriptor is None:
            raise AppBeingInstalled(
                "An app is being installed on this bench, which restarts it. Try again when that has finished."
            )
        yield


@contextmanager
def _locked(name: str, *, exclusive: bool, wait: float | None):
    """Yield the lock's file descriptor, or None if it was not free within ``wait`` seconds (LOCK_WAIT_SECONDS)."""
    import fcntl  # Not on Windows, where other parts of the agent can still be imported.

    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    path = os.path.join(get_bench_path(), "config", f"{name}.lock")
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    deadline = time.monotonic() + (LOCK_WAIT_SECONDS if wait is None else wait)
    try:
        while True:
            try:
                fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
                locked = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    locked = False
                    break
            time.sleep(LOCK_RETRY_SECONDS)
        yield descriptor if locked else None
    finally:
        os.close(descriptor)


def target_app(request_name: str) -> str:
    return (frappe.db.get_value("Agent Request", request_name, "target_app_name") or "").strip()
