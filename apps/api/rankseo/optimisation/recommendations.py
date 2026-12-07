"""Orchestration: accepted opportunity (or a directly-targeted page) ->
profile -> generated candidates -> validated and scored -> a reviewable
recommendation, with its full Detected -> ... -> Retained/Rollback lifecycle
enforced server-side.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..db import utcnow
from ..experiments.learning import LearningAdjustment, strategy_ranking_adjustment
from ..intelligence.normalise import normalise_query, tokenise
from ..intelligence.opportunities import TYPE_DUPLICATE_METADATA, TYPE_LOW_CTR, TYPE_MISSING_METADATA
from ..models import (
    CANDIDATE_GENERATED,
    CANDIDATE_REJECTED,
    CANDIDATE_SELECTED,
    OPP_ACCEPTED,
    RECOMMENDATION_APPROVED,
    RECOMMENDATION_CANCELLED,
    RECOMMENDATION_CANDIDATE_GENERATED,
    RECOMMENDATION_DETECTED,
    RECOMMENDATION_FAILED,
    RECOMMENDATION_MEASURING,
    RECOMMENDATION_NON_TERMINAL,
    RECOMMENDATION_PUBLISHED,
    RECOMMENDATION_REJECTED,
    RECOMMENDATION_RETAINED,
    RECOMMENDATION_ROLLBACK,
    RECOMMENDATION_SCHEDULED,
    RECOMMENDATION_SUPERSEDED,
    RECOMMENDATION_UNDER_REVIEW,
    RECOMMENDATION_VALIDATED,
    BusinessProfile,
    MetadataCandidate,
    MetadataCandidateValidation,
    Opportunity,
    OptimisationApproval,
    OptimisationRecommendation,
    Page,
    QueryCluster,
    Site,
    User,
)
from .generator import (
    GenerationContext,
    content_fingerprint,
    generate_candidates,
    match_served_location,
    match_served_service,
)
from .profile import build_profile
from .scoring import MetadataWeights, compute_metadata_score
from .validation import estimate_pixel_width, score_candidate, validate_candidate

# Explicit, server-enforced state machine. Every key not listed, and every
# value not in the listed set, is refused by `apply_transition`.
TRANSITIONS: dict[str, set[str]] = {
    RECOMMENDATION_DETECTED: {RECOMMENDATION_CANDIDATE_GENERATED, RECOMMENDATION_FAILED},
    RECOMMENDATION_CANDIDATE_GENERATED: {RECOMMENDATION_VALIDATED, RECOMMENDATION_FAILED},
    RECOMMENDATION_VALIDATED: {RECOMMENDATION_UNDER_REVIEW, RECOMMENDATION_FAILED},
    RECOMMENDATION_UNDER_REVIEW: {RECOMMENDATION_APPROVED, RECOMMENDATION_REJECTED, RECOMMENDATION_CANCELLED},
    # FAILED is reachable from APPROVED too: revalidation (see
    # `revalidate_before_publish`) can run as soon as a recommendation is
    # approved, not only once it has been scheduled.
    RECOMMENDATION_APPROVED: {
        RECOMMENDATION_SCHEDULED, RECOMMENDATION_CANCELLED, RECOMMENDATION_REJECTED, RECOMMENDATION_FAILED,
    },
    RECOMMENDATION_SCHEDULED: {RECOMMENDATION_PUBLISHED, RECOMMENDATION_CANCELLED, RECOMMENDATION_FAILED},
    # ROLLBACK is reachable directly from PUBLISHED too (Phase 5): an admin
    # or the deployment policy engine can roll a change back immediately,
    # without ever entering Phase 6's experiment-measurement phase.
    RECOMMENDATION_PUBLISHED: {
        RECOMMENDATION_MEASURING, RECOMMENDATION_RETAINED, RECOMMENDATION_ROLLBACK, RECOMMENDATION_FAILED,
    },
    RECOMMENDATION_MEASURING: {RECOMMENDATION_RETAINED, RECOMMENDATION_ROLLBACK},
    RECOMMENDATION_ROLLBACK: {RECOMMENDATION_SUPERSEDED, RECOMMENDATION_UNDER_REVIEW},
    RECOMMENDATION_REJECTED: {RECOMMENDATION_UNDER_REVIEW},
    RECOMMENDATION_FAILED: {RECOMMENDATION_UNDER_REVIEW},
    RECOMMENDATION_RETAINED: set(),
    RECOMMENDATION_CANCELLED: set(),
    RECOMMENDATION_SUPERSEDED: set(),
}


class TransitionError(ValueError):
    def __init__(self, current: str, attempted: str) -> None:
        allowed = sorted(TRANSITIONS.get(current, set()))
        super().__init__(
            f"Cannot move a recommendation from '{current}' to '{attempted}'. "
            f"Allowed: {', '.join(allowed) or 'none (terminal state)'}."
        )
        self.current = current
        self.attempted = attempted


def apply_transition(
    session: Session,
    recommendation: OptimisationRecommendation,
    new_status: str,
    *,
    actor: User | None = None,
    note: str | None = None,
    action: str | None = None,
) -> OptimisationRecommendation:
    previous = recommendation.status
    if new_status not in TRANSITIONS.get(previous, set()):
        raise TransitionError(previous, new_status)
    recommendation.status = new_status
    recommendation.status_note = (note or recommendation.status_note or "").strip()[:2000] or None
    recommendation.status_changed_at = utcnow()
    recommendation.status_changed_by_id = actor.id if actor else None
    session.add(
        OptimisationApproval(
            workspace_id=recommendation.workspace_id,
            recommendation_id=recommendation.id,
            actor_user_id=actor.id if actor else None,
            action=action or new_status,
            previous_status=previous,
            new_status=new_status,
            note=note,
        )
    )
    record_audit(
        session,
        workspace_id=recommendation.workspace_id,
        action=f"recommendation.{new_status}",
        actor=actor,
        target_type="optimisation_recommendation",
        target_id=recommendation.id,
        summary=f"{recommendation.reason[:80] if recommendation.reason else 'Recommendation'} -> {new_status}",
        previous_value={"status": previous},
        new_value={"status": new_status, "note": (note or "")[:500]},
    )
    session.flush()
    return recommendation


@dataclass(slots=True)
class GenerationOutcome:
    recommendation: OptimisationRecommendation | None
    created: bool
    candidates_generated: int
    candidates_passed: int
    skipped_strategies: list[str] = field(default_factory=list)
    note: str = ""


@dataclass(slots=True)
class CandidateRanking:
    """The result of ranking one page's already-generated candidates,
    kept as its own small, independently-testable unit specifically so
    the "learning can never rescue a hard-validation failure" guarantee
    can be proven directly, not just inferred from reading the code."""

    passing: list[MetadataCandidate]
    best: MetadataCandidate | None
    by_base_score: MetadataCandidate | None
    adjustments: dict[str, LearningAdjustment]

    @property
    def learning_changed_the_outcome(self) -> bool:
        return bool(self.best and self.by_base_score and self.best.id != self.by_base_score.id)


def rank_candidates_with_learning(session: Session, *, site_id: str, candidates: list[MetadataCandidate]) -> CandidateRanking:
    """Pick the best of ``candidates`` for this page.

    Takes the *full* list, including any that failed hard validation
    (``status == CANDIDATE_REJECTED``), and filters to ``passing`` as its
    very first step — a learned preference, however strong, is computed
    only from ``passing`` and therefore can never bring back a candidate
    that hard validation already rejected. See
    ``test_learning_feedback_loop.py::test_hard_validation_always_wins_over_any_learned_preference``
    for the test that proves this directly rather than by code reading.

    Ranks by quality score first (itself computed purely from business
    relevance/intent/keyword/readability/factual-accuracy/uniqueness/
    display-suitability — learning never touches that computation either).
    A small, bounded, confidence-gated adjustment from this site's own
    experiment history (``experiments.learning.strategy_ranking_adjustment``)
    then breaks ties between closely-scored candidates only; see that
    function's own docs for why it cannot flip a materially
    better-scoring candidate.
    """
    passing = [c for c in candidates if c.status != CANDIDATE_REJECTED]
    if not passing:
        return CandidateRanking(passing=[], best=None, by_base_score=None, adjustments={})

    adjustments = {c.id: strategy_ranking_adjustment(session, site_id=site_id, strategy=c.strategy) for c in passing}
    for candidate in passing:
        adjustment = adjustments[candidate.id]
        candidate.score_components = {
            **candidate.score_components,
            "learning": {
                "strategy": adjustment.strategy, "preference_score": round(adjustment.preference_score, 3),
                "confidence": adjustment.confidence, "sample_size": adjustment.sample_size,
                "adjustment": round(adjustment.adjustment, 2), "applied": adjustment.applied, "reason": adjustment.reason,
            },
        }

    def _effective_score(candidate: MetadataCandidate) -> float:
        return (candidate.score or 0.0) + adjustments[candidate.id].adjustment

    by_base_score = max(passing, key=lambda c: c.score or 0.0)
    ranked = sorted(passing, key=lambda c: -_effective_score(c))
    return CandidateRanking(passing=ranked, best=ranked[0], by_base_score=by_base_score, adjustments=adjustments)


def _verified_offers(profile: BusinessProfile | None) -> list[dict[str, str]]:
    settings = getattr(profile, "scoring_settings", None) or {}
    offers = settings.get("verified_offers") if isinstance(settings, dict) else None
    if not isinstance(offers, list):
        return []
    return [o for o in offers if isinstance(o, dict) and o.get("label") and o.get("price")]


def _other_site_metadata_texts(session: Session, site_id: str, exclude_page_id: str, limit: int = 500) -> list[str]:
    rows = session.execute(
        select(Page.title, Page.meta_description)
        .where(Page.site_id == site_id, Page.id != exclude_page_id, Page.is_active.is_(True))
        .limit(limit)
    ).all()
    return [f"{title or ''} {description or ''}".strip() for title, description in rows if title or description]


def _active_recommendation_for_page(session: Session, page_id: str) -> OptimisationRecommendation | None:
    return session.execute(
        select(OptimisationRecommendation)
        .where(
            OptimisationRecommendation.page_id == page_id,
            OptimisationRecommendation.status.in_(RECOMMENDATION_NON_TERMINAL),
        )
        .order_by(OptimisationRecommendation.created_at.desc())
    ).scalars().first()


def generate_for_page(
    session: Session,
    *,
    page: Page,
    site: Site,
    opportunity: Opportunity | None = None,
    weights: MetadataWeights | None = None,
    generation_job_id: str | None = None,
    force_new: bool = False,
) -> GenerationOutcome:
    """The core primitive: build one page's recommendation end-to-end.

    Idempotent by default: if an active (non-terminal) recommendation already
    exists for this page, it is returned unchanged rather than duplicated —
    pass ``force_new=True`` (after explicitly cancelling/superseding the old
    one) to regenerate.
    """
    existing = _active_recommendation_for_page(session, page.id)
    if existing is not None and not force_new:
        return GenerationOutcome(existing, created=False, candidates_generated=0, candidates_passed=0, note="An active recommendation already exists for this page.")

    weights = weights or MetadataWeights()
    profile_result = build_profile(session, page=page, site=site)
    cluster = None
    if opportunity and opportunity.cluster_id:
        cluster = session.get(QueryCluster, opportunity.cluster_id)
    elif profile_result.clusters:
        cluster = session.get(QueryCluster, profile_result.clusters[0].cluster_id)

    business_profile = session.execute(
        select(BusinessProfile).where(BusinessProfile.site_id == site.id)
    ).scalar_one_or_none()

    rec = OptimisationRecommendation(
        workspace_id=site.workspace_id,
        site_id=site.id,
        page_id=page.id,
        opportunity_id=opportunity.id if opportunity else None,
        cluster_id=cluster.id if cluster else None,
        existing_title=page.title,
        existing_description=page.meta_description,
        business_relevance=profile_result.business_relevance,
        recommended_duration_days=28,
        rule_version=weights.version,
        generation_job_id=generation_job_id,
        status=RECOMMENDATION_DETECTED,
    )
    session.add(rec)
    session.flush()
    session.add(
        OptimisationApproval(
            workspace_id=site.workspace_id, recommendation_id=rec.id, action="detected",
            previous_status="", new_status=RECOMMENDATION_DETECTED,
            note=(
                f"Detected from accepted opportunity {opportunity.id}." if opportunity
                else "Detected directly from a technical/page-level trigger (no linked opportunity)."
            ),
        )
    )

    reason_parts = []
    if opportunity:
        reason_parts.append(opportunity.explanation)
        rec.expected_opportunity = {
            "type": opportunity.type,
            "score": opportunity.score,
            "incremental_clicks_estimate": opportunity.incremental_clicks_estimate,
            "baseline_ctr": opportunity.baseline_ctr,
            "ctr": opportunity.ctr,
            "impressions": opportunity.impressions,
        }
        rec.supporting_data = {
            "window_start": opportunity.window_start.isoformat() if opportunity.window_start else None,
            "window_end": opportunity.window_end.isoformat() if opportunity.window_end else None,
            "cluster_label": cluster.label if cluster else opportunity.cluster_label,
        }
    else:
        reason_parts.append("Page-level technical trigger (e.g. missing or duplicate metadata).")
        rec.supporting_data = {"page_category": profile_result.page_category}

    ctx = GenerationContext(
        page_url=page.url,
        page_title=page.title,
        page_h1=page.h1,
        page_category=profile_result.page_category,
        business_name=profile_result.facts.business_name,
        facts=profile_result.facts,
        cluster_label=cluster.label if cluster else (profile_result.clusters[0].label if profile_result.clusters else None),
        cluster_head_terms=list(cluster.head_terms) if cluster else [],
        matched_location=match_served_location(page.url, page.title, page.h1, profile_result.facts),
        matched_service=match_served_service(page.url, page.title, page.h1, profile_result.facts),
        primary_intent=profile_result.primary_intent,
        primary_intent_confidence=profile_result.primary_intent_confidence,
        ctr_gap_signal=bool(opportunity and opportunity.type == TYPE_LOW_CTR),
        verified_offers=_verified_offers(business_profile),
    )
    drafts, skipped = generate_candidates(ctx)
    apply_transition(session, rec, RECOMMENDATION_CANDIDATE_GENERATED, note=f"{len(drafts)} draft(s) generated.")

    if not drafts:
        apply_transition(
            session, rec, RECOMMENDATION_FAILED,
            note="No candidate could be generated: insufficient verified evidence for every strategy.",
        )
        return GenerationOutcome(rec, created=True, candidates_generated=0, candidates_passed=0, skipped_strategies=skipped)

    cluster_tokens = tuple(
        t for term in ctx.cluster_head_terms for t in tokenise(normalise_query(term))
    )
    other_site_texts = _other_site_metadata_texts(session, site.id, page.id)
    sibling_texts: list[str] = []
    candidate_rows: list[MetadataCandidate] = []

    for draft in drafts:
        outcome = validate_candidate(
            title=draft.title, description=draft.description, facts=profile_result.facts,
            verified_offers=ctx.verified_offers, existing_title=page.title, existing_description=page.meta_description,
            brand_constraints=profile_result.brand_constraints,
        )
        components = score_candidate(
            title=draft.title, description=draft.description, facts=profile_result.facts,
            business_relevance=profile_result.business_relevance, primary_intent=profile_result.primary_intent,
            primary_intent_confidence=profile_result.primary_intent_confidence, cluster_tokens=cluster_tokens,
            sibling_texts=sibling_texts, other_site_texts=other_site_texts, weights=weights,
        )
        score_result = compute_metadata_score(components, weights=weights)
        status = CANDIDATE_REJECTED if not outcome.passed else CANDIDATE_GENERATED
        candidate = MetadataCandidate(
            workspace_id=site.workspace_id, site_id=site.id, page_id=page.id,
            opportunity_id=opportunity.id if opportunity else None, cluster_id=cluster.id if cluster else None,
            generation_job_id=generation_job_id, strategy=draft.strategy, title=draft.title,
            description=draft.description, rationale=draft.rationale, score=score_result.score,
            score_display=score_result.display, score_components=score_result.as_dict(),
            confidence=score_result.confidence, hard_failures=outcome.hard_failures, warnings=outcome.warnings,
            status=status, rule_version=weights.version,
            content_fingerprint=content_fingerprint(draft.title, draft.description),
            title_pixel_width_estimate=estimate_pixel_width(draft.title),
            description_pixel_width_estimate=estimate_pixel_width(draft.description),
        )
        session.add(candidate)
        session.flush()
        for finding in outcome.findings:
            session.add(
                MetadataCandidateValidation(
                    workspace_id=site.workspace_id, candidate_id=candidate.id, rule_code=finding.rule_code,
                    severity=finding.severity, passed=finding.passed, message=finding.message,
                )
            )
        candidate_rows.append(candidate)
        if status != CANDIDATE_REJECTED:
            sibling_texts.append(f"{draft.title} {draft.description}")
    session.flush()

    ranking = rank_candidates_with_learning(session, site_id=site.id, candidates=candidate_rows)
    passing = ranking.passing
    if not passing:
        apply_transition(session, rec, RECOMMENDATION_VALIDATED, note=f"{len(candidate_rows)} candidate(s) generated; all failed hard validation.")
        apply_transition(session, rec, RECOMMENDATION_FAILED, note="Every generated candidate failed hard validation; see each candidate's validation detail.")
        rec.alternative_candidate_ids = [c.id for c in candidate_rows]
        session.flush()
        return GenerationOutcome(rec, created=True, candidates_generated=len(candidate_rows), candidates_passed=0, skipped_strategies=skipped)

    best = ranking.best
    best.status = CANDIDATE_SELECTED
    rec.selected_candidate_id = best.id
    rec.alternative_candidate_ids = [c.id for c in passing if c.id != best.id]
    rec.quality_score = best.score
    rec.reason = " ".join(p for p in reason_parts if p) + f" Selected strategy: {best.strategy} ({best.rationale})"
    if ranking.learning_changed_the_outcome:
        rec.reason += (
            f" This site's own experiment history nudged the selection away from the highest raw-scoring candidate "
            f"({ranking.by_base_score.strategy}, score {ranking.by_base_score.score}) toward {best.strategy}: "
            f"{ranking.adjustments[best.id].reason}"
        )

    risk_factors: list[str] = []
    if best.confidence == "low":
        risk_factors.append("low scoring confidence (limited evidence coverage)")
    if (profile_result.business_relevance or 0) < 0.5:
        risk_factors.append("business relevance below 0.5")
    if best.warnings:
        risk_factors.append(f"{len(best.warnings)} validation warning(s)")
    rec.risk_assessment = {
        "level": "high" if len(risk_factors) >= 2 else "medium" if risk_factors else "low",
        "factors": risk_factors,
    }

    session.flush()
    apply_transition(session, rec, RECOMMENDATION_VALIDATED, note=f"{len(passing)} of {len(candidate_rows)} candidate(s) passed validation.")
    apply_transition(session, rec, RECOMMENDATION_UNDER_REVIEW, note="Awaiting human review.")
    return GenerationOutcome(rec, created=True, candidates_generated=len(candidate_rows), candidates_passed=len(passing), skipped_strategies=skipped)


def generate_for_opportunity(
    session: Session, *, opportunity: Opportunity, site: Site, weights: MetadataWeights | None = None,
    generation_job_id: str | None = None,
) -> GenerationOutcome:
    page = session.get(Page, opportunity.page_id)
    if page is None:
        return GenerationOutcome(None, created=False, candidates_generated=0, candidates_passed=0, note="Target page no longer exists.")
    return generate_for_page(session, page=page, site=site, opportunity=opportunity, weights=weights, generation_job_id=generation_job_id)


def revalidate_before_publish(session: Session, recommendation: OptimisationRecommendation) -> bool:
    """Re-run hard validation against *current* page/business data.

    Required by the build contract: "If page content or business facts
    change after approval, revalidate the candidate before publication."
    Called by Phase 5's deployment job immediately before the
    scheduled -> published transition. Returns False (and moves the
    recommendation to 'failed') when the previously-approved candidate would
    no longer pass.
    """
    if recommendation.selected_candidate_id is None:
        return False
    candidate = session.get(MetadataCandidate, recommendation.selected_candidate_id)
    page = session.get(Page, recommendation.page_id)
    if candidate is None or page is None:
        return False
    profile = session.execute(
        select(BusinessProfile).where(BusinessProfile.site_id == recommendation.site_id)
    ).scalar_one_or_none()
    from ..intelligence.relevance import BusinessFacts

    facts = BusinessFacts.from_profile(profile)
    outcome = validate_candidate(
        title=candidate.title, description=candidate.description, facts=facts,
        verified_offers=_verified_offers(profile), existing_title=page.title, existing_description=page.meta_description,
        brand_constraints=getattr(profile, "brand_constraints", None),
    )
    recommendation.revalidated_at = utcnow()
    recommendation.revalidation_passed = outcome.passed
    if not outcome.passed:
        apply_transition(
            session, recommendation, RECOMMENDATION_FAILED,
            note=f"Revalidation before publishing failed: {'; '.join(outcome.hard_failures)}",
            action="revalidation_failed",
        )
    session.flush()
    return outcome.passed


# ------------------------------------------------------------- bulk targeting
@dataclass(slots=True)
class BulkFilter:
    page_ids: list[str] | None = None
    page_category: str | None = None
    geo: str | None = None
    cluster_id: str | None = None
    missing_metadata: bool = False
    duplicate_metadata: bool = False
    high_priority: bool = False
    min_score: float | None = None
    declining_performance: bool = False
    limit: int = 200


def resolve_bulk_targets(session: Session, *, site: Site, bulk_filter: BulkFilter) -> list[tuple[Page, Opportunity | None]]:
    """Resolve every supported bulk-selection mode down to ``(page, opportunity | None)``
    pairs, per the build contract's list: individual/selected pages, a page
    type, a geographic location, a specific cluster, missing/duplicate
    metadata, high-priority opportunities, declining performance."""
    targets: dict[str, tuple[Page, Opportunity | None]] = {}

    def add(page: Page, opportunity: Opportunity | None) -> None:
        if page.id not in targets or (opportunity and not targets[page.id][1]):
            targets[page.id] = (page, opportunity)

    if bulk_filter.page_ids:
        pages = session.execute(
            select(Page).where(Page.site_id == site.id, Page.id.in_(bulk_filter.page_ids))
        ).scalars()
        for page in pages:
            add(page, None)

    opportunity_filters = [Opportunity.site_id == site.id, Opportunity.workspace_id == site.workspace_id]
    want_opportunities = (
        bulk_filter.cluster_id or bulk_filter.missing_metadata or bulk_filter.duplicate_metadata
        or bulk_filter.high_priority or bulk_filter.min_score is not None or bulk_filter.declining_performance
    )
    if want_opportunities:
        if bulk_filter.cluster_id:
            opportunity_filters.append(Opportunity.cluster_id == bulk_filter.cluster_id)
            opportunity_filters.append(Opportunity.status == OPP_ACCEPTED)
        elif bulk_filter.missing_metadata:
            opportunity_filters.append(Opportunity.type == TYPE_MISSING_METADATA)
        elif bulk_filter.duplicate_metadata:
            opportunity_filters.append(Opportunity.type == TYPE_DUPLICATE_METADATA)
        elif bulk_filter.declining_performance:
            opportunity_filters.append(Opportunity.type == "declining_performance")
            opportunity_filters.append(Opportunity.status == OPP_ACCEPTED)
        else:
            opportunity_filters.append(Opportunity.status == OPP_ACCEPTED)
            opportunity_filters.append(Opportunity.kind == "opportunity")
            if bulk_filter.high_priority:
                opportunity_filters.append(Opportunity.score >= 70)
            if bulk_filter.min_score is not None:
                opportunity_filters.append(Opportunity.score >= bulk_filter.min_score)

        matched_opportunities = list(
            session.execute(
                select(Opportunity)
                .where(*opportunity_filters)
                .order_by(Opportunity.score.desc().nullslast())
                .limit(bulk_filter.limit)
            ).scalars()
        )
        page_ids_needed = {o.page_id for o in matched_opportunities if o.page_id}
        pages_by_id = (
            {p.id: p for p in session.execute(select(Page).where(Page.id.in_(page_ids_needed))).scalars()}
            if page_ids_needed
            else {}
        )
        for opportunity in matched_opportunities:
            if opportunity.page_id and opportunity.page_id in pages_by_id:
                add(pages_by_id[opportunity.page_id], opportunity)

    if bulk_filter.page_category or bulk_filter.geo:
        from ..intelligence.relevance import BusinessFacts
        from .profile import classify_page_category

        profile = session.execute(select(BusinessProfile).where(BusinessProfile.site_id == site.id)).scalar_one_or_none()
        facts = BusinessFacts.from_profile(profile)
        candidate_pages = session.execute(
            select(Page).where(Page.site_id == site.id, Page.is_active.is_(True)).limit(2000)
        ).scalars()
        for page in candidate_pages:
            if bulk_filter.page_category and classify_page_category(page, facts) != bulk_filter.page_category:
                continue
            if bulk_filter.geo:
                matched = match_served_location(page.url, page.title, page.h1, facts)
                if not matched or bulk_filter.geo.strip().lower() not in matched.lower():
                    continue
            add(page, None)

    ordered = list(targets.values())[: bulk_filter.limit]
    return ordered
