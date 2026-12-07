"""Authentication: server-side sessions, Argon2id passwords, CSRF, rate limits."""

from __future__ import annotations

import logging
import re
from datetime import timedelta

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import delete, func, select

from ..audit import record_audit
from ..config import get_settings
from ..db import utcnow
from ..deps import (
    CsrfPrincipalDep,
    PrincipalDep,
    SessionDep,
    api_error,
    memberships_for,
)
from ..models import (
    ROLE_OWNER,
    LoginAttempt,
    Membership,
    User,
    UserSession,
    Workspace,
)
from ..schemas import (
    ChangePasswordRequest,
    LoginRequest,
    RegisterOwnerRequest,
    SessionOut,
    UserOut,
    WorkspaceOut,
)
from ..security import (
    PasswordPolicyError,
    generate_token,
    hash_ip,
    hash_password,
    hash_token,
    needs_rehash,
    session_expiry,
    verify_password,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]{2,}$")


def normalise_email(raw: str) -> str:
    return (raw or "").strip().casefold()


def slugify(value: str, suffix: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (value or "").casefold()).strip("-")[:48] or "workspace"
    return f"{base}-{suffix}"


def _client_ip(request: Request) -> str | None:
    # X-Forwarded-For is only honoured when a trusted proxy terminates TLS; the
    # deployment docs require the reverse proxy to set it.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:60]
    return request.client.host if request.client else None


def _rate_limit_key(request: Request, email: str) -> str:
    return f"{hash_ip(_client_ip(request)) or 'noip'}::{email}"[:200]


def _check_rate_limit(db: SessionDep, request: Request, email: str) -> None:
    settings = get_settings()
    window_start = utcnow() - timedelta(seconds=settings.login_window_seconds)
    key = _rate_limit_key(request, email)
    failures = db.execute(
        select(func.count(LoginAttempt.id)).where(
            LoginAttempt.attempt_key == key,
            LoginAttempt.attempted_at >= window_start,
            LoginAttempt.succeeded.is_(False),
        )
    ).scalar_one()
    if failures >= settings.login_max_attempts:
        raise api_error(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too_many_attempts",
            "Too many failed sign-in attempts. Wait a few minutes and try again.",
        )


def _record_attempt(db: SessionDep, request: Request, email: str, succeeded: bool) -> None:
    db.add(
        LoginAttempt(
            attempt_key=_rate_limit_key(request, email),
            email_normalised=email,
            succeeded=succeeded,
        )
    )
    # Opportunistic cleanup keeps the table small without a scheduled job.
    cutoff = utcnow() - timedelta(days=2)
    db.execute(delete(LoginAttempt).where(LoginAttempt.attempted_at < cutoff))


def _set_session_cookies(response: Response, token: str, csrf_token: str, expires_at) -> None:
    settings = get_settings()
    max_age = int((expires_at - utcnow()).total_seconds())
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=max_age,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
        domain=settings.cookie_domain,
    )
    # Readable by the SPA so it can echo it back in X-CSRF-Token (double submit).
    response.set_cookie(
        settings.csrf_cookie_name,
        csrf_token,
        max_age=max_age,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
        domain=settings.cookie_domain,
    )


def _clear_session_cookies(response: Response) -> None:
    settings = get_settings()
    for name in (settings.session_cookie_name, settings.csrf_cookie_name):
        response.delete_cookie(name, path="/", domain=settings.cookie_domain)


def create_session(db: SessionDep, user: User, request: Request) -> tuple[UserSession, str, str]:
    token = generate_token()
    csrf_token = generate_token(24)
    expires_at = session_expiry()
    record = UserSession(
        user_id=user.id,
        token_hash=hash_token(token),
        csrf_token_hash=hash_token(csrf_token),
        expires_at=expires_at,
        user_agent=(request.headers.get("user-agent") or "")[:300] or None,
        ip_hash=hash_ip(_client_ip(request)),
    )
    db.add(record)
    db.flush()
    return record, token, csrf_token


def _session_payload(db: SessionDep, user: User, record: UserSession, csrf_token: str) -> SessionOut:
    workspaces = [
        WorkspaceOut(
            id=workspace.id,
            name=workspace.name,
            slug=workspace.slug,
            kind=workspace.kind,
            created_at=workspace.created_at,
            role=role,
            site_count=count,
        )
        for workspace, role, count in memberships_for(db, user)
    ]
    return SessionOut(
        user=UserOut.model_validate(user),
        workspaces=workspaces,
        csrf_token=csrf_token,
        expires_at=record.expires_at,
    )


@router.post("/register-owner", status_code=status.HTTP_201_CREATED, response_model=SessionOut)
def register_owner(
    payload: RegisterOwnerRequest, request: Request, response: Response, db: SessionDep
) -> SessionOut:
    """Create the first owner. Disabled once any user exists; no shared default password."""
    existing_users = db.execute(select(func.count(User.id))).scalar_one()
    if existing_users > 0:
        raise api_error(
            status.HTTP_409_CONFLICT,
            "bootstrap_closed",
            "An account already exists. Ask an owner to invite you instead.",
        )
    email = normalise_email(payload.email)
    if not EMAIL_RE.match(email):
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid_email", "Enter a valid email address.", field="email"
        )
    try:
        password_hash = hash_password(payload.password)
    except PasswordPolicyError as exc:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "weak_password", str(exc), field="password"
        ) from exc

    user = User(
        email=payload.email.strip(),
        email_normalised=email,
        full_name=(payload.full_name or "").strip() or None,
        password_hash=password_hash,
        is_platform_admin=True,
    )
    db.add(user)
    db.flush()
    workspace = Workspace(
        name=payload.workspace_name.strip(),
        slug=slugify(payload.workspace_name, generate_token(4)[:6].lower()),
        kind="live",
        created_by_id=user.id,
    )
    db.add(workspace)
    db.flush()
    db.add(Membership(workspace_id=workspace.id, user_id=user.id, role=ROLE_OWNER))
    record, token, csrf_token = create_session(db, user, request)
    user.last_login_at = utcnow()
    record_audit(
        db,
        workspace_id=workspace.id,
        action="auth.owner_registered",
        actor=user,
        target_type="user",
        target_id=user.id,
        summary=f"First owner {user.email} registered workspace {workspace.name}",
        ip_hash=hash_ip(_client_ip(request)),
    )
    db.commit()
    _set_session_cookies(response, token, csrf_token, record.expires_at)
    return _session_payload(db, user, record, csrf_token)


@router.get("/bootstrap-state")
def bootstrap_state(db: SessionDep) -> dict[str, bool]:
    """Lets the UI decide between the first-owner form and the sign-in form."""
    count = db.execute(select(func.count(User.id))).scalar_one()
    return {"needs_first_owner": count == 0}


@router.post("/login", response_model=SessionOut)
def login(payload: LoginRequest, request: Request, response: Response, db: SessionDep) -> SessionOut:
    email = normalise_email(payload.email)
    _check_rate_limit(db, request, email)
    user = db.execute(select(User).where(User.email_normalised == email)).scalar_one_or_none()
    # Always run a verification to keep the timing of unknown-user and
    # wrong-password responses comparable.
    reference_hash = user.password_hash if user else (
        "$argon2id$v=19$m=19456,t=2,p=1$c2FsdHNhbHRzYWx0c2E$"
        "0000000000000000000000000000000000000000000"
    )
    password_ok = verify_password(payload.password, reference_hash)
    if user is None or not password_ok or not user.is_active:
        _record_attempt(db, request, email, succeeded=False)
        record_audit(
            db,
            action="auth.login_failed",
            actor_email=email,
            summary="Failed sign-in attempt",
            ip_hash=hash_ip(_client_ip(request)),
        )
        db.commit()
        raise api_error(
            status.HTTP_401_UNAUTHORIZED, "invalid_credentials", "Email or password is incorrect."
        )

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(payload.password)
    record, token, csrf_token = create_session(db, user, request)
    user.last_login_at = utcnow()
    _record_attempt(db, request, email, succeeded=True)
    record_audit(
        db,
        action="auth.login",
        actor=user,
        summary=f"{user.email} signed in",
        ip_hash=hash_ip(_client_ip(request)),
    )
    db.commit()
    _set_session_cookies(response, token, csrf_token, record.expires_at)
    return _session_payload(db, user, record, csrf_token)


@router.get("/session", response_model=SessionOut)
def current_session(principal: PrincipalDep, db: SessionDep) -> SessionOut:
    """Return the signed-in user plus a fresh CSRF token for this session."""
    csrf_token = generate_token(24)
    principal.session.csrf_token_hash = hash_token(csrf_token)
    db.commit()
    return _session_payload(db, principal.user, principal.session, csrf_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(principal: CsrfPrincipalDep, response: Response, db: SessionDep) -> Response:
    principal.session.revoked_at = utcnow()
    record_audit(db, action="auth.logout", actor=principal.user, summary="Signed out")
    db.commit()
    _clear_session_cookies(response)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all_sessions(principal: CsrfPrincipalDep, response: Response, db: SessionDep) -> Response:
    """Revoke every session for this user (used after a password change)."""
    now = utcnow()
    for record in db.execute(
        select(UserSession).where(
            UserSession.user_id == principal.user.id, UserSession.revoked_at.is_(None)
        )
    ).scalars():
        record.revoked_at = now
    record_audit(
        db, action="auth.sessions_revoked", actor=principal.user, summary="All sessions revoked"
    )
    db.commit()
    _clear_session_cookies(response)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    payload: ChangePasswordRequest, principal: CsrfPrincipalDep, response: Response, db: SessionDep
) -> Response:
    if not verify_password(payload.current_password, principal.user.password_hash):
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            "invalid_credentials",
            "Your current password is incorrect.",
            field="current_password",
        )
    try:
        principal.user.password_hash = hash_password(payload.new_password)
    except PasswordPolicyError as exc:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "weak_password", str(exc), field="new_password"
        ) from exc
    principal.user.password_changed_at = utcnow()
    now = utcnow()
    for record in db.execute(
        select(UserSession).where(
            UserSession.user_id == principal.user.id, UserSession.revoked_at.is_(None)
        )
    ).scalars():
        record.revoked_at = now
    record_audit(
        db,
        action="auth.password_changed",
        actor=principal.user,
        summary="Password changed; all sessions revoked",
    )
    db.commit()
    _clear_session_cookies(response)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
