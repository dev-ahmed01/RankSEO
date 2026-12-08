"""Phase 12.2/12.4: subscription lifecycle from Stripe webhook events.

Deliberately imports nothing from rankseo.publish - a workspace's
PublishingPolicy.mode is never touched here, in either direction. This
is the structural half of CLAUDE.md's "Publishing must never be
enabled merely because a user purchases a subscription": the absence
of that import is the actual guarantee, not a comment promising
discipline elsewhere. See docs/BILLING.md.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import BillingWebhookEvent, Plan, Subscription


def _utc(value: int | None) -> datetime | None:
    return datetime.fromtimestamp(value, tz=timezone.utc) if value else None


def process_webhook_event(session: Session, event: dict) -> bool:
    """Returns False (no-op) for an already-processed event id -
    idempotent redelivery handling, since Stripe retries any webhook
    that doesn't return 2xx and may also redeliver duplicates."""
    event_id = event.get("id")
    if not event_id:
        raise ValueError("Stripe event missing 'id'")

    existing = session.execute(select(BillingWebhookEvent).where(BillingWebhookEvent.stripe_event_id == event_id)).scalar_one_or_none()
    if existing is not None:
        return False

    event_type = event.get("type", "")
    data_object = (event.get("data") or {}).get("object") or {}
    workspace_id = (data_object.get("metadata") or {}).get("workspace_id")

    if event_type == "checkout.session.completed":
        _handle_checkout_completed(session, data_object)
    elif event_type in ("customer.subscription.updated", "customer.subscription.created"):
        _handle_subscription_updated(session, data_object)
    elif event_type == "customer.subscription.deleted":
        _handle_subscription_deleted(session, data_object)
    elif event_type == "invoice.payment_failed":
        _handle_payment_failed(session, data_object)
    # Unrecognised event types are recorded (for audit/replay) but
    # otherwise ignored - not every Stripe event type is actionable here.

    session.add(BillingWebhookEvent(stripe_event_id=event_id, event_type=event_type, workspace_id=workspace_id, payload=event))
    session.flush()
    return True


def _get_or_create(session: Session, workspace_id: str) -> Subscription:
    subscription = session.execute(select(Subscription).where(Subscription.workspace_id == workspace_id)).scalar_one_or_none()
    if subscription is None:
        subscription = Subscription(workspace_id=workspace_id, plan_id="", status="incomplete")
        session.add(subscription)
        session.flush()
    return subscription


def _handle_checkout_completed(session: Session, data_object: dict) -> None:
    workspace_id = (data_object.get("metadata") or {}).get("workspace_id")
    if not workspace_id:
        return
    subscription = _get_or_create(session, workspace_id)
    subscription.stripe_customer_id = data_object.get("customer")
    subscription.stripe_subscription_id = data_object.get("subscription")
    subscription.status = "active"


def _handle_subscription_updated(session: Session, data_object: dict) -> None:
    workspace_id = (data_object.get("metadata") or {}).get("workspace_id")
    stripe_subscription_id = data_object.get("id")
    subscription = None
    if workspace_id:
        subscription = _get_or_create(session, workspace_id)
    elif stripe_subscription_id:
        subscription = session.execute(select(Subscription).where(Subscription.stripe_subscription_id == stripe_subscription_id)).scalar_one_or_none()
    if subscription is None:
        return

    subscription.stripe_subscription_id = stripe_subscription_id
    subscription.status = data_object.get("status", subscription.status)
    subscription.current_period_start = _utc(data_object.get("current_period_start"))
    subscription.current_period_end = _utc(data_object.get("current_period_end"))
    subscription.cancel_at_period_end = bool(data_object.get("cancel_at_period_end", False))

    price_id = ((data_object.get("items") or {}).get("data") or [{}])[0].get("price", {}).get("id")
    if price_id:
        plan = session.execute(select(Plan).where(Plan.stripe_price_id == price_id)).scalar_one_or_none()
        if plan is not None:
            subscription.plan_id = plan.id


def _handle_subscription_deleted(session: Session, data_object: dict) -> None:
    stripe_subscription_id = data_object.get("id")
    subscription = session.execute(select(Subscription).where(Subscription.stripe_subscription_id == stripe_subscription_id)).scalar_one_or_none()
    if subscription is None:
        return
    subscription.status = "canceled"
    subscription.canceled_at = datetime.now(timezone.utc)


def _handle_payment_failed(session: Session, data_object: dict) -> None:
    stripe_customer_id = data_object.get("customer")
    subscription = session.execute(select(Subscription).where(Subscription.stripe_customer_id == stripe_customer_id)).scalar_one_or_none()
    if subscription is None:
        return
    subscription.status = "past_due"
