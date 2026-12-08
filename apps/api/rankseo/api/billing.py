"""Phase 12.2/12.3: billing, subscriptions, usage.

No live Stripe keys exist in this environment - checkout-session
creation calls the real Stripe API shape (contract-tested against a
mocked transport) and will raise a clear error if stripe_secret_key is
unconfigured, never a fabricated success.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from sqlalchemy import select

from ..audit import record_audit
from ..billing import usage as usage_module
from ..billing.plans import seed_default_plans
from ..billing.stripe_client import StripeClient, StripeError, StripeWebhookSignatureError, verify_webhook_signature
from ..billing.subscriptions import process_webhook_event
from ..config import get_settings
from ..deps import SessionDep, WorkspaceOwnerDep, api_error
from ..models import USAGE_METRICS, Plan, Subscription
from ..schemas import CheckoutSessionOut, PlanOut, SubscriptionOut, UsageMetricOut

router = APIRouter(tags=["billing"])


@router.get("/billing/plans", response_model=list[PlanOut])
def list_plans(db: SessionDep) -> list[PlanOut]:
    seed_default_plans(db)
    db.commit()
    plans = list(db.execute(select(Plan).where(Plan.is_active.is_(True)).order_by(Plan.monthly_price_cents.asc())).scalars())
    return [PlanOut.model_validate(plan) for plan in plans]


@router.get("/workspaces/{workspace_id}/billing/subscription", response_model=SubscriptionOut)
def get_subscription(context: WorkspaceOwnerDep, db: SessionDep) -> SubscriptionOut:
    subscription = db.execute(select(Subscription).where(Subscription.workspace_id == context.id)).scalar_one_or_none()
    if subscription is None:
        return SubscriptionOut(plan_code=None, status="none", current_period_end=None, cancel_at_period_end=False)
    plan = db.execute(select(Plan).where(Plan.id == subscription.plan_id)).scalar_one_or_none() if subscription.plan_id else None
    return SubscriptionOut(
        plan_code=plan.code if plan else None, status=subscription.status,
        current_period_end=subscription.current_period_end, cancel_at_period_end=subscription.cancel_at_period_end,
    )


@router.post("/workspaces/{workspace_id}/billing/checkout", response_model=CheckoutSessionOut)
def create_checkout_session(plan_code: str, context: WorkspaceOwnerDep, db: SessionDep) -> CheckoutSessionOut:
    settings = get_settings()
    if not settings.stripe_secret_key:
        raise api_error(503, "billing_not_configured", "Stripe is not configured in this environment.")
    plan = db.execute(select(Plan).where(Plan.code == plan_code)).scalar_one_or_none()
    if plan is None or not plan.stripe_price_id:
        raise api_error(404, "plan_not_found", "Unknown or unpriced plan.")

    with StripeClient() as stripe:
        try:
            customer = stripe.create_customer(email=context.principal.user.email, workspace_id=context.id)
            session_obj = stripe.create_checkout_session(
                customer_id=customer.id, price_id=plan.stripe_price_id,
                success_url=settings.billing_success_url, cancel_url=settings.billing_cancel_url, workspace_id=context.id,
            )
        except StripeError as exc:
            raise api_error(502, "stripe_error", str(exc)) from exc

    record_audit(db, workspace_id=context.id, action="billing.checkout_started", actor=context.principal.user, target_type="workspace", target_id=context.id, summary=f"Started checkout for plan {plan_code}")
    db.commit()
    return CheckoutSessionOut(checkout_url=session_obj.url)


@router.post("/billing/webhook")
async def stripe_webhook(request: Request, db: SessionDep) -> dict:
    body = await request.body()
    signature = request.headers.get("stripe-signature", "")
    try:
        event = verify_webhook_signature(body, signature)
    except StripeWebhookSignatureError as exc:
        raise api_error(400, "invalid_webhook_signature", str(exc)) from exc

    applied = process_webhook_event(db, event)
    db.commit()
    return {"received": True, "applied": applied}


@router.get("/workspaces/{workspace_id}/billing/usage", response_model=list[UsageMetricOut])
def get_usage(context: WorkspaceOwnerDep, db: SessionDep) -> list[UsageMetricOut]:
    return [
        UsageMetricOut(metric=snapshot.metric, count=snapshot.count, limit=snapshot.limit)
        for metric in USAGE_METRICS
        for snapshot in [usage_module.get_usage(db, context.id, metric)]
    ]
