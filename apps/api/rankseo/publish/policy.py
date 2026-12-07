"""The deployment policy engine.

Three modes, exactly as specified:

- **monitor_only** (the default for every new site): publishing is refused
  unconditionally, however a recommendation reached 'scheduled' status. A
  human can still review and approve candidates in Phase 4's workflow —
  that is independent of this gate — but the actual deploy step always
  fails closed in this mode.
- **approval_required**: publishing is allowed once a human has moved the
  recommendation through the normal approve -> schedule transitions (the
  state machine itself prevents reaching 'scheduled' any other way), subject
  to every other configured guard below.
- **policy_based_automation**: additionally allows the *system* to
  auto-approve and auto-schedule a recommendation with no human click, but
  **only** when the site owner has separately, explicitly enabled
  ``ConnectorInstallation.publishing_enabled`` (a second, independent
  opt-in — automation is never on by a policy-mode change alone) and every
  check below passes.

``evaluate_policy`` is the single function both paths call, so "what is
allowed to publish" can never drift between the manual and automated routes.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import (
    POLICY_AUTOMATED,
    POLICY_MONITOR_ONLY,
    ConnectorInstallation,
    MetadataCandidate,
    MetadataVersion,
    OptimisationRecommendation,
    Page,
    PublishingPolicy,
)

_CONFIDENCE_RANK = {"low": 1, "medium": 2, "high": 3, "insufficient_evidence": 0}


@dataclass(slots=True)
class PolicyDecision:
    allowed: bool
    reasons: list[str] = field(default_factory=list)

    def deny(self, reason: str) -> None:
        self.allowed = False
        self.reasons.append(reason)


def _path_matches_any(path: str, patterns: list[str]) -> str | None:
    for pattern in patterns:
        if fnmatch.fnmatch(path, pattern):
            return pattern
    return None


def evaluate_policy(
    session: Session,
    *,
    policy: PublishingPolicy,
    installation: ConnectorInstallation,
    recommendation: OptimisationRecommendation,
    candidate: MetadataCandidate,
    page: Page,
) -> PolicyDecision:
    decision = PolicyDecision(allowed=True)

    if policy.emergency_freeze or installation.emergency_freeze:
        decision.deny("Emergency publishing freeze is enabled for this site.")
        return decision  # nothing else matters once frozen

    if policy.mode == POLICY_MONITOR_ONLY:
        decision.deny("This site is in Monitor Only mode: publishing is disabled by policy.")
        return decision

    path = urlsplit(page.url).path or "/"
    protected = _path_matches_any(path, list(policy.protected_path_patterns))
    if protected:
        decision.deny(f"'{path}' matches the protected-page pattern '{protected}' and is never published to by default.")

    excluded = _path_matches_any(path, list(policy.excluded_url_patterns))
    if excluded:
        decision.deny(f"'{path}' matches an excluded URL pattern ('{excluded}').")

    if policy.approved_url_patterns and not _path_matches_any(path, list(policy.approved_url_patterns)):
        decision.deny(f"'{path}' does not match any approved URL pattern.")

    if candidate.hard_failures:
        decision.deny("The selected candidate has unresolved hard validation failures.")

    if candidate.score is None:
        decision.deny("The selected candidate has no quality score (insufficient evidence).")
    elif candidate.score < policy.min_quality_score:
        decision.deny(f"Quality score {candidate.score:.0f} is below the configured minimum {policy.min_quality_score:.0f}.")

    required_confidence = _CONFIDENCE_RANK.get(policy.min_evidence_confidence, 2)
    actual_confidence = _CONFIDENCE_RANK.get(candidate.confidence, 0)
    if actual_confidence < required_confidence:
        decision.deny(
            f"Evidence confidence '{candidate.confidence}' is below the configured minimum "
            f"'{policy.min_evidence_confidence}'."
        )

    if policy.mode == POLICY_AUTOMATED and policy.experiment_eligible_only and not recommendation.experiment_id:
        decision.deny("Policy-based automation requires an eligible experiment to be linked first.")

    # Rate limits: a maximum number of changes in a rolling period, and a
    # minimum interval since the *same page* last changed.
    period_start = utcnow() - timedelta(days=policy.period_days)
    changes_in_period = session.execute(
        select(MetadataVersion).where(
            MetadataVersion.site_id == recommendation.site_id, MetadataVersion.deployed_at >= period_start,
            MetadataVersion.deployed_at.isnot(None),
        )
    ).scalars().all()
    if len(changes_in_period) >= policy.max_changes_per_period:
        decision.deny(
            f"{len(changes_in_period)} change(s) already deployed in the last {policy.period_days} days, "
            f"at the configured maximum of {policy.max_changes_per_period}."
        )

    last_change_for_page = session.execute(
        select(MetadataVersion)
        .where(MetadataVersion.page_id == page.id, MetadataVersion.deployed_at.isnot(None))
        .order_by(MetadataVersion.deployed_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if last_change_for_page and last_change_for_page.deployed_at:
        days_since = (utcnow() - last_change_for_page.deployed_at).days
        if days_since < policy.min_interval_days_between_changes:
            decision.deny(
                f"Only {days_since} day(s) since this page's last change; the configured minimum "
                f"interval is {policy.min_interval_days_between_changes} days."
            )

    return decision


def default_policy_for(site_id: str, workspace_id: str) -> PublishingPolicy:
    """A fresh policy row with every documented default, used when a site has
    none yet — monitor-only, so nothing publishes until explicitly changed."""
    return PublishingPolicy(workspace_id=workspace_id, site_id=site_id)
