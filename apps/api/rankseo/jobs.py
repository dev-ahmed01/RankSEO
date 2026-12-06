"""Database-backed job queue and worker.

Deviation from the proposed baseline (recorded in docs/architecture.md): instead
of Redis + Celery this uses a PostgreSQL/SQLite-backed queue with
``SELECT ... FOR UPDATE SKIP LOCKED`` claiming. It needs no extra broker on a
modest VPS, keeps job state transactional with the data the jobs write, and
gives idempotency keys, cancellation and retries with jitter.

All network access (crawling, Google API calls) happens here, never on a
customer page request.
"""

from __future__ import annotations

import logging
import os
import random
import signal
import socket
import threading
import time
import traceback
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import get_settings
from .db import session_scope, utcnow
from .models import (
    JOB_CANCELLED,
    JOB_CANCELLING,
    JOB_FAILED,
    JOB_QUEUED,
    JOB_RUNNING,
    JOB_SUCCEEDED,
    JobRun,
)

log = logging.getLogger(__name__)

JobHandler = Callable[["JobContext"], dict[str, Any]]
_REGISTRY: dict[str, JobHandler] = {}


class JobCancelled(Exception):
    """Raised inside a handler when the job has been asked to stop."""


class DuplicateJobError(Exception):
    """A job with the same idempotency key is already queued or running."""

    def __init__(self, existing: JobRun) -> None:
        super().__init__(f"job {existing.kind} already in progress ({existing.id})")
        self.existing = existing


def register(kind: str) -> Callable[[JobHandler], JobHandler]:
    def decorator(func: JobHandler) -> JobHandler:
        _REGISTRY[kind] = func
        return func

    return decorator


def registered_kinds() -> list[str]:
    return sorted(_REGISTRY)


class JobContext:
    """What a handler is given: its own session, payload and progress channel."""

    def __init__(self, session: Session, job: JobRun, worker_id: str) -> None:
        self.session = session
        self.job = job
        self.worker_id = worker_id
        self._last_heartbeat = 0.0

    @property
    def payload(self) -> dict[str, Any]:
        return self.job.payload or {}

    @property
    def workspace_id(self) -> str:
        return self.job.workspace_id

    @property
    def site_id(self) -> str | None:
        return self.job.site_id

    def is_cancelled(self) -> bool:
        """Re-read cancellation from the database so an API call can stop a job."""
        now = time.monotonic()
        if now - self._last_heartbeat < 1.0:
            return self.job.cancel_requested_at is not None
        self._last_heartbeat = now
        row = self.session.execute(
            select(JobRun.cancel_requested_at, JobRun.status).where(JobRun.id == self.job.id)
        ).first()
        if row is None:
            return False
        cancel_requested_at, status = row
        if cancel_requested_at is not None or status in (JOB_CANCELLING, JOB_CANCELLED):
            self.job.cancel_requested_at = cancel_requested_at or utcnow()
            return True
        self.session.execute(
            update(JobRun).where(JobRun.id == self.job.id).values(heartbeat_at=utcnow())
        )
        self.session.commit()
        return False

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled():
            raise JobCancelled(f"job {self.job.id} cancelled")

    def set_progress(self, fraction: float, message: str = "") -> None:
        self.job.progress = max(0.0, min(1.0, float(fraction)))
        if message:
            self.job.progress_message = message[:300]
        self.job.heartbeat_at = utcnow()
        self.session.flush()
        self.session.commit()


# --------------------------------------------------------------------- enqueue
def enqueue(
    session: Session,
    *,
    kind: str,
    workspace_id: str,
    site_id: str | None = None,
    payload: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
    created_by_id: str | None = None,
    run_after: datetime | None = None,
    max_attempts: int | None = None,
    replace_existing: bool = False,
) -> JobRun:
    """Queue a job. An idempotency key prevents duplicate concurrent work."""
    settings = get_settings()
    if kind not in _REGISTRY:
        raise ValueError(f"Unknown job kind: {kind}")
    if idempotency_key:
        existing = session.execute(
            select(JobRun).where(JobRun.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if existing is not None:
            if existing.status in (JOB_QUEUED, JOB_RUNNING, JOB_CANCELLING):
                if not replace_existing:
                    raise DuplicateJobError(existing)
                return existing
            # Terminal: free the key so the same logical job can run again.
            existing.idempotency_key = None
            session.flush()

    job = JobRun(
        workspace_id=workspace_id,
        site_id=site_id,
        kind=kind,
        status=JOB_QUEUED,
        idempotency_key=idempotency_key,
        payload=payload or {},
        max_attempts=max_attempts or settings.job_max_attempts,
        created_by_id=created_by_id,
        run_after=run_after or utcnow(),
    )
    session.add(job)
    try:
        session.flush()
    except IntegrityError as exc:  # concurrent enqueue of the same key
        session.rollback()
        existing = session.execute(
            select(JobRun).where(JobRun.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if existing is not None:
            raise DuplicateJobError(existing) from exc
        raise
    return job


def request_cancel(session: Session, job: JobRun) -> bool:
    """Ask a job to stop. Queued jobs are cancelled immediately."""
    if job.status in (JOB_SUCCEEDED, JOB_FAILED, JOB_CANCELLED):
        return False
    job.cancel_requested_at = utcnow()
    if job.status == JOB_QUEUED:
        job.status = JOB_CANCELLED
        job.finished_at = utcnow()
        job.idempotency_key = None
    else:
        job.status = JOB_CANCELLING
    session.flush()
    return True


# ---------------------------------------------------------------------- worker
def _claim_next(session: Session, worker_id: str, kinds: list[str] | None) -> JobRun | None:
    settings = get_settings()
    now = utcnow()
    stale_before = now - timedelta(seconds=settings.job_stale_seconds)
    stmt = (
        select(JobRun)
        .where(
            JobRun.run_after <= now,
            or_(
                JobRun.status == JOB_QUEUED,
                # Reclaim jobs whose worker died mid-run.
                (JobRun.status == JOB_RUNNING)
                & (or_(JobRun.heartbeat_at.is_(None), JobRun.heartbeat_at < stale_before)),
            ),
        )
        .order_by(JobRun.queued_at.asc())
        .limit(1)
    )
    if kinds:
        stmt = stmt.where(JobRun.kind.in_(kinds))
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)
    job = session.execute(stmt).scalar_one_or_none()
    if job is None:
        return None
    job.status = JOB_RUNNING
    job.attempts += 1
    job.locked_by = worker_id
    job.locked_at = now
    job.heartbeat_at = now
    job.started_at = job.started_at or now
    session.commit()
    return job


def _finish_success(session: Session, job: JobRun, result: dict[str, Any]) -> None:
    job.status = JOB_SUCCEEDED
    job.result = result or {}
    job.progress = 1.0
    job.finished_at = utcnow()
    job.error = None
    job.locked_by = None
    job.idempotency_key = None
    session.commit()


def _finish_cancelled(session: Session, job: JobRun) -> None:
    job.status = JOB_CANCELLED
    job.finished_at = utcnow()
    job.locked_by = None
    job.idempotency_key = None
    session.commit()


def _finish_failure(session: Session, job: JobRun, error: str) -> None:
    settings = get_settings()
    job.error = error[:4000]
    job.locked_by = None
    if job.attempts < min(job.max_attempts, settings.job_max_attempts):
        backoff = min(300, 2 ** job.attempts) * (0.5 + random.random())  # jitter
        job.status = JOB_QUEUED
        job.run_after = utcnow() + timedelta(seconds=backoff)
        job.progress_message = f"retrying in {backoff:.0f}s (attempt {job.attempts})"
    else:
        job.status = JOB_FAILED
        job.finished_at = utcnow()
        job.idempotency_key = None
    session.commit()


def run_job_now(job_id: str, worker_id: str = "inline") -> JobRun:
    """Execute one job synchronously in this process (used by tests and the CLI)."""
    with session_scope() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"job {job_id} not found")
        if job.status in (JOB_SUCCEEDED, JOB_FAILED, JOB_CANCELLED):
            return job
        job.status = JOB_RUNNING
        job.attempts += 1
        job.locked_by = worker_id
        job.locked_at = utcnow()
        job.heartbeat_at = utcnow()
        job.started_at = job.started_at or utcnow()
        session.commit()
        _execute(session, job, worker_id)
        session.refresh(job)
        return job


def _execute(session: Session, job: JobRun, worker_id: str) -> None:
    handler = _REGISTRY.get(job.kind)
    if handler is None:
        _finish_failure(session, job, f"No handler registered for job kind '{job.kind}'")
        return
    context = JobContext(session, job, worker_id)
    try:
        result = handler(context)
        if context.is_cancelled():
            _finish_cancelled(session, job)
        else:
            _finish_success(session, job, result or {})
    except JobCancelled:
        session.rollback()
        _finish_cancelled(session, job)
    except Exception as exc:  # noqa: BLE001 - a handler must never kill the worker
        session.rollback()
        log.exception("job %s (%s) failed", job.id, job.kind)
        detail = f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=12)}"
        _finish_failure(session, job, detail)


class Worker:
    """Polling worker. Run with ``python -m rankseo.worker``."""

    def __init__(self, *, concurrency: int | None = None, kinds: list[str] | None = None) -> None:
        settings = get_settings()
        self.concurrency = max(1, concurrency or settings.worker_concurrency)
        self.kinds = kinds
        self.poll_seconds = settings.worker_poll_seconds
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}"
        self._stop = threading.Event()

    def stop(self, *_args: Any) -> None:
        log.info("worker %s stopping", self.worker_id)
        self._stop.set()

    def _loop(self, slot: int) -> None:
        worker_id = f"{self.worker_id}#{slot}"
        while not self._stop.is_set():
            try:
                with session_scope() as session:
                    job = _claim_next(session, worker_id, self.kinds)
                    if job is None:
                        self._stop.wait(self.poll_seconds)
                        continue
                    log.info("worker %s running job %s (%s)", worker_id, job.id, job.kind)
                    _execute(session, job, worker_id)
            except Exception:  # noqa: BLE001 - keep the loop alive
                log.exception("worker %s loop error", worker_id)
                self._stop.wait(min(5.0, self.poll_seconds * 5))

    def run(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, self.stop)
            except (ValueError, OSError):  # pragma: no cover - non-main thread
                pass
        threads = [
            threading.Thread(target=self._loop, args=(slot,), name=f"rankseo-worker-{slot}", daemon=True)
            for slot in range(self.concurrency)
        ]
        for thread in threads:
            thread.start()
        log.info("worker %s started with %d slots", self.worker_id, self.concurrency)
        try:
            while not self._stop.is_set():
                self._stop.wait(1.0)
        finally:
            self._stop.set()
            for thread in threads:
                thread.join(timeout=10)


def drain(max_jobs: int = 500, kinds: list[str] | None = None) -> int:
    """Run every runnable job to completion. Used by tests and the seed command."""
    executed = 0
    worker_id = f"drain:{os.getpid()}"
    while executed < max_jobs:
        with session_scope() as session:
            job = _claim_next(session, worker_id, kinds)
            if job is None:
                return executed
            _execute(session, job, worker_id)
            executed += 1
    return executed


def due_schedules(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)
