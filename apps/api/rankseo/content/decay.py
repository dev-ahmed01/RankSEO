"""Phase 8.3: content decay intelligence.

Classifies *why* a page's performance declined, using the same
complete-equal-length-window comparison Phase 3 already requires
(``metrics.build_comparison_windows``) - never an incomplete trailing
period against a complete one. A decline is reported as one of a small
set of causes, each with its own evidence; "insufficient_evidence" is a
first-class outcome, not a fallback error.

Deliberately not a duplicate of Phase 3's existing cluster-level
``declining_performance`` opportunity: that flags "this query cluster is
declining" without saying why. This module adds the *why*, at the page
level, and is the one place in Batch 3 that reads a Phase 7
``TechnicalIssue`` as part of another module's own evidence - the
cross-module integration CLAUDE.md's Batch 3 brief asks for.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..metrics import build_comparison_windows, pct_change, safe_ctr, totals_from_rows, weighted_position
from ..models import (
    OPP_NEW,
    TECH_ISSUE_OPEN_STATES,
    Opportunity,
    Page,
    SearchPageDaily,
    SearchPageQueryDaily,
    Site,
    TechnicalIssue,
)

RULE_VERSION = "content-decay-2026.01"
TYPE_CONTENT_DECAY = "content_decay"
MIN_IMPRESSIONS_FOR_EVIDENCE = 30
MATERIAL_DECLINE_PCT = -0.20  # a 20%+ drop is treated as material, not noise

CAUSE_REDUCED_DEMAND = "reduced_search_demand"
CAUSE_RANKING_DECLINE = "ranking_decline"
CAUSE_CTR_DECLINE = "ctr_decline"
CAUSE_TECHNICAL_REGRESSION = "technical_regression"
CAUSE_QUERY_COMPOSITION_CHANGE = "query_composition_change"
CAUSE_CONTENT_RELEVANCE_DECLINE = "possible_content_relevance_decline"
CAUSE_INSUFFICIENT_EVIDENCE = "insufficient_evidence"
CAUSE_NO_DECLINE = "no_material_decline"


@dataclass(slots=True)
class DecayFinding:
    page_id: str
    cause: str
    clicks_change_pct: float | None
    impressions_change_pct: float | None
    position_change: float | None
    ctr_change_pct: float | None
    query_overlap: float | None
    has_open_technical_issue: bool
    evidence: dict


def _window_totals(session: Session, site: Site, page_id: str, start, end):
    rows = session.execute(
        select(SearchPageDaily).where(
            SearchPageDaily.site_id == site.id, SearchPageDaily.page_id == page_id,
            SearchPageDaily.date >= start, SearchPageDaily.date <= end,
        )
    ).scalars().all()
    return totals_from_rows(rows, grain="page_daily")


def _top_queries(session: Session, site: Site, page_id: str, start, end, limit: int = 10) -> set[str]:
    rows = session.execute(
        select(SearchPageQueryDaily.query_normalised, func.sum(SearchPageQueryDaily.impressions))
        .where(
            SearchPageQueryDaily.site_id == site.id, SearchPageQueryDaily.page_id == page_id,
            SearchPageQueryDaily.date >= start, SearchPageQueryDaily.date <= end,
        )
        .group_by(SearchPageQueryDaily.query_normalised)
        .order_by(func.sum(SearchPageQueryDaily.impressions).desc())
        .limit(limit)
    ).all()
    return {row[0] for row in rows}


def classify_decay(
    session: Session, *, site: Site, page: Page, final_through, window_days: int = 28,
) -> DecayFinding:
    windows = build_comparison_windows(final_through=final_through, days=window_days)
    current = _window_totals(session, site, page.id, windows.current_start, windows.current_end)
    prior = _window_totals(session, site, page.id, windows.prior_start, windows.prior_end)

    evidence = {"window": windows.as_dict()}
    if prior.impressions < MIN_IMPRESSIONS_FOR_EVIDENCE or current.impressions < MIN_IMPRESSIONS_FOR_EVIDENCE:
        return DecayFinding(page.id, CAUSE_INSUFFICIENT_EVIDENCE, None, None, None, None, None, False, evidence)

    clicks_change = pct_change(current.clicks, prior.clicks)
    impressions_change = pct_change(current.impressions, prior.impressions)
    current_position = weighted_position(current.sum_top_position, current.impressions)
    prior_position = weighted_position(prior.sum_top_position, prior.impressions)
    position_change = (
        round(current_position - prior_position, 2) if current_position is not None and prior_position is not None else None
    )
    current_ctr = safe_ctr(current.clicks, current.impressions)
    prior_ctr = safe_ctr(prior.clicks, prior.impressions)
    ctr_change = pct_change(current_ctr, prior_ctr)

    evidence.update({
        "current": {"clicks": current.clicks, "impressions": current.impressions, "ctr": current_ctr, "position": current_position},
        "prior": {"clicks": prior.clicks, "impressions": prior.impressions, "ctr": prior_ctr, "position": prior_position},
    })

    if clicks_change is None or clicks_change > MATERIAL_DECLINE_PCT:
        return DecayFinding(page.id, CAUSE_NO_DECLINE, clicks_change, impressions_change, position_change, ctr_change, None, False, evidence)

    current_queries = _top_queries(session, site, page.id, windows.current_start, windows.current_end)
    prior_queries = _top_queries(session, site, page.id, windows.prior_start, windows.prior_end)
    overlap = None
    if prior_queries:
        overlap = round(len(current_queries & prior_queries) / len(prior_queries), 2)
    evidence["top_query_overlap"] = overlap

    open_technical = session.execute(
        select(TechnicalIssue.id).where(
            TechnicalIssue.site_id == site.id, TechnicalIssue.page_id == page.id,
            TechnicalIssue.status.in_(TECH_ISSUE_OPEN_STATES),
            TechnicalIssue.category.in_(("crawling_indexing", "canonical_international")),
        ).limit(1)
    ).first()
    has_open_technical_issue = open_technical is not None

    # Order matters: a confirmed technical regression or an outright
    # demand collapse are the most confidently diagnosable; everything
    # else is a softer, review-required signal.
    if has_open_technical_issue:
        cause = CAUSE_TECHNICAL_REGRESSION
    elif impressions_change is not None and impressions_change <= MATERIAL_DECLINE_PCT and (position_change is None or abs(position_change) < 1.0):
        cause = CAUSE_REDUCED_DEMAND
    elif position_change is not None and position_change >= 1.0:
        cause = CAUSE_RANKING_DECLINE
    elif overlap is not None and overlap < 0.5:
        cause = CAUSE_QUERY_COMPOSITION_CHANGE
    elif ctr_change is not None and ctr_change <= MATERIAL_DECLINE_PCT and (position_change is None or position_change < 1.0):
        cause = CAUSE_CTR_DECLINE
    else:
        cause = CAUSE_CONTENT_RELEVANCE_DECLINE

    return DecayFinding(
        page.id, cause, clicks_change, impressions_change, position_change, ctr_change, overlap,
        has_open_technical_issue, evidence,
    )


@dataclass(slots=True)
class DecayOutcome:
    created: int
    updated: int
    closed: int
    insufficient_evidence: int
    no_decline: int


def run_content_decay_detection(
    session: Session, *, site: Site, final_through, trigger: str = "manual", page_ids: list[str] | None = None,
) -> DecayOutcome:
    query = select(Page).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.is_active.is_(True), Page.status_code == 200)
    if page_ids:
        query = query.where(Page.id.in_(page_ids))
    pages = list(session.execute(query.limit(2000)).scalars())

    created = updated = insufficient = no_decline = 0
    seen_keys: set[str] = set()
    now = utcnow()
    for page in pages:
        finding = classify_decay(session, site=site, page=page, final_through=final_through)
        if finding.cause == CAUSE_INSUFFICIENT_EVIDENCE:
            insufficient += 1
            continue
        if finding.cause == CAUSE_NO_DECLINE:
            no_decline += 1
            continue
        dedupe_key = f"{TYPE_CONTENT_DECAY}:{page.id}"
        seen_keys.add(dedupe_key)
        existing = session.execute(
            select(Opportunity).where(Opportunity.site_id == site.id, Opportunity.dedupe_key == dedupe_key)
        ).scalar_one_or_none()
        is_new = existing is None
        opp = existing or Opportunity(
            workspace_id=site.workspace_id, site_id=site.id, dedupe_key=dedupe_key, type=TYPE_CONTENT_DECAY,
            status=OPP_NEW,
        )
        opp.kind = "diagnosis"
        opp.page_id = page.id
        opp.page_url = page.url
        opp.title = f"Content decay ({finding.cause.replace('_', ' ')}) on {page.url_path}"[:300]
        opp.recommended_action = "content_review"
        opp.recommendation_detail = _recommendation_for_cause(finding.cause)
        opp.reason_codes = [finding.cause]
        opp.explanation = (
            f"Clicks changed {('%+.0f%%' % (finding.clicks_change_pct * 100)) if finding.clicks_change_pct is not None else 'n/a'} "
            f"over the comparison window. Diagnosed cause: {finding.cause.replace('_', ' ')}. This is a diagnosis, "
            "not a confirmed root cause - review before acting."
        )
        opp.score = None
        opp.score_display = None
        opp.score_components = {
            "cause": finding.cause,
            "clicks_change_pct": finding.clicks_change_pct,
            "impressions_change_pct": finding.impressions_change_pct,
            "position_change": finding.position_change,
            "ctr_change_pct": finding.ctr_change_pct,
            "top_query_overlap": finding.query_overlap,
            "has_open_technical_issue": finding.has_open_technical_issue,
        }
        opp.requires_review = True
        opp.is_provisional = True
        opp.confidence = "review_required"
        opp.rule_version = RULE_VERSION
        opp.last_evaluated_at = now
        if is_new:
            session.add(opp)
            created += 1
        else:
            updated += 1
        session.flush()

    closed = 0
    existing_rows = session.execute(
        select(Opportunity).where(
            Opportunity.site_id == site.id, Opportunity.type == TYPE_CONTENT_DECAY, Opportunity.status != "dismissed",
        )
    ).scalars()
    for row in existing_rows:
        if row.dedupe_key not in seen_keys and row.status == OPP_NEW:
            row.status = "dismissed"
            row.status_note = "Auto-closed: decline no longer detected in the latest run."
            closed += 1

    return DecayOutcome(created=created, updated=updated, closed=closed, insufficient_evidence=insufficient, no_decline=no_decline)


def _recommendation_for_cause(cause: str) -> str:
    return {
        CAUSE_REDUCED_DEMAND: "Overall search demand for this topic appears to have fallen. No content action is implied by demand alone.",
        CAUSE_RANKING_DECLINE: "Average ranking position worsened. Investigate ranking factors before assuming a content problem.",
        CAUSE_CTR_DECLINE: "Position held but click-through rate fell. Review title/description against current SERP competition.",
        CAUSE_TECHNICAL_REGRESSION: "An open technical issue on this page overlaps with the decline window. Resolve the technical issue first.",
        CAUSE_QUERY_COMPOSITION_CHANGE: "The mix of queries landing on this page changed materially. Confirm the page still matches current demand.",
        CAUSE_CONTENT_RELEVANCE_DECLINE: "No single confirmed cause - content relevance decline is the best-supported remaining explanation. Review manually.",
    }.get(cause, "Review manually.")
