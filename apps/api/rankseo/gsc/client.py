"""Search Console API client (sites.list + searchanalytics.query).

Only documented, read-only endpoints are used. Pagination is bounded,
``rowLimit`` is capped at the documented 25,000, and 429/5xx responses are
retried with exponential backoff plus jitter.

Important semantics encoded here:

* ``position`` returned by the API is an average; to aggregate correctly we keep
  ``sum_top_position = position * impressions`` per row and divide by total
  impressions later. ``ctr`` is never averaged - it is recomputed as
  ``clicks / impressions``.
* query-level totals legitimately differ from page totals because Google omits
  some rows (anonymised queries). Coverage is recorded, never papered over.
* dates follow Search Console's America/Los_Angeles day boundary.
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)

GSC_TIMEZONE = ZoneInfo("America/Los_Angeles")
MAX_ROW_LIMIT = 25_000
MAX_PAGES_PER_QUERY = 40  # 40 * 25,000 = 1,000,000 rows per request set
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


class GscApiError(Exception):
    def __init__(self, message: str, *, status: int | None = None, code: str = "gsc_error") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class GscQuotaError(GscApiError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status=429, code="quota_exceeded")


@dataclass(slots=True)
class SearchAnalyticsRow:
    keys: list[str]
    clicks: int
    impressions: int
    ctr: float | None
    position: float | None

    @property
    def sum_top_position(self) -> float:
        """Reconstruct the summable position metric the API aggregates from."""
        if self.position is None or self.impressions <= 0:
            return 0.0
        return float(self.position) * float(self.impressions)


@dataclass(slots=True)
class SearchAnalyticsPage:
    rows: list[SearchAnalyticsRow] = field(default_factory=list)
    response_aggregation_type: str | None = None
    truncated: bool = False
    requests_made: int = 0


def gsc_today() -> date:
    """Today in Search Console's reporting timezone."""
    return datetime.now(GSC_TIMEZONE).date()


def final_data_through(reference: date | None = None) -> date:
    """Last date we treat as settled (Google backfills recent days)."""
    settings = get_settings()
    return (reference or gsc_today()) - timedelta(days=settings.gsc_final_data_lag_days)


class SearchConsoleClient:
    def __init__(self, access_token: str, *, client: httpx.Client | None = None, max_retries: int = 4) -> None:
        self._token = access_token
        self._settings = get_settings()
        self._owns_client = client is None
        self._http = client or httpx.Client(timeout=60.0, trust_env=False)
        self._max_retries = max_retries

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> SearchConsoleClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -------------------------------------------------------------- transport
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "RankSEO/0.1 (Search Console integration)",
        }

    def _request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self._settings.gsc_api_base}{path}"
        attempt = 0
        while True:
            attempt += 1
            try:
                response = self._http.request(method, url, headers=self._headers(), json=json_body)
            except httpx.HTTPError as exc:
                if attempt > self._max_retries:
                    raise GscApiError(
                        f"Search Console request failed: {type(exc).__name__}", code="network"
                    ) from exc
                self._sleep(attempt)
                continue

            if response.status_code in RETRY_STATUSES:
                if attempt > self._max_retries:
                    if response.status_code == 429:
                        raise GscQuotaError(
                            "Search Console quota exhausted; the sync will resume on the next run."
                        )
                    raise GscApiError(
                        f"Search Console returned {response.status_code} after {attempt} attempts",
                        status=response.status_code,
                        code="upstream_unavailable",
                    )
                retry_after = response.headers.get("retry-after")
                self._sleep(attempt, float(retry_after) if (retry_after or "").isdigit() else None)
                continue

            if response.status_code == 401:
                raise GscApiError("Google rejected the access token", status=401, code="unauthenticated")
            if response.status_code == 403:
                raise GscApiError(
                    "The connected Google account does not have permission for this property",
                    status=403,
                    code="permission_denied",
                )
            if response.status_code == 404:
                raise GscApiError("Search Console property not found", status=404, code="not_found")
            if response.status_code >= 400:
                raise GscApiError(
                    f"Search Console returned {response.status_code}", status=response.status_code
                )
            try:
                return response.json() or {}
            except ValueError as exc:
                raise GscApiError("Search Console returned a non-JSON response", code="bad_response") from exc

    def _sleep(self, attempt: int, retry_after: float | None = None) -> None:
        delay = retry_after if retry_after is not None else min(60.0, 2 ** attempt)
        time.sleep(delay * (0.6 + random.random() * 0.8))  # jitter

    # ---------------------------------------------------------------- methods
    def list_sites(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/sites")
        entries = payload.get("siteEntry") or []
        return [
            {
                "property_id": entry.get("siteUrl", ""),
                "permission_level": entry.get("permissionLevel", "siteUnverifiedUser"),
            }
            for entry in entries
            if entry.get("siteUrl")
        ]

    def has_read_permission(self, property_id: str) -> bool:
        allowed = {"siteOwner", "siteFullUser", "siteRestrictedUser"}
        for entry in self.list_sites():
            if entry["property_id"] == property_id:
                return entry["permission_level"] in allowed
        return False

    def search_analytics(
        self,
        property_id: str,
        *,
        start_date: date,
        end_date: date,
        dimensions: list[str] | None = None,
        row_limit: int | None = None,
        search_type: str = "web",
        data_state: str = "final",
        dimension_filter_groups: list[dict[str, Any]] | None = None,
        max_pages: int = MAX_PAGES_PER_QUERY,
        on_progress: Any = None,
    ) -> SearchAnalyticsPage:
        """Query Search Analytics, following ``startRow`` pagination to the end."""
        from urllib.parse import quote

        row_limit = min(row_limit or self._settings.gsc_row_limit, MAX_ROW_LIMIT)
        path = f"/sites/{quote(property_id, safe='')}/searchAnalytics/query"
        page = SearchAnalyticsPage()
        start_row = 0
        for index in range(max_pages):
            body: dict[str, Any] = {
                "startDate": start_date.isoformat(),
                "endDate": end_date.isoformat(),
                "dimensions": dimensions or [],
                "rowLimit": row_limit,
                "startRow": start_row,
                "type": search_type,
                "dataState": data_state,
            }
            if dimension_filter_groups:
                body["dimensionFilterGroups"] = dimension_filter_groups
            payload = self._request("POST", path, json_body=body)
            page.requests_made += 1
            page.response_aggregation_type = payload.get("responseAggregationType")
            rows = payload.get("rows") or []
            for raw in rows:
                page.rows.append(
                    SearchAnalyticsRow(
                        keys=[str(k) for k in (raw.get("keys") or [])],
                        clicks=int(raw.get("clicks") or 0),
                        impressions=int(raw.get("impressions") or 0),
                        ctr=float(raw["ctr"]) if raw.get("ctr") is not None else None,
                        position=float(raw["position"]) if raw.get("position") is not None else None,
                    )
                )
            if on_progress:
                on_progress(index + 1, len(page.rows))
            if len(rows) < row_limit:
                return page
            start_row += row_limit
        page.truncated = True
        log.warning(
            "search analytics pagination cap reached for %s (%s..%s)", property_id, start_date, end_date
        )
        return page
