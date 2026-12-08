"""Phase 12.1: subscription plans, as data.

CLAUDE.md: "do not hardcode unvalidated commercial assumptions into the
core architecture." The four proposed plans below are seed DATA (via
`seed_default_plans`), not Python constants the enforcement code
branches on - `rankseo/billing/usage.py` reads a workspace's actual
`Plan.limits` dict at check time, so changing a limit or adding a plan
is a database update, never a deploy.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Plan

DEFAULT_PLANS: list[dict] = [
    {
        "code": "starter", "name": "Starter", "monthly_price_cents": 4900, "currency": "USD",
        "limits": {"max_sites": 1, "max_pages_per_crawl": 1000, "max_team_members": 2, "max_competitor_monitors": 0},
        "features": ["core_seo_intelligence", "technical_audit", "opportunities"],
    },
    {
        "code": "growth", "name": "Growth", "monthly_price_cents": 14900, "currency": "USD",
        "limits": {"max_sites": 5, "max_pages_per_crawl": 5000, "max_team_members": 5, "max_competitor_monitors": 3},
        "features": ["core_seo_intelligence", "technical_audit", "opportunities", "advanced_optimisation", "experimentation"],
    },
    {
        "code": "professional", "name": "Professional", "monthly_price_cents": 34900, "currency": "USD",
        "limits": {"max_sites": 15, "max_pages_per_crawl": 20000, "max_team_members": 15, "max_competitor_monitors": 10},
        "features": ["core_seo_intelligence", "technical_audit", "opportunities", "advanced_optimisation", "experimentation", "revenue_intelligence", "advanced_reporting"],
    },
    {
        "code": "agency", "name": "Agency", "monthly_price_cents": 69900, "currency": "USD",
        "limits": {"max_sites": 50, "max_pages_per_crawl": 50000, "max_team_members": 50, "max_competitor_monitors": 50, "max_client_workspaces": 25},
        "features": ["core_seo_intelligence", "technical_audit", "opportunities", "advanced_optimisation", "experimentation", "revenue_intelligence", "advanced_reporting", "agency_management", "team_management"],
    },
]


def seed_default_plans(session: Session) -> int:
    created = 0
    for data in DEFAULT_PLANS:
        existing = session.execute(select(Plan).where(Plan.code == data["code"])).scalar_one_or_none()
        if existing is None:
            session.add(Plan(**data))
            created += 1
    session.flush()
    return created
