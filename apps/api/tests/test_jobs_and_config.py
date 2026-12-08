"""Job queue behaviour and fail-closed production configuration."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from rankseo.config import Settings
from rankseo.db import utcnow
from rankseo.jobs import (
    DuplicateJobError,
    JobCancelled,
    JobContext,
    _claim_next,
    drain,
    enqueue,
    register,
    request_cancel,
    run_job_now,
)
from rankseo.models import (
    JOB_CANCELLED,
    JOB_CANCELLING,
    JOB_FAILED,
    JOB_QUEUED,
    JOB_RUNNING,
    JOB_SUCCEEDED,
    JobRun,
    Membership,
    Workspace,
)

CALLS: dict[str, int] = {}


@register("test_ok")
def _handler_ok(context: JobContext) -> dict[str, object]:
    CALLS["ok"] = CALLS.get("ok", 0) + 1
    context.set_progress(0.5, "halfway")
    return {"echo": context.payload.get("value")}


@register("test_fail")
def _handler_fail(context: JobContext) -> dict[str, object]:
    CALLS["fail"] = CALLS.get("fail", 0) + 1
    raise RuntimeError("deliberate failure")


@register("test_cancel")
def _handler_cancel(context: JobContext) -> dict[str, object]:
    raise JobCancelled("stopping early")


@register("test_check_cancel")
def _handler_check_cancel(context: JobContext) -> dict[str, object]:
    context.raise_if_cancelled()
    return {"ran": True}


@pytest.fixture()
def workspace(session) -> Workspace:
    workspace = Workspace(name="Jobs test", slug=f"jobs-{utcnow().timestamp()}", kind="live")
    session.add(workspace)
    session.commit()
    return workspace


def test_job_runs_and_records_its_result(session, workspace):
    CALLS.clear()
    job = enqueue(session, kind="test_ok", workspace_id=workspace.id, payload={"value": 42})
    session.commit()
    finished = run_job_now(job.id)
    assert finished.status == JOB_SUCCEEDED
    assert finished.result == {"echo": 42}
    assert finished.progress == 1.0
    assert finished.finished_at is not None
    assert CALLS["ok"] == 1


def test_unknown_job_kind_is_rejected_at_enqueue(session, workspace):
    with pytest.raises(ValueError):
        enqueue(session, kind="no_such_kind", workspace_id=workspace.id)


def test_idempotency_key_prevents_duplicate_concurrent_work(session, workspace):
    first = enqueue(
        session, kind="test_ok", workspace_id=workspace.id, idempotency_key="unique-key"
    )
    session.commit()
    with pytest.raises(DuplicateJobError) as excinfo:
        enqueue(session, kind="test_ok", workspace_id=workspace.id, idempotency_key="unique-key")
    assert excinfo.value.existing.id == first.id


def test_idempotency_key_is_released_after_completion(session, workspace):
    first = enqueue(session, kind="test_ok", workspace_id=workspace.id, idempotency_key="reusable")
    session.commit()
    run_job_now(first.id)
    session.expire_all()
    second = enqueue(session, kind="test_ok", workspace_id=workspace.id, idempotency_key="reusable")
    session.commit()
    assert second.id != first.id, "the same logical job must be runnable again once finished"


def test_failure_retries_with_backoff_then_fails_permanently(session, workspace):
    CALLS.clear()
    job = enqueue(session, kind="test_fail", workspace_id=workspace.id, max_attempts=2)
    session.commit()

    run_job_now(job.id)
    session.expire_all()
    reloaded = session.get(JobRun, job.id)
    assert reloaded.status == JOB_QUEUED, "the first failure must requeue for a retry"
    assert reloaded.run_after > utcnow(), "the retry must be delayed (backoff)"
    assert "deliberate failure" in reloaded.error

    reloaded.run_after = utcnow() - timedelta(seconds=1)
    session.commit()
    run_job_now(job.id)
    session.expire_all()
    final = session.get(JobRun, job.id)
    assert final.status == JOB_FAILED
    assert final.attempts == 2
    assert CALLS["fail"] == 2


def test_failure_detail_is_captured_without_crashing_the_worker(session, workspace):
    job = enqueue(session, kind="test_fail", workspace_id=workspace.id, max_attempts=1)
    session.commit()
    run_job_now(job.id)
    session.expire_all()
    reloaded = session.get(JobRun, job.id)
    assert reloaded.status == JOB_FAILED
    assert "RuntimeError" in reloaded.error


def test_handler_raising_cancelled_marks_the_job_cancelled(session, workspace):
    job = enqueue(session, kind="test_cancel", workspace_id=workspace.id)
    session.commit()
    finished = run_job_now(job.id)
    assert finished.status == JOB_CANCELLED


def test_cancelling_a_queued_job_is_immediate(session, workspace):
    job = enqueue(session, kind="test_ok", workspace_id=workspace.id)
    session.commit()
    assert request_cancel(session, job) is True
    session.commit()
    assert job.status == JOB_CANCELLED
    assert job.idempotency_key is None


def test_cancellation_is_observed_by_a_running_handler(session, workspace):
    job = enqueue(session, kind="test_check_cancel", workspace_id=workspace.id)
    job.cancel_requested_at = utcnow()
    job.status = JOB_CANCELLING
    session.commit()
    finished = run_job_now(job.id)
    assert finished.status == JOB_CANCELLED


def test_cancelling_a_finished_job_is_refused(session, workspace):
    job = enqueue(session, kind="test_ok", workspace_id=workspace.id)
    session.commit()
    run_job_now(job.id)
    session.expire_all()
    reloaded = session.get(JobRun, job.id)
    assert request_cancel(session, reloaded) is False


def test_claiming_respects_run_after(session, workspace):
    job = enqueue(
        session, kind="test_ok", workspace_id=workspace.id, run_after=utcnow() + timedelta(hours=1)
    )
    session.commit()
    assert _claim_next(session, "worker-1", None) is None
    job.run_after = utcnow() - timedelta(seconds=1)
    session.commit()
    claimed = _claim_next(session, "worker-1", None)
    assert claimed is not None and claimed.id == job.id
    assert claimed.status == JOB_RUNNING
    assert claimed.locked_by == "worker-1"


def test_claiming_filters_by_kind(session, workspace):
    enqueue(session, kind="test_ok", workspace_id=workspace.id)
    session.commit()
    assert _claim_next(session, "worker-1", ["test_fail"]) is None
    assert _claim_next(session, "worker-1", ["test_ok"]) is not None


def test_a_stale_running_job_is_reclaimed(session, workspace):
    job = enqueue(session, kind="test_ok", workspace_id=workspace.id)
    job.status = JOB_RUNNING
    job.heartbeat_at = utcnow() - timedelta(hours=2)
    job.locked_by = "dead-worker"
    session.commit()
    claimed = _claim_next(session, "fresh-worker", None)
    assert claimed is not None and claimed.id == job.id
    assert claimed.locked_by == "fresh-worker"


def test_drain_runs_every_due_job(session, workspace):
    CALLS.clear()
    for index in range(3):
        enqueue(session, kind="test_ok", workspace_id=workspace.id, payload={"value": index})
    session.commit()
    assert drain(max_jobs=10) == 3
    session.expire_all()
    statuses = {
        row.status
        for row in session.execute(select(JobRun).where(JobRun.kind == "test_ok")).scalars()
    }
    assert statuses == {JOB_SUCCEEDED}


def test_progress_updates_are_persisted(session, workspace):
    job = enqueue(session, kind="test_ok", workspace_id=workspace.id)
    session.commit()
    run_job_now(job.id)
    session.expire_all()
    reloaded = session.get(JobRun, job.id)
    assert reloaded.progress == 1.0
    assert reloaded.progress_message == "halfway"


# ----------------------------------------------------- fail-closed production
BASE_PROD = {
    "env": "production",
    "secret_key": "a" * 48,
    "token_encryption_key": "dGVzdC1rZXktdGVzdC1rZXktdGVzdC1rZXktdGVzdC0xMjM=",
    "database_url": "postgresql+psycopg://user:pass@db:5432/rankseo",
    "cookie_secure": True,
    "trusted_hosts": ["app.rankseo.example"],
    "allowed_origins": ["https://app.rankseo.example"],
    "crawl_allow_private_hosts": False,
}


def test_valid_production_config_is_accepted():
    settings = Settings(**BASE_PROD)
    assert settings.is_production is True


def test_production_trusted_hosts_always_includes_the_internal_api_hostname():
    """web's same-origin proxy always calls http://api:8000/... - confirmed
    by actually running the real production compose config end to end and
    finding every dashboard page load fail with "Invalid host header"
    until "api" was added. This must never regress to operator-memory
    alone (the configured domain is never enough by itself)."""
    settings = Settings(**BASE_PROD)
    assert "api" in settings.trusted_hosts
    assert "app.rankseo.example" in settings.trusted_hosts


def test_trusted_hosts_wildcard_is_left_alone():
    settings = Settings(env="development", trusted_hosts=["*"])
    assert settings.trusted_hosts == ["*"]


@pytest.mark.parametrize(
    "override,expected_fragment",
    [
        ({"secret_key": "dev-secret"}, "SECRET_KEY"),
        ({"secret_key": "short"}, "SECRET_KEY"),
        ({"token_encryption_key": ""}, "TOKEN_ENCRYPTION_KEY"),
        ({"database_url": "sqlite+pysqlite:///./rankseo.db"}, "PostgreSQL"),
        ({"cookie_secure": False}, "COOKIE_SECURE"),
        ({"trusted_hosts": ["*"]}, "TRUSTED_HOSTS"),
        ({"allowed_origins": ["http://insecure.example"]}, "https"),
        ({"crawl_allow_private_hosts": True}, "CRAWL_ALLOW_PRIVATE_HOSTS"),
    ],
)
def test_insecure_production_config_fails_closed(override, expected_fragment):
    with pytest.raises(ValueError) as excinfo:
        Settings(**{**BASE_PROD, **override})
    assert expected_fragment in str(excinfo.value)


def test_development_tolerates_defaults():
    settings = Settings(env="development", secret_key="dev-secret")
    assert settings.is_production is False
    assert settings.effective_token_key, "a key is derived outside production"


def test_production_reports_every_problem_at_once():
    with pytest.raises(ValueError) as excinfo:
        Settings(
            env="production",
            secret_key="dev-secret",
            token_encryption_key="",
            database_url="sqlite+pysqlite:///./x.db",
            cookie_secure=False,
            trusted_hosts=["*"],
        )
    message = str(excinfo.value)
    assert message.count("- ") >= 5, "all problems should be listed, not just the first"


def test_csv_origin_list_parsing():
    settings = Settings(allowed_origins="https://a.example, https://b.example")
    assert settings.allowed_origins == ["https://a.example", "https://b.example"]


def test_list_fields_read_a_comma_separated_environment_variable(monkeypatch):
    """Env vars are plain strings, not JSON, which pydantic-settings would otherwise assume."""
    monkeypatch.setenv("RANKSEO_ALLOWED_ORIGINS", "https://a.example,https://b.example")
    monkeypatch.setenv("RANKSEO_TRUSTED_HOSTS", "a.example, b.example")
    settings = Settings()
    assert settings.allowed_origins == ["https://a.example", "https://b.example"]
    # "api" is always appended (unless "*" is already present) - web's
    # same-origin proxy always calls the backend as http://api:8000,
    # so that internal hop's Host header is always "api", never the
    # public domain. See Settings._always_trust_the_internal_api_hostname.
    assert settings.trusted_hosts == ["a.example", "b.example", "api"]


def test_single_value_environment_variable_becomes_a_one_item_list(monkeypatch):
    monkeypatch.setenv("RANKSEO_ALLOWED_ORIGINS", "https://only.example")
    assert Settings().allowed_origins == ["https://only.example"]


def test_workspace_membership_fixture_is_isolated(session, workspace):
    """Sanity check that the per-test cleanup really empties the database."""
    assert session.execute(select(Membership)).scalars().all() == []


# ----------------------- confidence columns must fit their own vocabulary
def test_every_confidence_column_fits_insufficient_evidence():
    """Confirmed by actually inserting "insufficient_evidence" (21 chars)
    into a String(20) `confidence` column on real PostgreSQL:
    StringDataRightTruncation. SQLite never enforces VARCHAR length at
    all, so no SQLite-based test could ever have caught this - this
    check works on either backend, by reading the column's own declared
    length directly rather than relying on a real database to enforce
    it. Every model with a column literally named `confidence` or
    `min_evidence_confidence` must be wide enough for the longest real
    value this codebase's own confidence vocabulary uses
    ("insufficient_evidence"), not just the short ones ("medium",
    "high", "low") that happened to be used as every column's default."""
    from sqlalchemy import String

    from rankseo import models as models_module

    longest_real_value = "insufficient_evidence"
    checked = 0
    for name in dir(models_module):
        cls = getattr(models_module, name)
        mapper = getattr(cls, "__mapper__", None)
        if mapper is None:
            continue
        for column in mapper.columns:
            if column.name not in ("confidence", "min_evidence_confidence"):
                continue
            if not isinstance(column.type, String) or column.type.length is None:
                continue
            checked += 1
            assert column.type.length >= len(longest_real_value), (
                f"{cls.__name__}.{column.name} is String({column.type.length}), "
                f"too narrow for {longest_real_value!r} ({len(longest_real_value)} chars)"
            )
    assert checked >= 8, "expected to find all 8 known confidence-vocabulary columns"
