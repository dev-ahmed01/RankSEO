"""Application configuration.

Production configuration fails closed: insecure defaults raise at startup when
``RANKSEO_ENV=production``.
"""

from __future__ import annotations

import secrets
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# A list field read from an environment variable is a comma-separated string,
# not JSON. NoDecode stops pydantic-settings trying to json.loads it first, so
# RANKSEO_ALLOWED_ORIGINS="https://a.example,https://b.example" works.
CsvList = Annotated[list[str], NoDecode]

INSECURE_PLACEHOLDERS = {
    "",
    "change-me",
    "changeme",
    "dev-secret",
    "development",
    "secret",
    "please-change",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RANKSEO_",
        env_file=(".env", "../../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- core ---
    env: Literal["development", "test", "production"] = "development"
    app_name: str = "RankSEO"
    api_prefix: str = "/api/v1"
    log_level: str = "INFO"

    # --- database ---
    database_url: str = "sqlite+pysqlite:///./rankseo.db"
    sql_echo: bool = False

    # --- security ---
    secret_key: str = "dev-secret"
    token_encryption_key: str = ""  # Fernet key (urlsafe base64, 32 bytes)
    session_ttl_hours: int = 12
    session_idle_timeout_minutes: int = 240
    cookie_secure: bool = False
    cookie_domain: str | None = None
    session_cookie_name: str = "rankseo_session"
    csrf_cookie_name: str = "rankseo_csrf"
    allowed_origins: CsvList = Field(default_factory=lambda: ["http://localhost:3000"])
    trusted_hosts: CsvList = Field(default_factory=lambda: ["*"])

    # --- rate limits ---
    login_max_attempts: int = 8
    login_window_seconds: int = 300
    login_lockout_seconds: int = 900

    # --- crawler ---
    crawl_user_agent: str = "RankSEOBot/0.1 (+https://rankseo.example/bot)"
    crawl_max_pages: int = 1000
    crawl_max_pages_cap: int = 20000
    crawl_requests_per_second: float = 2.0
    crawl_concurrency: int = 2
    crawl_max_depth: int = 6
    crawl_timeout_seconds: float = 15.0
    crawl_max_response_bytes: int = 3_000_000
    crawl_max_redirects: int = 5
    # Only ever relaxed by tests/fixtures; never read from user input.
    crawl_allow_private_hosts: bool = False
    crawl_allow_http: bool = False

    # --- google search console ---
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/api/v1/integrations/google/callback"
    google_oauth_authorize_url: str = "https://accounts.google.com/o/oauth2/v2/auth"
    google_oauth_token_url: str = "https://oauth2.googleapis.com/token"
    google_oauth_revoke_url: str = "https://oauth2.googleapis.com/revoke"
    gsc_api_base: str = "https://www.googleapis.com/webmasters/v3"
    gsc_scope: str = "https://www.googleapis.com/auth/webmasters.readonly"
    gsc_backfill_days: int = 90
    gsc_row_limit: int = 25000
    gsc_final_data_lag_days: int = 3
    gsc_reconcile_days: int = 7

    # --- google analytics 4 (Phase 10) ---
    # Reuses the same Google Cloud OAuth client as Search Console
    # (google_client_id/secret above) - GA4 is a separate, additional
    # scope grant with its own callback path and its own
    # IntegrationConnection row (provider="google_analytics"), not a
    # second Google Cloud project.
    ga4_redirect_uri: str = "http://localhost:8000/api/v1/integrations/ga4/callback"
    ga4_scope: str = "https://www.googleapis.com/auth/analytics.readonly"
    ga4_api_base: str = "https://analyticsdata.googleapis.com/v1beta"
    ga4_admin_api_base: str = "https://analyticsadmin.googleapis.com/v1beta"
    ga4_backfill_days: int = 90

    # --- shopify (Phase 11.5) ---
    shopify_client_id: str = ""
    shopify_client_secret: str = ""
    shopify_redirect_uri: str = "http://localhost:8000/api/v1/integrations/shopify/callback"

    # --- billing (Phase 12.2) ---
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    billing_success_url: str = "http://localhost:3000/settings/billing?status=success"
    billing_cancel_url: str = "http://localhost:3000/settings/billing?status=cancelled"

    # --- imports ---
    import_max_bytes: int = 25_000_000
    import_max_rows: int = 500_000

    # --- jobs ---
    worker_poll_seconds: float = 1.0
    worker_concurrency: int = 2
    job_max_attempts: int = 3
    job_heartbeat_seconds: int = 30
    job_stale_seconds: int = 900

    # --- scoring ---
    scoring_rule_version: str = "2026.01-v1"

    @field_validator("allowed_origins", "trusted_hosts", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @model_validator(mode="after")
    def _always_trust_the_internal_api_hostname(self) -> Settings:
        """"api" is the fixed, literal Docker Compose service name every
        one of this project's own compose files uses for the backend -
        web's same-origin proxy always calls http://api:8000/..., so
        Starlette's TrustedHostMiddleware always sees Host: api for that
        internal call, never the public domain. Confirmed by actually
        running the real production compose config end to end: every
        dashboard page load failed with "Invalid host header" until
        "api" was added to RANKSEO_TRUSTED_HOSTS. api itself is never
        directly internet-facing in any compose file here (no host port
        published), so trusting this one fixed, internal-network-only
        name does not widen what an external request can spoof - it
        just stops a single easy-to-miss operator step from silently
        breaking the entire frontend. A no-op when "*" is already
        allowed.
        """
        if self.trusted_hosts and "*" not in self.trusted_hosts and "api" not in self.trusted_hosts:
            self.trusted_hosts = [*self.trusted_hosts, "api"]
        return self

    @model_validator(mode="after")
    def _fail_closed_in_production(self) -> Settings:
        if self.env != "production":
            return self
        problems: list[str] = []
        if self.secret_key.strip().lower() in INSECURE_PLACEHOLDERS or len(self.secret_key) < 32:
            problems.append("RANKSEO_SECRET_KEY must be set to a random value of at least 32 characters")
        if not self.token_encryption_key:
            problems.append("RANKSEO_TOKEN_ENCRYPTION_KEY must be set (Fernet key) to store OAuth refresh tokens")
        if self.database_url.startswith("sqlite"):
            problems.append("RANKSEO_DATABASE_URL must point at PostgreSQL in production")
        if not self.cookie_secure:
            problems.append("RANKSEO_COOKIE_SECURE must be true in production")
        if "*" in self.trusted_hosts:
            problems.append("RANKSEO_TRUSTED_HOSTS must list explicit hosts in production")
        if any(origin.startswith("http://") for origin in self.allowed_origins):
            problems.append("RANKSEO_ALLOWED_ORIGINS must use https in production")
        if self.crawl_allow_private_hosts:
            problems.append("RANKSEO_CRAWL_ALLOW_PRIVATE_HOSTS must be false in production")
        if problems:
            raise ValueError("Insecure production configuration:\n- " + "\n- ".join(problems))
        return self

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def effective_token_key(self) -> str:
        """Fernet key, derived from the secret key outside production if unset."""
        if self.token_encryption_key:
            return self.token_encryption_key
        if self.is_production:  # pragma: no cover - guarded by validator
            raise RuntimeError("token encryption key missing")
        import base64
        import hashlib

        digest = hashlib.sha256(f"rankseo-token-key::{self.secret_key}".encode()).digest()
        return base64.urlsafe_b64encode(digest).decode()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def generate_secret(nbytes: int = 48) -> str:
    return secrets.token_urlsafe(nbytes)
