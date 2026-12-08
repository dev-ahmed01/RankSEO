"""FastAPI application factory."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, tasks  # noqa: F401 - importing tasks registers job handlers
from .api import (
    admin,
    aeo,
    agency,
    auth,
    billing,
    competitive,
    content,
    crawls,
    experiments,
    geographic,
    integrations,
    intelligence,
    optimisation,
    privacy,
    publishing,
    revenue,
    search,
    sites,
    system,
    technical,
    workspaces,
)
from .config import get_settings

log = logging.getLogger(__name__)

DESCRIPTION = """
RankSEO API — evidence-driven organic growth intelligence.

Every analytics response carries a `provenance` block naming its source
(`gsc_api`, `gsc_csv` or `fixture`), its grain, the period covered and the
caveats that apply. Search Console impressions are observed site impressions,
never total Google search volume.
""".strip()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    log.info("RankSEO API %s starting in %s mode", __version__, settings.env)
    yield
    log.info("RankSEO API shutting down")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="RankSEO API",
        version=__version__,
        description=DESCRIPTION,
        docs_url="/api/docs" if not settings.is_production else None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    if settings.trusted_hosts and "*" not in settings.trusted_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token", "Accept"],
        expose_headers=["X-Request-Id", "X-RankSEO-Grain", "X-RankSEO-Source"],
        max_age=600,
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        if settings.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        request_id = getattr(request.state, "request_id", None)
        detail = exc.detail
        if isinstance(detail, dict) and "error" in detail:
            payload = {**detail, "request_id": request_id}
        else:
            payload = {
                "error": {"code": _default_code(exc.status_code), "message": str(detail)},
                "request_id": request_id,
            }
        return JSONResponse(status_code=exc.status_code, content=payload, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        first = (exc.errors() or [{}])[0]
        location = ".".join(str(part) for part in (first.get("loc") or [])[1:]) or None
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "error": {
                    "code": "validation_error",
                    "message": first.get("msg", "The request was not valid."),
                    "field": location,
                },
                "request_id": getattr(request.state, "request_id", None),
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        request_id = getattr(request.state, "request_id", None)
        log.exception("unhandled error on %s %s (request %s)", request.method, request.url.path, request_id)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "Something went wrong. The incident reference is in request_id.",
                },
                "request_id": request_id,
            },
        )

    prefix = settings.api_prefix
    app.include_router(system.router, prefix=prefix)
    app.include_router(auth.router, prefix=prefix)
    app.include_router(workspaces.router, prefix=prefix)
    app.include_router(sites.router, prefix=prefix)
    app.include_router(crawls.router, prefix=prefix)
    app.include_router(search.router, prefix=prefix)
    app.include_router(integrations.router, prefix=prefix)
    app.include_router(intelligence.router, prefix=prefix)
    app.include_router(optimisation.router, prefix=prefix)
    app.include_router(publishing.router, prefix=prefix)
    app.include_router(experiments.router, prefix=prefix)
    app.include_router(technical.router, prefix=prefix)
    app.include_router(content.router, prefix=prefix)
    app.include_router(competitive.router, prefix=prefix)
    app.include_router(geographic.router, prefix=prefix)
    app.include_router(aeo.router, prefix=prefix)
    app.include_router(revenue.router, prefix=prefix)
    app.include_router(agency.router, prefix=prefix)
    app.include_router(billing.router, prefix=prefix)
    app.include_router(privacy.router, prefix=prefix)
    app.include_router(admin.router, prefix=prefix)

    @app.get("/", include_in_schema=False)
    def root() -> dict[str, str]:
        return {
            "name": "RankSEO API",
            "version": __version__,
            "docs": "/api/docs" if not settings.is_production else "disabled in production",
            "health": f"{prefix}/health",
        }

    return app


def _default_code(status_code: int) -> str:
    return {
        400: "bad_request",
        401: "not_authenticated",
        403: "forbidden",
        404: "not_found",
        409: "conflict",
        413: "payload_too_large",
        422: "validation_error",
        429: "rate_limited",
        500: "internal_error",
        502: "upstream_error",
        503: "service_unavailable",
    }.get(status_code, "error")


app = create_app()
