"""Phase 12.3: usage metering, enforced server-side.

Race-condition safety: `increment` issues one atomic SQL UPDATE
(`count = count + 1`), relying on the database engine's own guarantee
that a single UPDATE's read-modify-write is indivisible - both SQLite
and PostgreSQL provide this without an explicit row lock. Two
concurrent requests incrementing the same counter can never lose an
increment, which a naive "read count, then write count+1 in Python"
pattern could.

Enforcement never trusts a cached plan: `check_limit` reads the
workspace's live `Subscription` + `Plan.limits` on every call.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..models import Plan, Subscription, UsageCounter

DEFAULT_LIMITS = {"max_sites": 1, "max_pages_per_crawl": 1000, "max_team_members": 2, "max_competitor_monitors": 0}


class UsageLimitExceeded(Exception):
    def __init__(self, metric: str, limit: int, current: int) -> None:
        super().__init__(f"Usage limit exceeded for '{metric}': {current} >= {limit}")
        self.metric = metric
        self.limit = limit
        self.current = current


def _current_period(today: date | None = None) -> str:
    d = today or date.today()
    return f"{d.year:04d}-{d.month:02d}"


def plan_limits(session: Session, workspace_id: str) -> dict:
    subscription = session.execute(select(Subscription).where(Subscription.workspace_id == workspace_id)).scalar_one_or_none()
    if subscription is None:
        return DEFAULT_LIMITS
    plan = session.execute(select(Plan).where(Plan.id == subscription.plan_id)).scalar_one_or_none()
    if plan is None:
        return DEFAULT_LIMITS
    return plan.limits or DEFAULT_LIMITS


@dataclass(slots=True)
class UsageSnapshot:
    metric: str
    count: int
    limit: int | None  # None means unbounded / not tracked as a hard limit


def get_usage(session: Session, workspace_id: str, metric: str, *, period: str | None = None) -> UsageSnapshot:
    row_period = period or _current_period()
    counter = session.execute(
        select(UsageCounter).where(UsageCounter.workspace_id == workspace_id, UsageCounter.metric == metric, UsageCounter.period == row_period)
    ).scalar_one_or_none()
    limits = plan_limits(session, workspace_id)
    limit_key = f"max_{metric}" if not metric.startswith("max_") else metric
    return UsageSnapshot(metric=metric, count=counter.count if counter else 0, limit=limits.get(limit_key))


def check_limit(session: Session, workspace_id: str, metric: str, limit_key: str, *, period: str | None = None) -> None:
    """Raises UsageLimitExceeded if the workspace is already at or over
    its plan's limit for this metric. Call BEFORE the action that would
    increment, not after - this is an admission check, not a report."""
    limits = plan_limits(session, workspace_id)
    limit = limits.get(limit_key)
    if limit is None:
        return  # no configured limit for this metric - unbounded by design, not a missing signal
    snapshot = get_usage(session, workspace_id, metric, period=period)
    if snapshot.count >= limit:
        raise UsageLimitExceeded(metric, limit, snapshot.count)


def check_standing_limit(session: Session, workspace_id: str, limit_key: str, current_count: int) -> None:
    """For cumulative/standing resources (sites, team members, competitor
    monitors) where the limit is against the live count of existing rows -
    unlike check_limit/increment's period-keyed counters below, which fit
    metered, monthly-resetting actions (crawl jobs, API requests) but
    would incorrectly let a standing resource's limit "reset" every
    month even though the rows it counts never went away. Callers pass
    the real current count (e.g. a COUNT(*) of Site rows for this
    workspace), not a UsageCounter row."""
    limits = plan_limits(session, workspace_id)
    limit = limits.get(limit_key)
    if limit is None:
        return  # no configured limit for this metric - unbounded by design
    if current_count >= limit:
        raise UsageLimitExceeded(limit_key, limit, current_count)


def increment(session: Session, workspace_id: str, metric: str, *, by: int = 1, period: str | None = None) -> int:
    """Atomic upsert. On PostgreSQL this is a single INSERT ... ON
    CONFLICT DO UPDATE statement, so two concurrent first-writers for
    the same (workspace, metric, period) can never both reach a plain
    INSERT and violate the unique constraint - the documented hazard
    with a naive 'UPDATE; if no row, INSERT' sequence. SQLite has no
    equivalent concurrent-writer scenario in this codebase (the dev/
    test suite runs single-threaded against it, same as jobs.py's
    SELECT FOR UPDATE, which is also PostgreSQL-only)."""
    row_period = period or _current_period()
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        stmt = pg_insert(UsageCounter).values(workspace_id=workspace_id, metric=metric, period=row_period, count=by)
        stmt = stmt.on_conflict_do_update(
            index_elements=["workspace_id", "metric", "period"],
            set_={"count": UsageCounter.count + by},
        ).returning(UsageCounter.count)
        return session.execute(stmt).scalar_one()

    result = session.execute(
        update(UsageCounter)
        .where(UsageCounter.workspace_id == workspace_id, UsageCounter.metric == metric, UsageCounter.period == row_period)
        .values(count=UsageCounter.count + by)
        .returning(UsageCounter.count)
    )
    row = result.first()
    if row is not None:
        return row[0]
    session.add(UsageCounter(workspace_id=workspace_id, metric=metric, period=row_period, count=by))
    session.flush()
    return by
