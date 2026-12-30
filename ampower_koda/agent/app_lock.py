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


@contextmanager
def app_in_use(app_name: str, *, wait: float | None = None):
    """Keep the app on the bench for the duration. Raises AppBeingRemoved if it is being removed."""
    # Only an app with a valid name can be on the bench, or be removed.
    if not (app_name or "").isidentifier():
        yield
        return
    with _locked(app_name, exclusive=False, wait=wait) as locked:
        if not locked:
            raise AppBeingRemoved(
                f"App '{app_name}' is being removed from this bench. Try again when the removal has finished."
            )
        yield


@contextmanager
def app_being_removed(app_name: str, *, wait: float | None = None):
    """Keep every request out of the app for the duration. Raises AppInUse if one is working in it."""
    with _locked(app_name, exclusive=True, wait=wait) as locked:
        if not locked:
            raise AppInUse(
                f"App '{app_name}' is in use by a running request, or is already being removed. "
                "The request may belong to another site of this bench."
            )
        yield


@contextmanager
def _locked(app_name: str, *, exclusive: bool, wait: float | None):
    """Yield whether the lock was acquired within ``wait`` seconds, by default LOCK_WAIT_SECONDS."""
    import fcntl  # Not on Windows, where other parts of the agent can still be imported.

    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    path = os.path.join(get_bench_path(), "config", f"koda-app-{app_name}.lock")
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
        yield locked
    finally:
        os.close(descriptor)


def target_app(request_name: str) -> str:
    return (frappe.db.get_value("Agent Request", request_name, "target_app_name") or "").strip()
