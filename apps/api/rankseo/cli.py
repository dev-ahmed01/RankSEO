"""Operator CLI: ``python -m rankseo.cli <command>``.

Commands
--------
``init-db``        run Alembic migrations to head
``create-owner``   create the first owner account and its live workspace
``seed-demo``      create the two labelled demonstration workspaces
``seed-scale``     add synthetic pages/queries for the scalability smoke test
``run-jobs``       drain the job queue once (useful without a long-running worker)
``sweep-experiments``  evaluate every site's due experiments (run from cron)
``check-config``   report configuration problems, with production rules applied
``routes``         list every API route
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time

from sqlalchemy import func, select

from . import tasks  # noqa: F401 - registers job handlers
from .audit import record_audit
from .config import Settings, generate_secret, get_settings
from .db import session_scope
from .fixtures.demo import DEMO_BUSINESSES, business_by_key, seed_demo_workspace
from .intelligence.opportunities import run_opportunity_detection
from .jobs import drain
from .models import ROLE_OWNER, Membership, Opportunity, Page, SearchPageQueryDaily, User, Workspace
from .security import PasswordPolicyError, hash_password

log = logging.getLogger("rankseo.cli")


def cmd_init_db(args: argparse.Namespace) -> int:
    from alembic.config import Config

    from alembic import command

    config = Config("alembic.ini")
    command.upgrade(config, args.revision)
    print(f"migrations applied to {args.revision}")
    return 0


def cmd_create_owner(args: argparse.Namespace) -> int:
    from .api.auth import EMAIL_RE, normalise_email, slugify

    email = normalise_email(args.email)
    if not EMAIL_RE.match(email):
        print("error: that is not a valid email address", file=sys.stderr)
        return 2
    password = args.password
    generated = False
    if not password:
        password = f"Rank-{generate_secret(12)[:18]}!7"
        generated = True
    try:
        password_hash = hash_password(password)
    except PasswordPolicyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    with session_scope() as session:
        existing = session.execute(select(User).where(User.email_normalised == email)).scalar_one_or_none()
        if existing is not None:
            print(f"error: {email} already exists", file=sys.stderr)
            return 1
        user = User(
            email=args.email.strip(),
            email_normalised=email,
            full_name=args.name,
            password_hash=password_hash,
            is_platform_admin=True,
        )
        session.add(user)
        session.flush()
        workspace = Workspace(
            name=args.workspace,
            slug=slugify(args.workspace, generate_secret(3)[:6].lower()),
            kind="live",
            created_by_id=user.id,
        )
        session.add(workspace)
        session.flush()
        session.add(Membership(workspace_id=workspace.id, user_id=user.id, role=ROLE_OWNER))
        record_audit(
            session,
            workspace_id=workspace.id,
            action="auth.owner_created_cli",
            actor=user,
            target_type="user",
            target_id=user.id,
            summary=f"Owner {user.email} created via CLI with workspace {workspace.name}",
        )
    print(f"owner created: {args.email}")
    print(f"workspace:     {args.workspace}")
    if generated:
        print(f"password:      {password}")
        print("Store this now; it is not recoverable and is never logged.")
    return 0


def cmd_seed_demo(args: argparse.Namespace) -> int:
    owner_id: str | None = None
    with session_scope() as session:
        owner = session.execute(
            select(User).join(Membership, Membership.user_id == User.id).where(Membership.role == ROLE_OWNER)
        ).scalars().first()
        owner_id = owner.id if owner else None

        keys = args.business or [business.key for business in DEMO_BUSINESSES]
        for key in keys:
            business = business_by_key(key)
            started = time.perf_counter()
            workspace, site = seed_demo_workspace(
                session, business, owner_user_id=owner_id, days=args.days
            )
            if owner_id:
                existing = session.execute(
                    select(Membership).where(
                        Membership.workspace_id == workspace.id, Membership.user_id == owner_id
                    )
                ).scalar_one_or_none()
                if existing is None:
                    session.add(
                        Membership(workspace_id=workspace.id, user_id=owner_id, role=ROLE_OWNER)
                    )
            session.flush()
            print(
                f"seeded {business.key}: workspace={workspace.slug} site={site.id} "
                f"in {time.perf_counter() - started:.1f}s"
            )
            if args.run_intelligence:
                outcome = run_opportunity_detection(session, site=site, trigger="seed")
                print(
                    f"  intelligence: {outcome.clusters} clusters, {outcome.created} opportunities, "
                    f"{outcome.excluded} clusters excluded"
                )
    return 0


def cmd_seed_scale(args: argparse.Namespace) -> int:
    """Seed the scalability fixture: N pages and M query rows in a demo workspace."""
    with session_scope() as session:
        business = business_by_key(args.business)
        started = time.perf_counter()
        workspace, site = seed_demo_workspace(
            session,
            business,
            days=args.days,
            extra_pages=args.pages,
            extra_queries=args.queries,
        )
        session.flush()
        page_count = session.execute(
            select(func.count(Page.id)).where(Page.site_id == site.id)
        ).scalar_one()
        row_count = session.execute(
            select(func.count(SearchPageQueryDaily.id)).where(SearchPageQueryDaily.site_id == site.id)
        ).scalar_one()
        elapsed = time.perf_counter() - started
        print(
            json.dumps(
                {
                    "workspace": workspace.slug,
                    "site_id": site.id,
                    "pages": int(page_count),
                    "page_query_rows": int(row_count),
                    "seconds": round(elapsed, 2),
                },
                indent=2,
            )
        )
    return 0


def cmd_run_jobs(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    count = drain(max_jobs=args.max_jobs)
    print(f"executed {count} job(s) in {time.perf_counter() - started:.1f}s")
    return 0


def cmd_sweep_experiments(args: argparse.Namespace) -> int:
    """Enqueue (and, unless --no-drain, immediately run) an experiment
    sweep for every site that has at least one measuring experiment.

    Meant to be invoked by a host-level cron job — see
    docs/EXPERIMENTATION_ENGINE.md for the recommended cadence. Consistent
    with Batch 1's documented architecture decision not to run an
    in-process Celery/Redis-style beat scheduler.
    """
    from .db import utcnow
    from .jobs import DuplicateJobError, enqueue
    from .models import EXPERIMENT_STATUS_MEASURING, Experiment, Site
    from .tasks import JOB_EXPERIMENT_SWEEP

    queued = 0
    # One sweep per site per UTC calendar day: a deterministic idempotency
    # key so an overlapping or re-fired cron invocation (a slow previous
    # run still finishing, a misconfigured schedule, an operator running
    # the command twice by hand) can never queue a second concurrent sweep
    # for the same site — enqueue()'s existing duplicate-prevention only
    # triggers when a key is actually supplied.
    today = utcnow().date().isoformat()
    with session_scope() as session:
        site_ids = {
            row[0] for row in session.execute(
                select(Experiment.site_id).where(Experiment.status == EXPERIMENT_STATUS_MEASURING).distinct()
            ).all()
        }
        for site_id in site_ids:
            site = session.get(Site, site_id)
            if site is None:
                continue
            try:
                enqueue(
                    session, kind=JOB_EXPERIMENT_SWEEP, workspace_id=site.workspace_id, site_id=site.id, payload={},
                    idempotency_key=f"experiment_sweep:{site.id}:{today}",
                )
                queued += 1
            except DuplicateJobError:
                pass
        session.commit()
    print(f"queued {queued} experiment sweep job(s) across {len(site_ids)} site(s) with measuring experiments")
    if not args.no_drain:
        count = drain(max_jobs=args.max_jobs)
        print(f"executed {count} job(s)")
    return 0


def cmd_check_config(args: argparse.Namespace) -> int:
    problems: list[str] = []
    try:
        settings = get_settings()
    except Exception as exc:  # noqa: BLE001
        print(f"configuration is invalid:\n{exc}", file=sys.stderr)
        return 1
    print(f"environment:        {settings.env}")
    print(f"database:           {settings.database_url.split('@')[-1]}")
    print(f"api prefix:         {settings.api_prefix}")
    print(f"cookie secure:      {settings.cookie_secure}")
    print(f"allowed origins:    {', '.join(settings.allowed_origins)}")
    print(f"google oauth:       {'configured' if settings.google_client_id else 'NOT configured'}")
    print(f"token encryption:   {'explicit key' if settings.token_encryption_key else 'derived from secret key'}")
    if settings.env != "production":
        try:
            Settings(
                **{
                    **settings.model_dump(),
                    "env": "production",
                }
            )
            print("production readiness: would pass")
        except Exception as exc:  # noqa: BLE001
            print("production readiness: WOULD FAIL")
            for line in str(exc).splitlines():
                if line.strip().startswith("-"):
                    print(f"  {line.strip()}")
                    problems.append(line.strip())
    return 0 if not args.strict or not problems else 1


def cmd_routes(args: argparse.Namespace) -> int:
    from .app import create_app

    app = create_app()
    rows: list[tuple[str, str]] = []

    def walk(routes) -> None:
        for route in routes:
            sub = getattr(route, "routes", None)
            if sub:
                walk(sub)
                continue
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None)
            if path and methods:
                for method in sorted(methods - {"HEAD", "OPTIONS"}):
                    rows.append((method, path))

    walk(app.routes)
    for method, path in sorted(set(rows), key=lambda item: (item[1], item[0])):
        print(f"{method:7} {path}")
    print(f"\n{len(set(rows))} route(s)")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    with session_scope() as session:
        rows = []
        for workspace in session.execute(select(Workspace).order_by(Workspace.kind.desc())).scalars():
            pages = session.execute(
                select(func.count(Page.id)).where(Page.workspace_id == workspace.id)
            ).scalar_one()
            query_rows = session.execute(
                select(func.count(SearchPageQueryDaily.id)).where(
                    SearchPageQueryDaily.workspace_id == workspace.id
                )
            ).scalar_one()
            opportunities = session.execute(
                select(func.count(Opportunity.id)).where(Opportunity.workspace_id == workspace.id)
            ).scalar_one()
            rows.append(
                {
                    "workspace": workspace.slug,
                    "kind": workspace.kind,
                    "pages": int(pages),
                    "page_query_rows": int(query_rows),
                    "opportunities": int(opportunities),
                }
            )
        print(json.dumps(rows, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rankseo", description="RankSEO operator CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="run database migrations")
    p.add_argument("--revision", default="head")
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("create-owner", help="create the first owner account")
    p.add_argument("--email", required=True)
    p.add_argument("--password", default=None, help="omit to generate a strong one")
    p.add_argument("--name", default=None)
    p.add_argument("--workspace", default="My workspace")
    p.set_defaults(func=cmd_create_owner)

    p = sub.add_parser("seed-demo", help="seed the labelled demonstration workspaces")
    p.add_argument("--business", action="append", choices=[b.key for b in DEMO_BUSINESSES])
    p.add_argument("--days", type=int, default=120)
    p.add_argument("--run-intelligence", action="store_true")
    p.set_defaults(func=cmd_seed_demo)

    p = sub.add_parser("seed-scale", help="seed the scalability fixture")
    p.add_argument("--business", default="accommodation", choices=[b.key for b in DEMO_BUSINESSES])
    p.add_argument("--pages", type=int, default=1000)
    p.add_argument("--queries", type=int, default=500)
    p.add_argument("--days", type=int, default=120)
    p.set_defaults(func=cmd_seed_scale)

    p = sub.add_parser("run-jobs", help="drain the job queue once")
    p.add_argument("--max-jobs", type=int, default=100)
    p.set_defaults(func=cmd_run_jobs)

    p = sub.add_parser("sweep-experiments", help="evaluate every site's due experiments (run from cron)")
    p.add_argument("--max-jobs", type=int, default=100)
    p.add_argument("--no-drain", action="store_true", help="only enqueue; let a separate worker process the jobs")
    p.set_defaults(func=cmd_sweep_experiments)

    p = sub.add_parser("check-config", help="report configuration problems")
    p.add_argument("--strict", action="store_true", help="exit non-zero if production checks would fail")
    p.set_defaults(func=cmd_check_config)

    p = sub.add_parser("routes", help="list API routes")
    p.set_defaults(func=cmd_routes)

    p = sub.add_parser("stats", help="print row counts per workspace")
    p.set_defaults(func=cmd_stats)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=get_settings().log_level.upper(), format="%(levelname)s %(message)s")
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
