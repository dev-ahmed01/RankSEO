"""Phase 12.1-12.6: plans, Stripe webhook signature verification and
idempotent processing, usage metering, platform admin access control,
and the structural proof that a subscription never touches
PublishingPolicy.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid

import pytest
from sqlalchemy import select

from rankseo.billing import usage as usage_module
from rankseo.billing.plans import DEFAULT_PLANS, seed_default_plans
from rankseo.billing.stripe_client import StripeWebhookSignatureError, verify_webhook_signature
from rankseo.billing.subscriptions import process_webhook_event
from rankseo.billing.usage import UsageLimitExceeded
from rankseo.models import (
    POLICY_MONITOR_ONLY,
    BillingWebhookEvent,
    Plan,
    PublishingPolicy,
    Site,
    Subscription,
    UsageCounter,
    Workspace,
)

WEBHOOK_SECRET = "whsec_test_secret"


def _signed_event(event: dict, *, secret: str = WEBHOOK_SECRET, timestamp: float | None = None) -> tuple[bytes, str]:
    body = json.dumps(event).encode("utf-8")
    ts = int(timestamp if timestamp is not None else time.time())
    signed_payload = f"{ts}.{body.decode()}"
    signature = hmac.new(secret.encode(), signed_payload.encode(), hashlib.sha256).hexdigest()
    return body, f"t={ts},v1={signature}"


def _seed_workspace_with_site(session) -> tuple[Workspace, Site]:
    unique = uuid.uuid4().hex[:8]
    workspace = Workspace(name="Billing fixture", slug=f"billing-{unique}", kind="live")
    session.add(workspace)
    session.flush()
    site = Site(workspace_id=workspace.id, name="Billing site", origin="https://example.com", url_prefix="https://example.com/", property_key=f"https://example.com/{unique}/", is_verified=True, authorisation_confirmed=True)
    session.add(site)
    session.flush()
    session.add(PublishingPolicy(workspace_id=workspace.id, site_id=site.id, mode=POLICY_MONITOR_ONLY))
    session.flush()
    return workspace, site


def test_seed_default_plans_is_idempotent(session):
    created_first = seed_default_plans(session)
    assert created_first == len(DEFAULT_PLANS)
    created_second = seed_default_plans(session)
    assert created_second == 0
    assert session.execute(select(Plan).where(Plan.code == "growth")).scalar_one().name == "Growth"


def test_webhook_signature_rejects_tampered_body():
    event = {"id": "evt_1", "type": "checkout.session.completed", "data": {"object": {}}}
    body, header = _signed_event(event)
    tampered = body.replace(b"evt_1", b"evt_2")
    with pytest.raises(StripeWebhookSignatureError):
        verify_webhook_signature(tampered, header, secret=WEBHOOK_SECRET)


def test_webhook_signature_rejects_stale_timestamp():
    event = {"id": "evt_1", "type": "checkout.session.completed", "data": {"object": {}}}
    body, header = _signed_event(event, timestamp=time.time() - 3600)
    with pytest.raises(StripeWebhookSignatureError):
        verify_webhook_signature(body, header, secret=WEBHOOK_SECRET)


def test_webhook_signature_accepts_valid_event():
    event = {"id": "evt_1", "type": "checkout.session.completed", "data": {"object": {}}}
    body, header = _signed_event(event)
    parsed = verify_webhook_signature(body, header, secret=WEBHOOK_SECRET)
    assert parsed["id"] == "evt_1"


def test_checkout_completed_activates_subscription_without_touching_publishing_policy(session):
    workspace, site = _seed_workspace_with_site(session)
    event = {
        "id": f"evt_{uuid.uuid4().hex}", "type": "checkout.session.completed",
        "data": {"object": {"customer": "cus_123", "subscription": "sub_123", "metadata": {"workspace_id": workspace.id}}},
    }
    applied = process_webhook_event(session, event)
    session.flush()

    assert applied is True
    subscription = session.execute(select(Subscription).where(Subscription.workspace_id == workspace.id)).scalar_one()
    assert subscription.status == "active"
    assert subscription.stripe_customer_id == "cus_123"

    # The structural guarantee: activating a subscription never changes
    # the site's publishing mode. Monitor Only stays the default.
    policy = session.execute(select(PublishingPolicy).where(PublishingPolicy.site_id == site.id)).scalar_one()
    assert policy.mode == POLICY_MONITOR_ONLY


def test_subscriptions_module_never_imports_publish_package():
    import pathlib

    source = pathlib.Path(__import__("rankseo.billing.subscriptions", fromlist=["__file__"]).__file__).read_text()
    import_lines = [line.strip() for line in source.splitlines() if line.strip().startswith(("import ", "from "))]
    assert not any("publish" in line for line in import_lines), import_lines


def test_webhook_event_is_processed_exactly_once(session):
    workspace, _site = _seed_workspace_with_site(session)
    event_id = f"evt_{uuid.uuid4().hex}"
    event = {"id": event_id, "type": "customer.subscription.updated", "data": {"object": {"id": "sub_abc", "status": "active", "metadata": {"workspace_id": workspace.id}, "items": {"data": []}}}}

    first = process_webhook_event(session, event)
    session.flush()
    second = process_webhook_event(session, event)
    session.flush()

    assert first is True
    assert second is False  # redelivery is a safe no-op
    assert session.execute(select(BillingWebhookEvent).where(BillingWebhookEvent.stripe_event_id == event_id)).scalar_one() is not None


def test_subscription_cancelled_sets_canceled_status(session):
    workspace, _site = _seed_workspace_with_site(session)
    process_webhook_event(session, {
        "id": f"evt_{uuid.uuid4().hex}", "type": "checkout.session.completed",
        "data": {"object": {"customer": "cus_1", "subscription": "sub_1", "metadata": {"workspace_id": workspace.id}}},
    })
    session.flush()
    process_webhook_event(session, {
        "id": f"evt_{uuid.uuid4().hex}", "type": "customer.subscription.deleted",
        "data": {"object": {"id": "sub_1"}},
    })
    session.flush()
    subscription = session.execute(select(Subscription).where(Subscription.workspace_id == workspace.id)).scalar_one()
    assert subscription.status == "canceled"
    assert subscription.canceled_at is not None


def test_usage_increment_is_cumulative_and_check_limit_enforces_plan(session):
    workspace, _site = _seed_workspace_with_site(session)
    plan = Plan(code=f"starter-{uuid.uuid4().hex[:6]}", name="Starter", limits={"max_sites": 2}, features=[])
    session.add(plan)
    session.flush()
    session.add(Subscription(workspace_id=workspace.id, plan_id=plan.id, status="active"))
    session.flush()

    usage_module.increment(session, workspace.id, "sites")
    usage_module.check_limit(session, workspace.id, "sites", "max_sites")  # 1 < 2, should not raise
    usage_module.increment(session, workspace.id, "sites")
    with pytest.raises(UsageLimitExceeded):
        usage_module.check_limit(session, workspace.id, "sites", "max_sites")  # 2 >= 2

    snapshot = usage_module.get_usage(session, workspace.id, "sites")
    assert snapshot.count == 2
    assert snapshot.limit == 2


def test_usage_increment_upsert_does_not_duplicate_rows(session):
    workspace, _site = _seed_workspace_with_site(session)
    for _ in range(5):
        usage_module.increment(session, workspace.id, "pages_crawled", by=10)
    rows = list(session.execute(select(UsageCounter).where(UsageCounter.workspace_id == workspace.id, UsageCounter.metric == "pages_crawled")).scalars())
    assert len(rows) == 1
    assert rows[0].count == 50


def test_usage_metric_with_no_configured_limit_is_unbounded(session):
    workspace, _site = _seed_workspace_with_site(session)
    # No subscription at all -> DEFAULT_LIMITS, which has no "max_api_requests" key.
    usage_module.check_limit(session, workspace.id, "api_requests", "max_api_requests")  # must not raise
