"""GA4 Data API client (runReport only - read-only, same discipline as
rankseo.gsc.client: bounded pagination, retry with jitter, no write
endpoint ever called).
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_PAGE_ROWS = 100_000  # GA4's own documented per-request row cap
MAX_PAGES_PER_QUERY = 20


class Ga4ApiError(Exception):
    def __init__(self, message: str, *, status: int | None = None, code: str = "ga4_error") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(slots=True)
class Ga4Row:
    dimensions: list[str]
    sessions: int
    engaged_sessions: int
    key_events: int
    conversions: int
    revenue: float | None


@dataclass(slots=True)
class Ga4ReportPage:
    rows: list[Ga4Row] = field(default_factory=list)
    truncated: bool = False


# Organic-only: every report is filtered to sessionDefaultChannelGroup =
# "Organic Search", so every row here is already scoped the same way
# Search Console's own impressions are - observed organic performance,
# never total site traffic, never paid.
ORGANIC_CHANNEL_FILTER = {
    "filter": {
        "fieldName": "sessionDefaultChannelGroup",
        "stringFilter": {"matchType": "EXACT", "value": "Organic Search"},
    }
}


class Ga4Client:
    def __init__(self, access_token: str, *, client: httpx.Client | None = None, max_retries: int = 4) -> None:
        self._token = access_token
        self._settings = get_settings()
        self._owns_client = client is None
        self._http = client or httpx.Client(timeout=60.0, trust_env=False)
        self._max_retries = max_retries

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> Ga4Client:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "RankSEO/0.1 (GA4 integration)",
        }

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._settings.ga4_api_base}{path}"
        attempt = 0
        while True:
            attempt += 1
            try:
                response = self._http.post(url, headers=self._headers(), json=body)
            except httpx.HTTPError as exc:
                if attempt > self._max_retries:
                    raise Ga4ApiError(f"GA4 request failed: {type(exc).__name__}", code="network") from exc
                self._sleep(attempt)
                continue
            if response.status_code in RETRY_STATUSES:
                if attempt > self._max_retries:
                    raise Ga4ApiError(f"GA4 returned {response.status_code} after {attempt} attempts", status=response.status_code, code="upstream_unavailable")
                self._sleep(attempt)
                continue
            if response.status_code == 401:
                raise Ga4ApiError("Google rejected the access token", status=401, code="unauthenticated")
            if response.status_code == 403:
                raise Ga4ApiError("The connected account does not have permission for this property", status=403, code="permission_denied")
            if response.status_code == 404:
                raise Ga4ApiError("GA4 property not found", status=404, code="not_found")
            if response.status_code >= 400:
                raise Ga4ApiError(f"GA4 returned {response.status_code}", status=response.status_code)
            try:
                return response.json() or {}
            except ValueError as exc:
                raise Ga4ApiError("GA4 returned a non-JSON response", code="bad_response") from exc

    def _sleep(self, attempt: int) -> None:
        time.sleep(min(60.0, 2 ** attempt) * (0.6 + random.random() * 0.8))

    @staticmethod
    def _metric_int(metrics: list[str], index: int) -> int:
        try:
            return int(float(metrics[index])) if index < len(metrics) else 0
        except (ValueError, TypeError):
            return 0

    @staticmethod
    def _metric_float(metrics: list[str], index: int) -> float | None:
        if index >= len(metrics):
            return None
        try:
            return float(metrics[index])
        except (ValueError, TypeError):
            return None

    def _parse_rows(self, payload: dict[str, Any]) -> list[Ga4Row]:
        rows: list[Ga4Row] = []
        for raw in payload.get("rows") or []:
            dims = [d.get("value", "") for d in raw.get("dimensionValues") or []]
            metrics = [m.get("value", "0") for m in raw.get("metricValues") or []]
            rows.append(Ga4Row(
                dimensions=dims,
                sessions=self._metric_int(metrics, 0), engaged_sessions=self._metric_int(metrics, 1),
                key_events=self._metric_int(metrics, 2), conversions=self._metric_int(metrics, 3),
                revenue=self._metric_float(metrics, 4),
            ))
        return rows

    def run_report(
        self, property_id: str, *, start_date: date, end_date: date, dimensions: list[str] | None = None,
    ) -> Ga4ReportPage:
        body = {
            "dateRanges": [{"startDate": start_date.isoformat(), "endDate": end_date.isoformat()}],
            "dimensions": [{"name": d} for d in (dimensions or [])],
            "metrics": [
                {"name": "sessions"}, {"name": "engagedSessions"}, {"name": "keyEvents"},
                {"name": "conversions"}, {"name": "totalRevenue"},
            ],
            "dimensionFilter": ORGANIC_CHANNEL_FILTER,
            "limit": MAX_PAGE_ROWS,
        }
        page = Ga4ReportPage()
        offset = 0
        for _ in range(MAX_PAGES_PER_QUERY):
            body["offset"] = offset
            payload = self._post(f"/{property_id}:runReport", body)
            batch = self._parse_rows(payload)
            page.rows.extend(batch)
            total = int(payload.get("rowCount") or 0)
            offset += len(batch)
            if not batch or offset >= total:
                return page
        page.truncated = True
        log.warning("GA4 report pagination cap reached for %s (%s..%s)", property_id, start_date, end_date)
        return page

    def site_daily(self, property_id: str, *, start_date: date, end_date: date) -> Ga4ReportPage:
        return self.run_report(property_id, start_date=start_date, end_date=end_date, dimensions=["date"])

    def landing_page_daily(self, property_id: str, *, start_date: date, end_date: date) -> Ga4ReportPage:
        return self.run_report(property_id, start_date=start_date, end_date=end_date, dimensions=["date", "landingPagePlusQueryString"])
