"""Site registration, verification and business profiles."""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, status
from sqlalchemy import func, select

from ..audit import record_audit
from ..billing.usage import UsageLimitExceeded, check_standing_limit
from ..crawl.urls import UrlError, build_url_prefix, origin_of, property_key_for
from ..db import utcnow
from ..deps import (
    PrincipalDep,
    SessionDep,
    SiteDep,
    SiteEditorDep,
    SiteOwnerDep,
    WorkspaceCsrfDep,
    WorkspaceDep,
    api_error,
)
from ..jobs import DuplicateJobError, enqueue
from ..models import (
    ROLE_EDITOR,
    BusinessProfile,
    CrawlRun,
    IntegrationConnection,
    Page,
    SearchPageQueryDaily,
    Site,
    VerificationChallenge,
)
from ..schemas import (
    BusinessProfileIn,
    BusinessProfileOut,
    CreateSiteRequest,
    SiteOut,
    UpdateSiteRequest,
    VerificationCheckOut,
    VerificationInstructionsOut,
    VerificationStartRequest,
)
from ..services import verification as verify_service
from ..tasks import JOB_SITE_VERIFY

router = APIRouter(tags=["sites"])

FIXTURE_HOSTS = {"fixture.rankseo.test", "demo-accommodation.rankseo.test", "demo-virtualoffice.rankseo.test"}


def _enrich(db: SessionDep, site: Site) -> SiteOut:
    page_count = db.execute(
        select(func.count(Page.id)).where(
            Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.is_active.is_(True)
        )
    ).scalar_one()
    last_crawl = db.execute(
        select(func.max(CrawlRun.finished_at)).where(
            CrawlRun.site_id == site.id, CrawlRun.workspace_id == site.workspace_id
        )
    ).scalar_one_or_none()
    has_search = db.execute(
        select(SearchPageQueryDaily.id)
        .where(
            SearchPageQueryDaily.site_id == site.id,
            SearchPageQueryDaily.workspace_id == site.workspace_id,
        )
        .limit(1)
    ).first() is not None
    out = SiteOut.model_validate(site)
    out.page_count = int(page_count or 0)
    out.last_crawl_at = last_crawl
    out.has_search_data = has_search
    return out


@router.get("/workspaces/{workspace_id}/sites", response_model=list[SiteOut])
def list_sites(context: WorkspaceDep, db: SessionDep) -> list[SiteOut]:
    sites = db.execute(
        select(Site)
        .where(Site.workspace_id == context.id, Site.archived_at.is_(None))
        .order_by(Site.created_at.asc())
    ).scalars()
    return [_enrich(db, site) for site in sites]


@router.post(
    "/workspaces/{workspace_id}/sites", status_code=status.HTTP_201_CREATED, response_model=SiteOut
)
def create_site(payload: CreateSiteRequest, context: WorkspaceCsrfDep, db: SessionDep) -> SiteOut:
    context.require(ROLE_EDITOR)
    try:
        url_prefix = build_url_prefix(payload.url_prefix)
        origin = origin_of(url_prefix)
    except UrlError as exc:
        raise api_error(422, "invalid_url", str(exc), field="url_prefix") from exc

    from urllib.parse import urlsplit

    host = (urlsplit(url_prefix).hostname or "").lower()
    is_fixture = host in FIXTURE_HOSTS or host.endswith(".rankseo.test")
    if url_prefix.startswith("http://") and not is_fixture:
        raise api_error(
            422,
            "https_required",
            "Register the site over HTTPS. Plain HTTP is only allowed for the labelled test fixtures.",
            field="url_prefix",
        )
    if is_fixture and not context.is_demo:
        raise api_error(
            422,
            "fixture_requires_demo_workspace",
            "Fixture origins can only be registered in a demo workspace, so demo data never mixes "
            "with live analytics.",
            field="url_prefix",
        )

    property_key = property_key_for(url_prefix)
    existing = db.execute(
        select(Site).where(Site.workspace_id == context.id, Site.property_key == property_key)
    ).scalar_one_or_none()
    if existing is not None:
        raise api_error(409, "site_already_registered", "That URL prefix is already registered here.")

    current_sites = db.execute(select(func.count(Site.id)).where(Site.workspace_id == context.id)).scalar_one()
    try:
        check_standing_limit(db, context.id, "max_sites", current_sites)
    except UsageLimitExceeded as exc:
        raise api_error(
            402, "plan_limit_exceeded",
            f"This workspace's plan allows up to {exc.limit} site(s); it already has {exc.current}. Upgrade the plan to register another.",
            field="workspace_id",
        ) from exc

    site = Site(
        workspace_id=context.id,
        name=payload.name.strip(),
        origin=origin,
        url_prefix=url_prefix,
        property_kind=payload.property_kind,
        property_key=property_key,
        authorisation_confirmed=bool(payload.authorisation_confirmed),
        is_fixture_origin=is_fixture,
        gsc_property_id=(payload.gsc_property_id or "").strip() or None,
    )
    db.add(site)
    db.flush()
    record_audit(
        db,
        workspace_id=context.id,
        action="site.created",
        actor=context.principal.user,
        target_type="site",
        target_id=site.id,
        summary=f"Registered {site.url_prefix}",
        new_value={
            "url_prefix": site.url_prefix,
            "authorisation_confirmed": site.authorisation_confirmed,
            "is_fixture_origin": site.is_fixture_origin,
        },
    )
    db.commit()
    return _enrich(db, site)


@router.get("/sites/{site_id}", response_model=SiteOut)
def get_site(context: SiteDep, db: SessionDep) -> SiteOut:
    return _enrich(db, context.site)


@router.patch("/sites/{site_id}", response_model=SiteOut)
def update_site(payload: UpdateSiteRequest, context: SiteEditorDep, db: SessionDep) -> SiteOut:
    site = context.site
    changes: dict[str, object] = {}
    previous: dict[str, object] = {}
    if payload.name is not None and payload.name.strip() != site.name:
        previous["name"], site.name = site.name, payload.name.strip()
        changes["name"] = site.name
    if payload.gsc_property_id is not None:
        value = payload.gsc_property_id.strip() or None
        if value != site.gsc_property_id:
            previous["gsc_property_id"], site.gsc_property_id = site.gsc_property_id, value
            changes["gsc_property_id"] = value
    if payload.crawl_max_pages is not None and payload.crawl_max_pages != site.crawl_max_pages:
        previous["crawl_max_pages"], site.crawl_max_pages = site.crawl_max_pages, payload.crawl_max_pages
        changes["crawl_max_pages"] = payload.crawl_max_pages
    if (
        payload.crawl_requests_per_second is not None
        and payload.crawl_requests_per_second != site.crawl_requests_per_second
    ):
        previous["crawl_requests_per_second"] = site.crawl_requests_per_second
        site.crawl_requests_per_second = payload.crawl_requests_per_second
        changes["crawl_requests_per_second"] = payload.crawl_requests_per_second
    if payload.authorisation_confirmed is not None:
        # Only an owner may assert authorisation to analyse a website.
        context.workspace.require("owner")
        if payload.authorisation_confirmed != site.authorisation_confirmed:
            previous["authorisation_confirmed"] = site.authorisation_confirmed
            site.authorisation_confirmed = payload.authorisation_confirmed
            changes["authorisation_confirmed"] = payload.authorisation_confirmed

    if changes:
        record_audit(
            db,
            workspace_id=site.workspace_id,
            action="site.updated",
            actor=context.workspace.principal.user,
            target_type="site",
            target_id=site.id,
            summary=f"Updated {', '.join(sorted(changes))}",
            previous_value=previous,
            new_value=changes,
        )
    db.commit()
    return _enrich(db, site)


@router.delete("/sites/{site_id}", status_code=status.HTTP_204_NO_CONTENT)
def archive_site(context: SiteOwnerDep, db: SessionDep) -> None:
    context.site.archived_at = utcnow()
    record_audit(
        db,
        workspace_id=context.workspace_id,
        action="site.archived",
        actor=context.workspace.principal.user,
        target_type="site",
        target_id=context.id,
        summary=f"Archived {context.site.url_prefix}",
    )
    db.commit()


# ------------------------------------------------------------- verification
@router.get("/sites/{site_id}/verify", response_model=list[VerificationInstructionsOut])
def verification_status(context: SiteDep, db: SessionDep) -> list[VerificationInstructionsOut]:
    challenges = db.execute(
        select(VerificationChallenge)
        .where(
            VerificationChallenge.site_id == context.id,
            VerificationChallenge.workspace_id == context.workspace_id,
        )
        .order_by(VerificationChallenge.created_at.desc())
        .limit(10)
    ).scalars()
    out: list[VerificationInstructionsOut] = []
    for challenge in challenges:
        instructions = verify_service.instructions_for(context.site, challenge)
        out.append(
            VerificationInstructionsOut(
                **asdict(instructions), status=challenge.status, last_error=challenge.last_error
            )
        )
    return out


@router.post(
    "/sites/{site_id}/verify", status_code=status.HTTP_201_CREATED, response_model=VerificationInstructionsOut
)
def start_verification(
    payload: VerificationStartRequest, context: SiteEditorDep, db: SessionDep
) -> VerificationInstructionsOut:
    if payload.authorisation_confirmed:
        context.workspace.require("owner")
        context.site.authorisation_confirmed = True
    try:
        challenge = verify_service.issue_challenge(db, context.site, payload.method)
    except verify_service.VerificationError as exc:
        raise api_error(422, "invalid_method", str(exc), field="method") from exc
    record_audit(
        db,
        workspace_id=context.workspace_id,
        action="site.verification_started",
        actor=context.workspace.principal.user,
        target_type="site",
        target_id=context.id,
        summary=f"Started {payload.method} verification",
        metadata={"method": payload.method},
    )
    db.commit()
    instructions = verify_service.instructions_for(context.site, challenge)
    return VerificationInstructionsOut(
        **asdict(instructions), status=challenge.status, last_error=challenge.last_error
    )


@router.post("/sites/{site_id}/verify/check", response_model=VerificationCheckOut)
def check_verification(context: SiteEditorDep, db: SessionDep, method: str | None = None) -> VerificationCheckOut:
    """Run the verification check now (in a background job, so it cannot block the API)."""
    stmt = select(VerificationChallenge).where(
        VerificationChallenge.site_id == context.id,
        VerificationChallenge.workspace_id == context.workspace_id,
        VerificationChallenge.status == "pending",
    )
    if method:
        stmt = stmt.where(VerificationChallenge.method == method)
    challenge = db.execute(stmt.order_by(VerificationChallenge.created_at.desc())).scalars().first()
    if challenge is None:
        raise api_error(
            409, "no_pending_challenge", "Start verification first.", hint="POST /sites/{site_id}/verify"
        )
    if challenge.expires_at <= utcnow():
        challenge.status = "expired"
        db.commit()
        raise api_error(409, "challenge_expired", "That verification token expired. Start again.")

    if challenge.method == verify_service.METHOD_GOOGLE:
        # No outbound request needed: read the stored property list.
        connection = db.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.workspace_id == context.workspace_id,
                IntegrationConnection.provider == "google_search_console",
            )
        ).scalar_one_or_none()
        properties = list(connection.available_properties or []) if connection else []
        result = verify_service.check_google_property(
            context.site, challenge, available_properties=properties
        )
        verify_service.apply_result(db, context.site, challenge, result)
        record_audit(
            db,
            workspace_id=context.workspace_id,
            action="site.verification_checked",
            actor=context.workspace.principal.user,
            target_type="site",
            target_id=context.id,
            summary=f"Google property verification: {'passed' if result.verified else 'failed'}",
            metadata={"detail": result.detail},
        )
        db.commit()
        return VerificationCheckOut(verified=result.verified, method=result.method, detail=result.detail)

    try:
        job = enqueue(
            db,
            kind=JOB_SITE_VERIFY,
            workspace_id=context.workspace_id,
            site_id=context.id,
            payload={"challenge_id": challenge.id},
            idempotency_key=f"verify:{challenge.id}",
            created_by_id=context.workspace.principal.user.id,
        )
    except DuplicateJobError as exc:
        job = exc.existing
    db.commit()
    return VerificationCheckOut(
        verified=False,
        method=challenge.method,
        detail="Verification check queued. Poll the job for the result.",
        job_id=job.id,
    )


# ---------------------------------------------------------- business profile
@router.get("/sites/{site_id}/business-profile", response_model=BusinessProfileOut | None)
def get_business_profile(context: SiteDep, db: SessionDep) -> BusinessProfileOut | None:
    profile = db.execute(
        select(BusinessProfile).where(
            BusinessProfile.site_id == context.id, BusinessProfile.workspace_id == context.workspace_id
        )
    ).scalar_one_or_none()
    return BusinessProfileOut.model_validate(profile) if profile else None


@router.put("/sites/{site_id}/business-profile", response_model=BusinessProfileOut)
def upsert_business_profile(
    payload: BusinessProfileIn, context: SiteEditorDep, db: SessionDep
) -> BusinessProfileOut:
    profile = db.execute(
        select(BusinessProfile).where(
            BusinessProfile.site_id == context.id, BusinessProfile.workspace_id == context.workspace_id
        )
    ).scalar_one_or_none()
    created = profile is None
    previous = (
        {
            "served_cities": list(profile.served_cities),
            "excluded_locations": list(profile.excluded_locations),
            "served_services": list(profile.served_services),
            "excluded_services": list(profile.excluded_services),
        }
        if profile
        else None
    )
    if profile is None:
        profile = BusinessProfile(
            workspace_id=context.workspace_id, site_id=context.id, business_name=payload.business_name
        )
        db.add(profile)

    overlap = {s.strip().casefold() for s in payload.served_cities} & {
        s.strip().casefold() for s in payload.excluded_locations
    }
    if overlap:
        raise api_error(
            422,
            "contradictory_locations",
            f"These locations are both served and excluded: {', '.join(sorted(overlap))}.",
            field="excluded_locations",
        )
    service_overlap = {s.strip().casefold() for s in payload.served_services} & {
        s.strip().casefold() for s in payload.excluded_services
    }
    if service_overlap:
        raise api_error(
            422,
            "contradictory_services",
            f"These services are both served and excluded: {', '.join(sorted(service_overlap))}.",
            field="excluded_services",
        )

    for field_name, value in payload.model_dump().items():
        setattr(profile, field_name, value)
    db.flush()
    record_audit(
        db,
        workspace_id=context.workspace_id,
        action="business_profile.created" if created else "business_profile.updated",
        actor=context.workspace.principal.user,
        target_type="business_profile",
        target_id=profile.id,
        summary=f"{'Created' if created else 'Updated'} business profile for {context.site.name}",
        previous_value=previous,
        new_value={
            "served_cities": payload.served_cities,
            "excluded_locations": payload.excluded_locations,
            "served_services": payload.served_services,
            "excluded_services": payload.excluded_services,
        },
    )
    db.commit()
    return BusinessProfileOut.model_validate(profile)


@router.get("/sites", response_model=list[SiteOut])
def list_all_visible_sites(principal: PrincipalDep, db: SessionDep) -> list[SiteOut]:
    """Every site the caller can see, across their workspaces (for the switcher)."""
    from ..models import Membership

    sites = db.execute(
        select(Site)
        .join(Membership, Membership.workspace_id == Site.workspace_id)
        .where(Membership.user_id == principal.user.id, Site.archived_at.is_(None))
        .order_by(Site.created_at.asc())
    ).scalars()
    return [_enrich(db, site) for site in sites]


