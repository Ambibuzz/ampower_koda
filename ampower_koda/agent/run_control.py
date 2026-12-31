"""Request generation fencing, cooperative cancellation, and worker deadlines."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
import os
import signal
import threading
import time
from uuid import uuid4

import frappe

from ampower_koda.agent.app_lock import AppBeingInstalled, AppBeingRemoved, app_in_use, no_app_install, target_app

DOCTYPE = "Agent Request"


def _env_seconds(name: str, default: int) -> int:
    """A positive whole number of seconds from the environment, else ``default`` (never an import error)."""
    try:
        value = int(os.environ.get(name) or default)
    except ValueError:
        return default
    return value if value > 0 else default


# Overridable for slower test providers (a local proxy over the Codex CLI takes up to ~150 s a call).
MODEL_TIMEOUT_SECONDS = _env_seconds("KODA_MODEL_TIMEOUT_SECONDS", 90)
MODEL_MAX_RETRIES = 1
MODEL_TIME_RESERVE = MODEL_TIMEOUT_SECONDS * (MODEL_MAX_RETRIES + 1) + 90
WORKER_TIMEOUT_SECONDS = _env_seconds("KODA_WORKER_TIMEOUT_SECONDS", 1800)
_current = ContextVar("koda_active_run", default=None)


class RunStopped(BaseException):
    """Control flow, deliberately not swallowed by tool/provider error handlers."""


class RunDeadline(BaseException):
    """Stop before the hard worker deadline, preserving the current checkpoint."""


@dataclass
class ActiveRun:
    request_name: str
    run_id: str
    deadline: float
    journal: object = None
    checked_at: float = float("-inf")
    #: The app this run keeps on the bench. None outside a managed job.
    locked_app: str | None = None


def current_run():
    return _current.get()


@contextmanager
def run_context(request_name: str, run_id: str, timeout: int = WORKER_TIMEOUT_SECONDS):
    token = _current.set(ActiveRun(request_name, run_id, time.monotonic() + max(1, timeout - 30)))
    try:
        yield _current.get()
    finally:
        _current.reset(token)


def check_active(*, reserve: float = 0, max_age: float = 0) -> None:
    """Stop a cancelled or superseded run, or one too close to its deadline.

    ``max_age`` lets a read-only loop reuse a recent check instead of querying on
    every iteration; anything that writes or calls a model keeps the default 0.
    """
    run = current_run()
    if run is None:
        return
    now = time.monotonic()
    if now - run.checked_at >= max_age:
        # Locking reads see the latest committed row under MariaDB's default
        # repeatable-read isolation. Release immediately, before any slow operation.
        row = frappe.db.get_value(DOCTYPE, run.request_name, ["status", "agent_run_id"],
                                  as_dict=True, for_update=True)
        frappe.db.commit()
        if not row or row.get("status") == "Cancelled" or row.get("agent_run_id") != run.run_id:
            raise RunStopped("Request cancelled or superseded by another run.")
        run.checked_at = now
    if reserve and now + reserve >= run.deadline:
        raise RunDeadline("Execution time slice exhausted. Resume Execution continues from the saved checkpoint.")


def stopped_status(phase: str) -> str:
    """Where a phase that could not finish leaves its request: a push can simply be approved again."""
    return "Awaiting Push Approval" if phase == "run_deploy_phase" else "Failed"


def _stop_at_job_limit(signum, frame):
    raise RunDeadline("Execution time slice exhausted during a model call. "
                      "Resume Execution continues from the saved checkpoint.")


@contextmanager
def job_limit_stops_run():
    """Within it, RQ's alarm raises ``RunDeadline``; the job then has about a minute to save its state.

    RQ's own exception is an ordinary one: an SDK takes it for a lost connection and sends the call again.
    """
    on_main_thread = threading.current_thread() is threading.main_thread()
    if not hasattr(signal, "SIGALRM") or not on_main_thread:
        yield
        return
    previous_handler = signal.signal(signal.SIGALRM, _stop_at_job_limit)
    try:
        yield
    finally:
        signal.signal(signal.SIGALRM, previous_handler)


def refuse_other_app(app_name: str) -> None:
    """Stop before work in an app other than the one this run has locked: a removal could take it away."""
    run = current_run()
    if run is None or run.locked_app is None:
        return
    app_name = (app_name or "").strip()
    if app_name != run.locked_app:
        raise ValueError(
            f"The request's target app was changed from '{run.locked_app}' to '{app_name}' while this job was "
            "starting. Nothing was changed. Start it again."
        )


def set_request_value(request_name: str, values, value=None, **kwargs):
    """Conditional writes keep cancelled/obsolete workers from relabelling a run."""
    run = current_run()
    filters = request_name
    if run and run.request_name == request_name:
        check_active()
        filters = {"name": request_name, "agent_run_id": run.run_id, "status": ["!=", "Cancelled"]}
    return frappe.db.set_value(DOCTYPE, filters, values, value, **kwargs)


def _record_stop(request_name: str, status: str, message: str) -> None:
    """Show why the current run ended, unless a newer run owns the request."""
    try:
        set_request_value(request_name, {"status": status, "error_log": message})
        frappe.db.commit()
        owner = frappe.db.get_value(DOCTYPE, request_name, "owner") or "Administrator"
        check_active()
        frappe.publish_realtime("agent_progress", {"request_name": request_name,
            "status": status, "message": message}, user=owner)
    except RunStopped:
        pass


def managed_job(fn):
    @wraps(fn)
    def wrapped(request_name: str, *args, run_id: str = "", run_timeout: int = WORKER_TIMEOUT_SECONDS, **kwargs):
        # Old already-queued jobs cannot safely acquire the identity of a newer run.
        if not run_id:
            raise ValueError("This job predates execution fencing. Restart it from the request form.")
        with run_context(request_name, run_id, run_timeout):
            try:
                check_active()
                app_name = target_app(request_name)
                with app_in_use(app_name):
                    current_run().locked_app = app_name
                    return fn(request_name, *args, **kwargs)
            except RunStopped:
                return
            except AppBeingRemoved as exc:
                _record_stop(request_name, stopped_status(fn.__name__), str(exc))
                return
            except RunDeadline as exc:
                message = str(exc) if current_run().journal else (
                    "Worker time budget reached. Retry this phase; "
                    "execution has not produced a resumable checkpoint.")
                _record_stop(request_name, stopped_status(fn.__name__), message)
                return
    return wrapped


def enqueue_job(method: str, *, request_name: str, queue="default", timeout=WORKER_TIMEOUT_SECONDS,
                clear_checkpoint=False, **kwargs):
    """Persist identity before enqueue, so fast workers and cancellation see it.

    ``clear_checkpoint`` is for jobs after the implementation was accepted: a
    failure there must not offer to resume a checkpoint from before a commit or migration.
    """
    # The test override, when set, only ever extends a caller's own timeout (api.py passes 1800 explicitly).
    if os.environ.get("KODA_WORKER_TIMEOUT_SECONDS"):
        timeout = max(int(timeout), WORKER_TIMEOUT_SECONDS)
    run_id = str(uuid4())
    values = {"agent_run_id": run_id, "rq_job_id": ""}
    if clear_checkpoint:
        values["execution_checkpoint"] = ""
    frappe.db.set_value(DOCTYPE, request_name, values)
    frappe.db.commit()
    _stop_if_bench_is_changing(request_name, run_id, stopped_status(method.rpartition(".")[2]))
    try:
        job = frappe.enqueue(method, queue=queue, timeout=timeout, job_id=run_id,
                             request_name=request_name, run_id=run_id, run_timeout=timeout, **kwargs)
    except Exception:
        status = stopped_status(method.rpartition(".")[2])
        frappe.db.set_value(DOCTYPE, {"name": request_name, "agent_run_id": run_id,
                                     "status": ["!=", "Cancelled"]},
                            {"status": status, "error_log": "Could not enqueue the agent job. Retry the request."})
        frappe.db.commit()
        raise
    job_id = getattr(job, "id", None)
    if job_id:
        frappe.db.set_value(DOCTYPE, {"name": request_name, "agent_run_id": run_id}, "rq_job_id", str(job_id))
        frappe.db.commit()
        # Cancellation may race between publishing the generation and enqueue.
        status = frappe.db.get_value(DOCTYPE, request_name, "status", for_update=True)
        frappe.db.commit()
        if status == "Cancelled":
            stop_job(str(job_id))
    return job


def _stop_if_bench_is_changing(request_name: str, run_id: str, status: str) -> None:
    """Called once the request's new run is committed, so that a removal or an install starting later sees it."""
    try:
        with no_app_install(wait=0), app_in_use(target_app(request_name)):
            return
    except (AppBeingInstalled, AppBeingRemoved) as exc:
        frappe.db.set_value(DOCTYPE, {"name": request_name, "agent_run_id": run_id,
                                     "status": ["!=", "Cancelled"]},
                            {"status": status, "error_log": str(exc)})
        frappe.db.commit()
        frappe.throw(str(exc))


def stop_job(job_id: str) -> None:
    """Best-effort immediate stop; cooperative fencing remains authoritative."""
    if not job_id:
        return
    try:
        from rq.command import send_stop_job_command
        from rq.exceptions import NoSuchJobError
        from rq.job import Job
        from frappe.utils.background_jobs import get_redis_conn
        connection = get_redis_conn()
        try:
            job = Job.fetch(job_id, connection=connection)
        except NoSuchJobError:
            return
        status = job.get_status(refresh=True)
        if status == "started":
            send_stop_job_command(connection, job_id)
        elif status in {"queued", "scheduled", "deferred"}:
            job.cancel()
    except Exception:
        frappe.log_error(title="Agent cancellation", message=frappe.get_traceback())
