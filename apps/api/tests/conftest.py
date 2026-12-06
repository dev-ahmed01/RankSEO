"""Shared test fixtures.

Each test module gets its own SQLite database file, created from the Alembic
migrations (not ``create_all``), so the migrations are exercised by every run.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("RANKSEO_ENV", "test")
os.environ.setdefault("RANKSEO_SECRET_KEY", "test-secret-key-for-rankseo-unit-tests-0123456789")
os.environ.setdefault("RANKSEO_LOG_LEVEL", "WARNING")


@pytest.fixture(scope="module")
def db_path(tmp_path_factory, request) -> Path:
    name = request.module.__name__.replace(".", "_")
    return tmp_path_factory.mktemp("rankseo") / f"{name}.db"


@pytest.fixture(scope="module")
def database(db_path: Path) -> Iterator[Path]:
    """Build a fresh database for the module by running the real migrations."""
    from alembic.config import Config

    from alembic import command
    from rankseo.config import get_settings
    from rankseo.db import reset_engine

    os.environ["RANKSEO_DATABASE_URL"] = f"sqlite+pysqlite:///{db_path.as_posix()}"
    get_settings.cache_clear()
    reset_engine()

    api_root = Path(__file__).resolve().parents[1]
    config = Config(str(api_root / "alembic.ini"))
    config.set_main_option("script_location", str(api_root / "alembic"))
    command.upgrade(config, "head")
    yield db_path
    reset_engine()


@pytest.fixture()
def clean_db(database) -> Iterator[Path]:
    """Empty every table before each test.

    The schema is migrated once per module (so migrations are always exercised)
    and the rows are cleared per test, which keeps each test independent without
    paying for a migration run every time.
    """
    from sqlalchemy import delete

    from rankseo.db import Base, get_session_factory

    db = get_session_factory()()
    try:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(delete(table))
        db.commit()
    finally:
        db.close()
    yield database


@pytest.fixture()
def session(clean_db) -> Iterator:
    from rankseo.db import get_session_factory

    db = get_session_factory()()
    try:
        yield db
        db.commit()
    finally:
        db.close()


@pytest.fixture()
def client(clean_db) -> Iterator:
    from fastapi.testclient import TestClient

    from rankseo.app import create_app

    with TestClient(create_app(), base_url="http://testserver") as test_client:
        yield test_client


OWNER_PASSWORD = "OwnerPass!2026x"
EDITOR_PASSWORD = "EditorPass!2026x"
VIEWER_PASSWORD = "ViewerPass!2026x"


SESSION_COOKIE = "rankseo_session"


class ApiUser:
    """A signed-in API client.

    Each user keeps its own session token and CSRF token and sends them
    explicitly per request, so several users can share one TestClient without
    their cookie jars colliding.
    """

    def __init__(self, client, email: str, password: str) -> None:
        self.client = client
        self.email = email
        self.password = password
        self.csrf: str | None = None
        self.session_token: str | None = None

    def adopt(self, response) -> ApiUser:
        """Take the session created by ``response`` (login or register)."""
        assert response.status_code in (200, 201), response.text
        self.csrf = response.json()["csrf_token"]
        token = response.cookies.get(SESSION_COOKIE)
        assert token, f"no {SESSION_COOKIE} cookie in the response"
        self.session_token = token
        return self

    def login(self) -> ApiUser:
        self.client.cookies.clear()
        return self.adopt(
            self.client.post(
                "/api/v1/auth/login", json={"email": self.email, "password": self.password}
            )
        )

    def _request(self, method: str, url: str, *, with_csrf: bool, **kwargs):
        self.client.cookies.clear()
        headers = dict(kwargs.pop("headers", None) or {})
        if with_csrf and "X-CSRF-Token" not in headers:
            headers["X-CSRF-Token"] = self.csrf or ""
        cookies = {SESSION_COOKIE: self.session_token} if self.session_token else {}
        cookies.update(kwargs.pop("cookies", None) or {})
        return self.client.request(method, url, headers=headers, cookies=cookies, **kwargs)

    def get(self, url: str, **kwargs):
        return self._request("GET", url, with_csrf=False, **kwargs)

    def post(self, url: str, **kwargs):
        return self._request("POST", url, with_csrf=True, **kwargs)

    def patch(self, url: str, **kwargs):
        return self._request("PATCH", url, with_csrf=True, **kwargs)

    def put(self, url: str, **kwargs):
        return self._request("PUT", url, with_csrf=True, **kwargs)

    def delete(self, url: str, **kwargs):
        return self._request("DELETE", url, with_csrf=True, **kwargs)

    def raw_post(self, url: str, **kwargs):
        """POST without the CSRF header, to assert the protection fires."""
        return self._request("POST", url, with_csrf=False, **kwargs)


@pytest.fixture()
def owner(client) -> ApiUser:
    """Register the first owner (bootstrap) and return a signed-in client."""
    response = client.post(
        "/api/v1/auth/register-owner",
        json={
            "email": "owner@example.test",
            "password": OWNER_PASSWORD,
            "full_name": "Primary Owner",
            "workspace_name": "Tenant A",
        },
    )
    assert response.status_code == 201, response.text
    client.cookies.clear()
    return ApiUser(client, "owner@example.test", OWNER_PASSWORD).adopt(response)


@pytest.fixture()
def workspace_a(owner) -> str:
    return owner.get("/api/v1/workspaces").json()[0]["id"]


def make_member(owner: ApiUser, workspace_id: str, email: str, role: str, password: str) -> ApiUser:
    response = owner.post(
        f"/api/v1/workspaces/{workspace_id}/members",
        json={"email": email, "role": role, "initial_password": password},
    )
    assert response.status_code == 201, response.text
    return ApiUser(owner.client, email, password).login()


def register_site(user: ApiUser, workspace_id: str, **overrides) -> dict:
    payload = {
        "name": "Example Site",
        "url_prefix": "https://example.test/",
        "authorisation_confirmed": True,
    }
    payload.update(overrides)
    response = user.post(f"/api/v1/workspaces/{workspace_id}/sites", json=payload)
    assert response.status_code == 201, response.text
    return response.json()
