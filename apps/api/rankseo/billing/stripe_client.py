"""Phase 12.2: Stripe integration, test-mode only.

No live Stripe keys exist in this environment. Every call here is
implemented against Stripe's documented, versioned REST API shape and
contract-tested against a mocked HTTP transport
(test_billing.py) - the same honesty standard already applied to
GSC/GA4/Shopify. Never claim a live charge succeeded; this module never
stores raw card data (Stripe's Checkout/Elements collect it directly on
Stripe's own page/iframe - it never transits RankSEO's server).
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass

import httpx

from ..config import get_settings

STRIPE_API_BASE = "https://api.stripe.com/v1"
WEBHOOK_TOLERANCE_SECONDS = 300  # Stripe's own documented replay tolerance


class StripeError(Exception):
    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class StripeWebhookSignatureError(Exception):
    pass


@dataclass(slots=True)
class StripeCustomer:
    id: str
    email: str | None


@dataclass(slots=True)
class StripeCheckoutSession:
    id: str
    url: str


def verify_webhook_signature(payload_body: bytes, signature_header: str, *, secret: str | None = None, now: float | None = None) -> dict:
    """Stripe's own documented scheme: 'Stripe-Signature: t=<ts>,v1=<sig>',
    sig = HMAC-SHA256(secret, f'{ts}.{payload}'). Rejects a timestamp
    older than the tolerance window - the same replay-protection
    discipline already applied to the connector SDK's manifest versions
    and the GitHub-style HMAC webhook auth in revenue.py."""
    settings = get_settings()
    webhook_secret = secret if secret is not None else settings.stripe_webhook_secret
    if not webhook_secret:
        raise StripeWebhookSignatureError("No Stripe webhook secret configured")

    parts = dict(item.split("=", 1) for item in signature_header.split(",") if "=" in item)
    timestamp = parts.get("t")
    signature = parts.get("v1")
    if not timestamp or not signature:
        raise StripeWebhookSignatureError("Malformed Stripe-Signature header")

    current_time = now if now is not None else time.time()
    if abs(current_time - float(timestamp)) > WEBHOOK_TOLERANCE_SECONDS:
        raise StripeWebhookSignatureError("Stripe webhook timestamp outside tolerance window")

    signed_payload = f"{timestamp}.{payload_body.decode('utf-8')}"
    expected = hmac.new(webhook_secret.encode("utf-8"), signed_payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise StripeWebhookSignatureError("Stripe webhook signature mismatch")

    import json

    return json.loads(payload_body)


class StripeClient:
    def __init__(self, *, client: httpx.Client | None = None) -> None:
        settings = get_settings()
        self._owns_client = client is None
        self._http = client or httpx.Client(timeout=20.0, trust_env=False)
        self._secret_key = settings.stripe_secret_key

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> StripeClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._secret_key}"}

    def _request(self, method: str, path: str, *, data: dict | None = None) -> dict:
        response = self._http.request(method, f"{STRIPE_API_BASE}{path}", headers=self._headers(), data=data)
        if response.status_code >= 400:
            raise StripeError(f"Stripe returned {response.status_code}: {response.text}", status=response.status_code)
        return response.json()

    def create_customer(self, *, email: str, workspace_id: str) -> StripeCustomer:
        body = self._request("POST", "/customers", data={"email": email, "metadata[workspace_id]": workspace_id})
        return StripeCustomer(id=body["id"], email=body.get("email"))

    def create_checkout_session(self, *, customer_id: str, price_id: str, success_url: str, cancel_url: str, workspace_id: str) -> StripeCheckoutSession:
        body = self._request(
            "POST", "/checkout/sessions",
            data={
                "customer": customer_id, "mode": "subscription", "success_url": success_url, "cancel_url": cancel_url,
                "line_items[0][price]": price_id, "line_items[0][quantity]": 1, "metadata[workspace_id]": workspace_id,
            },
        )
        return StripeCheckoutSession(id=body["id"], url=body["url"])

    def cancel_subscription(self, subscription_id: str, *, at_period_end: bool = True) -> dict:
        if at_period_end:
            return self._request("POST", f"/subscriptions/{subscription_id}", data={"cancel_at_period_end": "true"})
        return self._request("DELETE", f"/subscriptions/{subscription_id}")
