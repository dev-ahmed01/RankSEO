"""Phase 7 technical audit engine: runs every registered rule over a
site's current page inventory, and reconciles the results into
``TechnicalIssue`` rows with a real lifecycle — new issues are created,
issues no longer detected are auto-resolved, and issues that come back
after being resolved/dismissed are reopened (never silently re-created
as a fresh row, so history survives).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import (
    JOB_SUCCEEDED,
    TECH_ISSUE_DETECTED,
    TECH_ISSUE_FAILED_REMEDIATION,
    TECH_ISSUE_OPEN_STATES,
    TECH_ISSUE_RESOLVED,
    Page,
    PageLink,
    Site,
    TechnicalAuditRun,
    TechnicalIssue,
)
from .rules import RULE_VERSION, RuleFinding, all_rules, build_context
from .scoring import record_snapshot

log = logging.getLogger(__name__)

# States from which a reappearing issue must be reopened rather than left
# as-is, because the viewer previously considered it settled.
_SETTLED_STATES = (TECH_ISSUE_RESOLVED,)


@dataclass(slots=True)
class AuditOutcome:
    run: TechnicalAuditRun
    issues_new: int
    issues_reopened: int
    issues_auto_resolved: int
    issues_detected: int


def _dedupe_key(rule_id: str, suffix: str) -> str:
    return f"{rule_id}:{suffix}"[:300]


def run_technical_audit(
    session: Session,
    *,
    site: Site,
    trigger: str = "manual",
    job_run_id: str | None = None,
    progress: Callable[[float, str], None] | None = None,
) -> AuditOutcome:
    run = TechnicalAuditRun(
        workspace_id=site.workspace_id,
        site_id=site.id,
        job_run_id=job_run_id,
        trigger=trigger,
        rule_version=RULE_VERSION,
    )
    session.add(run)
    session.flush()

    pages = list(
        session.execute(
            select(Page).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.is_active.is_(True))
        ).scalars()
    )
    links = list(
        session.execute(select(PageLink).where(PageLink.site_id == site.id, PageLink.workspace_id == site.workspace_id))
        .scalars()
    )
    ctx = build_context(site.id, pages, links)

    findings_by_key: dict[str, RuleFinding] = {}
    rules = all_rules()
    for index, (rule_id, func) in enumerate(sorted(rules.items())):
        try:
            for finding in func(ctx):
                key = _dedupe_key(finding.rule_id, finding.dedupe_suffix)
                findings_by_key[key] = finding
        except Exception:  # noqa: BLE001 - one bad rule must not abort the audit
            log.exception("technical rule %s failed on site %s", rule_id, site.id)
        if progress:
            progress((index + 1) / max(len(rules), 1), f"Evaluated rule {rule_id}")

    existing = {
        issue.dedupe_key: issue
        for issue in session.execute(
            select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.workspace_id == site.workspace_id)
        ).scalars()
    }

    now = utcnow()
    new_count = reopened_count = 0
    seen_keys: set[str] = set()
    for key, finding in findings_by_key.items():
        seen_keys.add(key)
        issue = existing.get(key)
        if issue is None:
            issue = TechnicalIssue(
                workspace_id=site.workspace_id,
                site_id=site.id,
                dedupe_key=key,
                rule_id=finding.rule_id,
                rule_version=RULE_VERSION,
                category=finding.category,
                severity=finding.severity,
                confidence=finding.confidence,
                title=finding.title,
                page_id=finding.page_id,
                page_url=finding.page_url,
                affected_page_ids=finding.affected_page_ids,
                affected_page_count=len(finding.affected_page_ids) or 1,
                evidence=finding.evidence,
                remediation=finding.remediation,
                automation_eligible=finding.automation_eligible,
                requires_verification=finding.requires_verification,
                status=TECH_ISSUE_DETECTED,
                first_detected_at=now,
                last_detected_at=now,
                last_audit_run_id=run.id,
            )
            session.add(issue)
            new_count += 1
        else:
            was_settled = issue.status in _SETTLED_STATES
            issue.rule_version = RULE_VERSION
            issue.severity = finding.severity
            issue.confidence = finding.confidence
            issue.title = finding.title
            issue.affected_page_ids = finding.affected_page_ids
            issue.affected_page_count = len(finding.affected_page_ids) or 1
            issue.evidence = finding.evidence
            issue.remediation = finding.remediation
            issue.automation_eligible = finding.automation_eligible
            issue.last_detected_at = now
            issue.last_audit_run_id = run.id
            if was_settled:
                issue.status = TECH_ISSUE_DETECTED
                issue.reopen_count += 1
                issue.resolved_at = None
                reopened_count += 1

    auto_resolved = 0
    for key, issue in existing.items():
        if key in seen_keys:
            continue
        if issue.status in TECH_ISSUE_OPEN_STATES and issue.status != TECH_ISSUE_FAILED_REMEDIATION:
            issue.status = TECH_ISSUE_RESOLVED
            issue.resolved_at = now
            issue.status_note = (issue.status_note or "") + " Auto-resolved: no longer detected in latest audit."
            auto_resolved += 1

    run.status = JOB_SUCCEEDED
    run.pages_evaluated = len(pages)
    run.issues_detected = len(findings_by_key)
    run.issues_new = new_count
    run.issues_reopened = reopened_count
    run.issues_auto_resolved = auto_resolved
    run.coverage = {
        "pages_total": len(pages),
        "pages_with_status": sum(1 for p in pages if p.status_code is not None),
    }
    run.finished_at = utcnow()
    session.flush()
    record_snapshot(session, site_id=site.id, workspace_id=site.workspace_id, audit_run_id=run.id)

    return AuditOutcome(
        run=run,
        issues_new=new_count,
        issues_reopened=reopened_count,
        issues_auto_resolved=auto_resolved,
        issues_detected=len(findings_by_key),
    )
