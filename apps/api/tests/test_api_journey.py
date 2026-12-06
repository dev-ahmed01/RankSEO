"""End-to-end API journey.

Covers the full Phase 1-3 flow over HTTP: onboard a workspace and site, set the
business profile, start verification, import search data through the real job,
read analytics, run scoring, review and dismiss opportunities, and confirm the
audit trail. Crawling is covered separately in ``test_crawler.py``, where a
mock transport lets the real network path run safely.
"""

from __future__ import annotations

import io
from datetime import timedelta

import pytest

from rankseo.gsc.client import final_data_through
from rankseo.jobs import drain

from .conftest import make_member

FIXTURE_PREFIX = "https://demo-journey.rankseo.test/"


@pytest.fixture()
def demo_workspace(owner) -> str:
    response = owner.post("/api/v1/workspaces", json={"name": "Journey demo", "kind": "demo"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture()
def journey_site(owner, demo_workspace) -> dict:
    response = owner.post(
        f"/api/v1/workspaces/{demo_workspace}/sites",
        json={
            "name": "Journey fixture site",
            "url_prefix": FIXTURE_PREFIX,
            "authorisation_confirmed": True,
            "gsc_property_id": "sc-domain:demo-journey.rankseo.test",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _mark_verified(site_id: str) -> None:
    """Verification has its own tests; here we only need a verified site."""
    from rankseo.db import session_scope, utcnow
    from rankseo.models import Site

    with session_scope() as session:
        site = session.get(Site, site_id)
        site.is_verified = True
        site.verified_at = utcnow()
        site.verification_method = "fixture"


def _csv(days: int = 40) -> bytes:
    final = final_data_through()
    header = "date,page,query,device,country,clicks,impressions,position\n"
    lines = []
    for offset in range(days):
        day = (final - timedelta(days=offset)).isoformat()
        # Below-baseline CTR on the Leeds page, healthy CTR on the home page.
        lines.append(f"{day},{FIXTURE_PREFIX}leeds,widgets leeds,mobile,gbr,0,40,11.5\n")
        lines.append(f"{day},{FIXTURE_PREFIX}leeds,cheap widgets leeds,mobile,gbr,0,20,14.0\n")
        lines.append(f"{day},{FIXTURE_PREFIX},widgets,desktop,gbr,4,60,3.2\n")
        lines.append(f"{day},{FIXTURE_PREFIX}bristol,widgets bristol,mobile,gbr,0,25,12.0\n")
    return (header + "".join(lines)).encode()


def _add_pages(site_id: str, workspace_id: str) -> None:
    """Seed a small page inventory the way a crawl would leave it."""
    from rankseo.db import session_scope
    from rankseo.models import Page

    rows = [
        (
            f"{FIXTURE_PREFIX}leeds",
            "/leeds",
            "Widgets in Leeds | Journey Co",
            "Widgets in Leeds with next-day delivery and a two year warranty on every order.",
            "Widgets in Leeds",
            "We supply widgets in Leeds with next day delivery across Yorkshire.",
        ),
        (
            FIXTURE_PREFIX,
            "/",
            "Journey Co | Widgets",
            "Widget supplier covering Leeds and Sheffield with next-day delivery as standard.",
            "Widgets delivered next day",
            "Journey Co supplies widgets in Leeds and Sheffield.",
        ),
        (
            f"{FIXTURE_PREFIX}bristol",
            "/bristol",
            "Widgets in Bristol | Journey Co",
            "Widgets in Bristol with next-day delivery and a two year warranty on every order.",
            "Widgets in Bristol",
            "We supply widgets in Bristol.",
        ),
        (f"{FIXTURE_PREFIX}no-meta", "/no-meta", "No meta here", None, "No meta here", "Body text."),
    ]
    with session_scope() as session:
        for url, path, title, description, h1, text in rows:
            session.add(
                Page(
                    workspace_id=workspace_id,
                    site_id=site_id,
                    url=url,
                    url_path=path,
                    status_code=200,
                    title=title,
                    meta_description=description,
                    h1=h1,
                    visible_text_excerpt=text,
                    word_count=200,
                    crawl_eligible=True,
                    inferred_indexable=True,
                    is_canonical_self=True,
                    canonical_url=url,
                    data_source="live_crawl",
                )
            )


# ------------------------------------------------------------------ onboarding
def test_https_is_required_for_a_live_workspace(owner, workspace_a):
    response = owner.post(
        f"/api/v1/workspaces/{workspace_a}/sites",
        json={"name": "Insecure", "url_prefix": "http://plain.example/"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "https_required"


def test_fixture_origins_are_confined_to_demo_workspaces(owner, workspace_a):
    response = owner.post(
        f"/api/v1/workspaces/{workspace_a}/sites",
        json={"name": "Fixture in live", "url_prefix": FIXTURE_PREFIX},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "fixture_requires_demo_workspace"


def test_demo_and_live_workspaces_coexist(owner, workspace_a, demo_workspace, journey_site):
    workspaces = {w["id"]: w for w in owner.get("/api/v1/workspaces").json()}
    assert workspaces[workspace_a]["kind"] == "live"
    assert workspaces[demo_workspace]["kind"] == "demo"
    assert journey_site["is_fixture_origin"] is True


def test_duplicate_site_registration_is_refused(owner, demo_workspace, journey_site):
    response = owner.post(
        f"/api/v1/workspaces/{demo_workspace}/sites",
        json={"name": "Again", "url_prefix": FIXTURE_PREFIX},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "site_already_registered"


def test_url_prefix_is_normalised_on_registration(owner, demo_workspace):
    response = owner.post(
        f"/api/v1/workspaces/{demo_workspace}/sites",
        json={"name": "Prefixed", "url_prefix": "https://demo-prefix.rankseo.test/uk/leeds?utm_source=x"},
    )
    assert response.status_code == 201
    assert response.json()["url_prefix"] == "https://demo-prefix.rankseo.test/uk/"
    assert response.json()["origin"] == "https://demo-prefix.rankseo.test"


# ---------------------------------------------------------------- empty states
def test_a_new_site_reports_empty_states_not_fabricated_numbers(owner, journey_site):
    site_id = journey_site["id"]
    overview = owner.get(f"/api/v1/sites/{site_id}/overview").json()
    assert overview["site"]["has_search_data"] is False
    clicks_card = next(card for card in overview["cards"] if card["key"] == "clicks")
    assert clicks_card["value"] is None, "no data must read as null, never as zero"
    ctr_card = next(card for card in overview["cards"] if card["key"] == "ctr")
    assert ctr_card["value"] is None
    assert overview["timeseries"] == []
    assert owner.get(f"/api/v1/sites/{site_id}/pages").json()["meta"]["total"] == 0
    assert owner.get(f"/api/v1/sites/{site_id}/opportunities").json()["meta"]["total"] == 0


def test_crawl_is_refused_until_the_site_is_verified(owner, journey_site):
    response = owner.post(f"/api/v1/sites/{journey_site['id']}/crawls", json={})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "site_not_verified"


def test_sync_is_refused_without_a_connected_integration(owner, journey_site):
    _mark_verified(journey_site["id"])
    response = owner.post(f"/api/v1/sites/{journey_site['id']}/search/sync", json={})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "not_connected"
    assert "CSV export" in response.json()["error"]["message"]


# --------------------------------------------------------------- verification
def test_verification_challenge_gives_actionable_instructions(owner, journey_site):
    response = owner.post(
        f"/api/v1/sites/{journey_site['id']}/verify", json={"method": "well_known"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["token"].startswith("rankseo-")
    assert ".well-known/rankseo-site-verification.txt" in body["location"]
    assert body["status"] == "pending"
    assert body["instructions"]

    listed = owner.get(f"/api/v1/sites/{journey_site['id']}/verify").json()
    assert any(item["method"] == "well_known" for item in listed)


def test_check_without_a_challenge_is_refused(owner, journey_site):
    response = owner.post(f"/api/v1/sites/{journey_site['id']}/verify/check")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_pending_challenge"


def test_google_property_verification_needs_both_permission_and_authorisation(owner, journey_site):
    owner.patch(f"/api/v1/sites/{journey_site['id']}", json={"authorisation_confirmed": False})
    owner.post(f"/api/v1/sites/{journey_site['id']}/verify", json={"method": "google_property"})
    response = owner.post(f"/api/v1/sites/{journey_site['id']}/verify/check?method=google_property")
    assert response.status_code == 200
    assert response.json()["verified"] is False
    assert "authorisation has not been confirmed" in response.json()["detail"]


# ------------------------------------------------------------ business profile
def test_business_profile_round_trip(owner, journey_site):
    site_id = journey_site["id"]
    assert owner.get(f"/api/v1/sites/{site_id}/business-profile").json() is None
    payload = {
        "business_name": "Journey Co",
        "category": "Widget supplier",
        "locale": "en-GB",
        "brand_terms": ["journey co"],
        "served_countries": ["United Kingdom"],
        "served_cities": ["Leeds", "Sheffield"],
        "served_services": ["widgets"],
        "excluded_locations": ["Bristol"],
        "excluded_services": ["gadget repair"],
        "synonyms": {"widgets": ["widget"]},
        "conversion_goals": ["Quote requested"],
    }
    response = owner.put(f"/api/v1/sites/{site_id}/business-profile", json=payload)
    assert response.status_code == 200
    stored = owner.get(f"/api/v1/sites/{site_id}/business-profile").json()
    assert stored["served_cities"] == ["Leeds", "Sheffield"]
    assert stored["excluded_locations"] == ["Bristol"]


def test_contradictory_locations_are_refused(owner, journey_site):
    response = owner.put(
        f"/api/v1/sites/{journey_site['id']}/business-profile",
        json={
            "business_name": "Journey Co",
            "served_cities": ["Leeds"],
            "excluded_locations": ["leeds"],
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "contradictory_locations"


def test_contradictory_services_are_refused(owner, journey_site):
    response = owner.put(
        f"/api/v1/sites/{journey_site['id']}/business-profile",
        json={
            "business_name": "Journey Co",
            "served_services": ["widgets"],
            "excluded_services": ["Widgets"],
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "contradictory_services"


# -------------------------------------------------------------------- import
def test_import_schema_is_downloadable(owner):
    schema = owner.get("/api/v1/search/import-schema").json()
    assert "date" in schema["schema_csv"]
    assert schema["required_columns"] == ["clicks", "impressions"]
    csv_file = owner.get("/api/v1/search/import-schema.csv")
    assert csv_file.status_code == 200
    assert "attachment" in csv_file.headers["content-disposition"]


def test_import_preview_then_apply_then_analytics(owner, journey_site, demo_workspace):
    site_id = journey_site["id"]
    _mark_verified(site_id)
    _add_pages(site_id, demo_workspace)
    owner.put(
        f"/api/v1/sites/{site_id}/business-profile",
        json={
            "business_name": "Journey Co",
            "brand_terms": ["journey co"],
            "served_countries": ["United Kingdom"],
            "served_cities": ["Leeds", "Sheffield"],
            "served_services": ["widgets"],
            "excluded_locations": ["Bristol"],
        },
    )

    payload = _csv()
    preview = owner.post(
        f"/api/v1/sites/{site_id}/search/import/preview",
        files={"file": ("export.csv", io.BytesIO(payload), "text/csv")},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["shape"] == "daily"
    assert body["grain"] == "page_query_daily"
    assert body["rows_accepted"] == 160
    assert body["rows_rejected"] == 0
    assert body["preview"]
    assert body["staging_token"]

    applied = owner.post(
        f"/api/v1/sites/{site_id}/search/import",
        data={
            "staging_token": body["staging_token"],
            "filename": "export.csv",
            "property_id": "sc-domain:demo-journey.rankseo.test",
        },
    )
    assert applied.status_code == 202, applied.text
    assert drain(max_jobs=10) >= 1

    imports = owner.get(f"/api/v1/sites/{site_id}/search/imports").json()
    assert imports[0]["status"] == "succeeded"
    assert imports[0]["rows_accepted"] == 160
    assert imports[0]["grain"] == "page_query_daily"

    analytics = owner.get(
        f"/api/v1/sites/{site_id}/search/analytics?dimension=query&window_days=28"
    ).json()
    assert analytics["totals"]["current"]["impressions"] > 0
    assert analytics["provenance"]["source"] == "gsc_csv"
    assert analytics["provenance"]["is_demo_data"] is True
    assert any("not total Google search volume" in c for c in analytics["provenance"]["caveats"])
    assert analytics["windows"]["days"] == 28
    rows = analytics["rows"]
    assert rows and "query" in rows[0]
    # CTR must be recomputed from the totals, never averaged.
    top = rows[0]
    assert top["ctr"] == pytest.approx(top["clicks"] / top["impressions"])

    # Reconciliation against the known fixture totals.
    page_rows = owner.get(
        f"/api/v1/sites/{site_id}/search/analytics?dimension=page&window_days=28"
    ).json()["rows"]
    by_page = {row["page"]: row for row in page_rows}
    leeds = by_page[f"{FIXTURE_PREFIX}leeds"]
    assert leeds["impressions"] == 28 * 60, "40 + 20 impressions per day over 28 days"
    assert leeds["clicks"] == 0
    home = by_page[FIXTURE_PREFIX]
    assert home["impressions"] == 28 * 60
    assert home["clicks"] == 28 * 4
    assert home["ctr"] == pytest.approx(4 / 60)


def test_repeated_import_is_idempotent(owner, journey_site, demo_workspace):
    site_id = journey_site["id"]
    _mark_verified(site_id)
    payload = _csv()
    totals = []
    for _ in range(2):
        preview = owner.post(
            f"/api/v1/sites/{site_id}/search/import/preview",
            files={"file": ("export.csv", io.BytesIO(payload), "text/csv")},
        ).json()
        owner.post(
            f"/api/v1/sites/{site_id}/search/import",
            data={
                "staging_token": preview["staging_token"],
                "filename": "export.csv",
                "property_id": "sc-domain:demo-journey.rankseo.test",
            },
        )
        drain(max_jobs=10)
        analytics = owner.get(
            f"/api/v1/sites/{site_id}/search/analytics?dimension=date&window_days=28"
        ).json()
        totals.append(analytics["totals"]["current"]["impressions"])
    assert totals[0] == totals[1], "importing the same export twice must not double count"


def test_import_requires_an_explicit_property(owner, journey_site):
    site_id = journey_site["id"]
    _mark_verified(site_id)
    owner.patch(f"/api/v1/sites/{site_id}", json={"gsc_property_id": ""})
    preview = owner.post(
        f"/api/v1/sites/{site_id}/search/import/preview",
        files={"file": ("export.csv", io.BytesIO(_csv(2)), "text/csv")},
    ).json()
    response = owner.post(
        f"/api/v1/sites/{site_id}/search/import",
        data={"staging_token": preview["staging_token"], "filename": "export.csv"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "property_required"


def test_rejected_rows_are_reported(owner, journey_site):
    payload = (
        b"date,page,query,device,country,clicks,impressions,position\n"
        b"2026-03-10,https://elsewhere.test/x,widget,mobile,gbr,1,10,5.0\n"
        + f"{final_data_through().isoformat()},{FIXTURE_PREFIX}ok,widget,mobile,gbr,1,10,5.0\n".encode()
    )
    preview = owner.post(
        f"/api/v1/sites/{journey_site['id']}/search/import/preview",
        files={"file": ("mixed.csv", io.BytesIO(payload), "text/csv")},
    ).json()
    assert preview["rows_accepted"] == 1
    assert preview["rows_rejected"] == 1
    assert preview["rejections"]["page_outside_property_scope"] == 1
    assert preview["rejection_samples"][0]["line"] == 2


def test_oversized_upload_is_refused(owner, journey_site):
    from rankseo.config import get_settings

    settings = get_settings()
    original = settings.import_max_bytes
    object.__setattr__(settings, "import_max_bytes", 100)
    try:
        response = owner.post(
            f"/api/v1/sites/{journey_site['id']}/search/import/preview",
            files={"file": ("big.csv", io.BytesIO(b"x" * 5000), "text/csv")},
        )
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "file_too_large"
    finally:
        object.__setattr__(settings, "import_max_bytes", original)


# ----------------------------------------------------------------- scoring
@pytest.fixture()
def with_data(owner, journey_site, demo_workspace):
    site_id = journey_site["id"]
    _mark_verified(site_id)
    _add_pages(site_id, demo_workspace)
    owner.put(
        f"/api/v1/sites/{site_id}/business-profile",
        json={
            "business_name": "Journey Co",
            "brand_terms": ["journey co"],
            "served_countries": ["United Kingdom"],
            "served_cities": ["Leeds", "Sheffield"],
            "served_services": ["widgets"],
            "excluded_locations": ["Bristol"],
        },
    )
    preview = owner.post(
        f"/api/v1/sites/{site_id}/search/import/preview",
        files={"file": ("export.csv", io.BytesIO(_csv()), "text/csv")},
    ).json()
    owner.post(
        f"/api/v1/sites/{site_id}/search/import",
        data={
            "staging_token": preview["staging_token"],
            "filename": "export.csv",
            "property_id": "sc-domain:demo-journey.rankseo.test",
        },
    )
    drain(max_jobs=10)
    run = owner.post(f"/api/v1/sites/{site_id}/opportunity-runs")
    assert run.status_code == 202
    drain(max_jobs=10)
    return site_id


def test_opportunity_run_reports_its_window_and_rules(owner, with_data):
    runs = owner.get(f"/api/v1/sites/{with_data}/opportunity-runs").json()
    assert runs
    run = runs[0]
    assert run["status"] == "succeeded"
    assert run["window_days"] == 28
    assert run["rule_version"]
    assert run["weights"]["relevance"] == 0.30
    assert run["clusters_built"] > 0


def test_excluded_city_produces_no_opportunity_via_the_api(owner, with_data):
    rows = owner.get(f"/api/v1/sites/{with_data}/opportunities?limit=200").json()["items"]
    assert rows
    assert not any("bristol" in f"{r['title']} {r['cluster_label'] or ''}".lower() for r in rows)
    excluded = owner.get(f"/api/v1/sites/{with_data}/excluded-queries").json()["items"]
    assert any("bristol" in row["query"].lower() for row in excluded)
    assert all("excluded_location" in row["reasons"] for row in excluded if "bristol" in row["query"])


def test_opportunity_detail_exposes_the_score_breakdown_and_evidence(owner, with_data):
    rows = owner.get(
        f"/api/v1/sites/{with_data}/opportunities?kind=opportunity&limit=50"
    ).json()["items"]
    assert rows
    detail = owner.get(f"/api/v1/sites/{with_data}/opportunities/{rows[0]['id']}").json()
    assert detail["score_components"]["components"]["relevance"]["weight"] == 0.30
    assert detail["evidence"]
    assert detail["coverage"]["windows"]["days"] == 28
    assert detail["provenance"]["grain"] == "page_query_daily"
    assert detail["opportunity"]["explanation"]


def test_scoring_settings_can_be_read_and_updated(owner, with_data):
    settings = owner.get(f"/api/v1/sites/{with_data}/scoring-settings").json()
    assert settings["weights"]["demand"] == 0.20
    assert "min_impressions_low_ctr" in settings["thresholds"]

    response = owner.put(
        f"/api/v1/sites/{with_data}/scoring-settings",
        json={
            "weights": {
                "demand": 0.1, "relevance": 0.4, "intent": 0.2, "opportunity": 0.2, "trend": 0.1
            },
            "thresholds": {"min_impressions_low_ctr": 50},
        },
    )
    assert response.status_code == 200
    assert response.json()["weights"]["relevance"] == 0.4
    assert response.json()["thresholds"]["min_impressions_low_ctr"] == 50


def test_invalid_scoring_weights_are_refused(owner, with_data):
    response = owner.put(
        f"/api/v1/sites/{with_data}/scoring-settings",
        json={"weights": {"demand": 0.9, "relevance": 0.9, "intent": 0.1, "opportunity": 0.1, "trend": 0.1}},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_weights"


def test_unknown_threshold_is_refused(owner, with_data):
    response = owner.put(
        f"/api/v1/sites/{with_data}/scoring-settings", json={"thresholds": {"made_up": 1}}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_threshold"


# --------------------------------------------------------------- review flow
def test_review_lifecycle_and_state_machine(owner, with_data):
    rows = owner.get(f"/api/v1/sites/{with_data}/opportunities?limit=5").json()["items"]
    target = rows[0]["id"]

    assert (
        owner.patch(
            f"/api/v1/sites/{with_data}/opportunities/{target}",
            json={"status": "reviewing", "note": "Looking into it"},
        ).json()["status"]
        == "reviewing"
    )
    accepted = owner.patch(
        f"/api/v1/sites/{with_data}/opportunities/{target}",
        json={"status": "accepted", "note": "Queued for a later optimisation batch"},
    )
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "accepted"
    assert accepted.json()["status_changed_at"]

    # accepted -> new is not a legal transition
    invalid = owner.patch(
        f"/api/v1/sites/{with_data}/opportunities/{target}", json={"status": "new"}
    )
    assert invalid.status_code == 409
    assert invalid.json()["error"]["code"] == "invalid_transition"

    dismissed = owner.patch(
        f"/api/v1/sites/{with_data}/opportunities/{target}",
        json={"status": "dismissed", "note": "Not a priority this quarter"},
    )
    assert dismissed.status_code == 200
    assert dismissed.json()["status"] == "dismissed"


def test_bulk_review_reports_what_it_skipped(owner, with_data):
    rows = owner.get(f"/api/v1/sites/{with_data}/opportunities?status=new&limit=5").json()["items"]
    ids = [row["id"] for row in rows[:3]]
    response = owner.post(
        f"/api/v1/sites/{with_data}/opportunities/bulk",
        json={"ids": ids + ["0" * 32], "status": "reviewing", "note": "Bulk triage"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["updated_count"] == len(ids)
    assert any(item["reason"] == "not found in this site" for item in body["skipped"])


def test_viewer_cannot_change_opportunity_status(owner, with_data, demo_workspace):
    viewer = make_member(owner, demo_workspace, "journey-viewer@example.test", "viewer", "ViewPass!2026x")
    rows = owner.get(f"/api/v1/sites/{with_data}/opportunities?limit=1").json()["items"]
    response = viewer.patch(
        f"/api/v1/sites/{with_data}/opportunities/{rows[0]['id']}", json={"status": "dismissed"}
    )
    assert response.status_code == 403
    assert viewer.get(f"/api/v1/sites/{with_data}/opportunities").status_code == 200


def test_invalid_status_filter_is_rejected(owner, with_data):
    response = owner.get(f"/api/v1/sites/{with_data}/opportunities?status=not_a_status")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_status"


# ------------------------------------------------------- pagination and sort
def test_pagination_and_sorting_are_validated(owner, with_data):
    first = owner.get(f"/api/v1/sites/{with_data}/opportunities?limit=2&offset=0").json()
    assert len(first["items"]) <= 2
    assert first["meta"]["limit"] == 2
    if first["meta"]["total"] > 2:
        assert first["meta"]["has_more"] is True
        second = owner.get(f"/api/v1/sites/{with_data}/opportunities?limit=2&offset=2").json()
        assert {i["id"] for i in first["items"]}.isdisjoint({i["id"] for i in second["items"]})

    assert owner.get(f"/api/v1/sites/{with_data}/opportunities?limit=0").status_code == 422
    assert owner.get(f"/api/v1/sites/{with_data}/opportunities?limit=5000").status_code == 422
    assert owner.get(f"/api/v1/sites/{with_data}/opportunities?offset=-1").status_code == 422
    assert owner.get(f"/api/v1/sites/{with_data}/opportunities?order=sideways").status_code == 422

    bad_sort = owner.get(f"/api/v1/sites/{with_data}/opportunities?sort=drop_table")
    assert bad_sort.status_code == 422
    assert bad_sort.json()["error"]["code"] == "invalid_sort"

    ascending = owner.get(
        f"/api/v1/sites/{with_data}/opportunities?sort=impressions&order=asc&limit=50"
    ).json()["items"]
    values = [row["impressions"] for row in ascending]
    assert values == sorted(values)


def test_page_search_and_filters(owner, with_data):
    pages = owner.get(f"/api/v1/sites/{with_data}/pages?search=leeds&with_metrics=true").json()
    assert pages["meta"]["total"] >= 1
    assert all("leeds" in row["url"].lower() for row in pages["items"])
    assert pages["items"][0]["impressions_28d"] is not None

    missing = owner.get(f"/api/v1/sites/{with_data}/pages?has_description=false").json()
    assert all(row["meta_description"] is None for row in missing["items"])

    assert owner.get(f"/api/v1/sites/{with_data}/pages?status_code=200").json()["meta"]["total"] >= 1
    assert owner.get(f"/api/v1/sites/{with_data}/pages?sort=nope").status_code == 422


def test_page_detail_separates_index_concepts(owner, with_data):
    pages = owner.get(f"/api/v1/sites/{with_data}/pages?search=leeds").json()["items"]
    detail = owner.get(f"/api/v1/sites/{with_data}/pages/{pages[0]['id']}").json()
    assert detail["page"]["inferred_indexable"] is True
    assert detail["page"]["google_index_status"] == "unknown"
    assert detail["top_queries"]
    assert any("not Google's index status" in c for c in detail["provenance"]["caveats"])


def test_csv_exports_work(owner, with_data):
    pages_csv = owner.get(f"/api/v1/sites/{with_data}/pages-export")
    assert pages_csv.status_code == 200
    assert "url,status_code" in pages_csv.text

    search_csv = owner.get(f"/api/v1/sites/{with_data}/search/export?dimension=query")
    assert search_csv.status_code == 200
    assert search_csv.headers["X-RankSEO-Grain"] == "page_query_daily"
    assert search_csv.headers["X-RankSEO-Source"] == "gsc_csv"


# --------------------------------------------------------------- audit trail
def test_the_journey_is_fully_audited(owner, with_data, demo_workspace):
    events = owner.get(f"/api/v1/workspaces/{demo_workspace}/audit?limit=200").json()["items"]
    actions = {event["action"] for event in events}
    for expected in (
        "site.created",
        "business_profile.created",
        "search.import_queued",
        "search.imported",
        "opportunities.run_queued",
        "opportunities.recomputed",
    ):
        assert expected in actions, f"{expected} missing from the audit trail: {sorted(actions)}"
    assert all(event["actor_email"] or event["action"].startswith("search.") for event in events)


def test_audit_entries_never_contain_credentials(owner, with_data, demo_workspace):
    body = owner.get(f"/api/v1/workspaces/{demo_workspace}/audit?limit=200").text.lower()
    for marker in ("argon2", "refresh_token", "client_secret", "ya29."):
        assert marker not in body


def test_audit_can_be_filtered(owner, with_data, demo_workspace):
    filtered = owner.get(
        f"/api/v1/workspaces/{demo_workspace}/audit?action=search."
    ).json()["items"]
    assert filtered
    assert all(event["action"].startswith("search.") for event in filtered)


# ------------------------------------------------------------------- health
def test_health_reports_database_and_migration_state(client):
    body = client.get("/api/v1/health").json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert body["migrations_applied"] is True
    assert body["environment"] == "test"
    assert body["checks"]["google_oauth_configured"] is False


def test_liveness_needs_no_authentication(client):
    assert client.get("/api/v1/health/live").json() == {"status": "ok"}


def test_error_envelope_is_consistent(client):
    response = client.get("/api/v1/sites/does-not-exist")
    assert response.status_code == 401
    body = response.json()
    assert set(body) == {"error", "request_id"}
    assert set(body["error"]) >= {"code", "message"}
    assert response.headers["X-Request-Id"]


def test_security_headers_are_present(client):
    response = client.get("/api/v1/health")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"


def test_data_persists_across_application_restarts(owner, with_data, demo_workspace):
    """A new app instance over the same database must see the same data."""
    from fastapi.testclient import TestClient

    from rankseo.app import create_app

    before = owner.get(f"/api/v1/sites/{with_data}/opportunities").json()["meta"]["total"]
    with TestClient(create_app(), base_url="http://testserver") as fresh:
        fresh.cookies.set("rankseo_session", owner.session_token)
        after = fresh.get(f"/api/v1/sites/{with_data}/opportunities").json()["meta"]["total"]
    assert after == before > 0
