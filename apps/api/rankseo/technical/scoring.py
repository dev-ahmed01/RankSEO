"""Phase 7 technical health score.

A proprietary product heuristic, not a Google ranking signal (see
CLAUDE.md's instruction to document that distinction explicitly). The
same renormalise-don't-zero pattern used by Phase 3/4's scoring: a
category with no evaluable pages is dropped from the weighted average and
the remaining weights renormalised, rather than silently scored as a
perfect (or zero) 100.

Deduction model, deliberately not a flat sum per *issue*: open issues are
grouped by (category, rule_id) first, and each group's deduction is
``severity_points(max severity in the group) * reach_fraction`` where
``reach_fraction`` is the proportion of the site's pages the group's
*union* of affected pages actually covers. This is what stops "a
thousand distinct narrow issues" from outscoring "one issue that is
actually breaking most of the site" — the only way a category's
deduction gets large is if a rule's reach is genuinely large, or several
different rules each have real reach; narrow, single-page issues stay
small regardless of how many distinct rule types fire once each.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import TECH_ISSUE_OPEN_STATES, Page, TechnicalHealthSnapshot, TechnicalIssue

SCORING_VERSION = "technical-health-2026.01"

CATEGORY_WEIGHTS: dict[str, float] = {
    "crawling_indexing": 0.30,
    "canonical_international": 0.20,
    "metadata_onpage": 0.15,
    "links_architecture": 0.15,
    "structured_data": 0.10,
    "performance_accessibility": 0.10,
}

SEVERITY_POINTS: dict[str, float] = {"critical": 40.0, "high": 20.0, "medium": 8.0, "low": 3.0, "info": 0.0}


@dataclass(slots=True)
class CategoryScore:
    score: float
    deduction: float
    open_issue_count: int
    evaluable: bool


@dataclass(slots=True)
class HealthScoreResult:
    overall_score: float | None
    categories: dict[str, CategoryScore]
    coverage: dict[str, Any]
    is_provisional: bool
    rule_version: str


def compute_health_score(session: Session, *, site_id: str, workspace_id: str) -> HealthScoreResult:
    total_pages = session.execute(
        select(Page.id).where(Page.site_id == site_id, Page.workspace_id == workspace_id, Page.is_active.is_(True))
    ).scalars().all()
    page_count = len(total_pages)

    open_issues = list(
        session.execute(
            select(TechnicalIssue).where(
                TechnicalIssue.site_id == site_id,
                TechnicalIssue.workspace_id == workspace_id,
                TechnicalIssue.status.in_(TECH_ISSUE_OPEN_STATES),
            )
        ).scalars()
    )

    by_category_rule: dict[tuple[str, str], tuple[str, set[str]]] = {}
    for issue in open_issues:
        key = (issue.category, issue.rule_id)
        severity, pages = by_category_rule.get(key, (issue.severity, set()))
        pages = pages | set(issue.affected_page_ids or ([issue.page_id] if issue.page_id else []))
        best_severity = severity if SEVERITY_POINTS.get(severity, 0) >= SEVERITY_POINTS.get(issue.severity, 0) else issue.severity
        by_category_rule[key] = (best_severity, pages)

    categories: dict[str, CategoryScore] = {}
    for category in CATEGORY_WEIGHTS:
        evaluable = page_count > 0
        deduction = 0.0
        count = 0
        for (cat, _rule_id), (severity, pages) in by_category_rule.items():
            if cat != category:
                continue
            count += 1
            reach = min(1.0, len(pages) / page_count) if page_count else 0.0
            deduction += SEVERITY_POINTS.get(severity, 0.0) * reach
        deduction = min(100.0, deduction)
        categories[category] = CategoryScore(
            score=round(max(0.0, 100.0 - deduction), 1) if evaluable else 0.0,
            deduction=round(deduction, 1),
            open_issue_count=count,
            evaluable=evaluable,
        )

    evaluable_categories = {k: v for k, v in categories.items() if v.evaluable}
    if not evaluable_categories:
        overall: float | None = None
    else:
        weight_sum = sum(CATEGORY_WEIGHTS[k] for k in evaluable_categories)
        overall = round(
            sum(CATEGORY_WEIGHTS[k] * v.score for k, v in evaluable_categories.items()) / weight_sum, 1
        )

    return HealthScoreResult(
        overall_score=overall,
        categories=categories,
        coverage={
            "pages_total": page_count,
            "categories_evaluable": len(evaluable_categories),
            "categories_total": len(CATEGORY_WEIGHTS),
        },
        is_provisional=page_count < 10,
        rule_version=SCORING_VERSION,
    )


def record_snapshot(
    session: Session, *, site_id: str, workspace_id: str, audit_run_id: str | None
) -> TechnicalHealthSnapshot:
    result = compute_health_score(session, site_id=site_id, workspace_id=workspace_id)
    snapshot = TechnicalHealthSnapshot(
        workspace_id=workspace_id,
        site_id=site_id,
        audit_run_id=audit_run_id,
        rule_version=result.rule_version,
        overall_score=result.overall_score,
        category_scores={
            category: {
                "score": score.score,
                "deduction": score.deduction,
                "open_issue_count": score.open_issue_count,
                "weight": CATEGORY_WEIGHTS[category],
            }
            for category, score in result.categories.items()
        },
        coverage=result.coverage,
    )
    session.add(snapshot)
    session.flush()
    return snapshot
