"""Workspaces and memberships."""

from __future__ import annotations

from fastapi import APIRouter, status
from sqlalchemy import func, select

from ..audit import record_audit
from ..billing.usage import UsageLimitExceeded, check_standing_limit
from ..db import utcnow
from ..deps import (
    CsrfPrincipalDep,
    PrincipalDep,
    SessionDep,
    WorkspaceDep,
    WorkspaceOwnerDep,
    api_error,
    memberships_for,
)
from ..models import ROLE_OWNER, Membership, Site, User, UserSession, Workspace
from ..schemas import (
    CreateWorkspaceRequest,
    InviteMemberRequest,
    MembershipOut,
    UpdateMemberRequest,
    WorkspaceOut,
)
from ..security import PasswordPolicyError, generate_token, hash_password
from .auth import EMAIL_RE, normalise_email, slugify

router = APIRouter(tags=["workspaces"])


@router.get("/workspaces", response_model=list[WorkspaceOut])
def list_workspaces(principal: PrincipalDep, db: SessionDep) -> list[WorkspaceOut]:
    return [
        WorkspaceOut(
            id=workspace.id,
            name=workspace.name,
            slug=workspace.slug,
            kind=workspace.kind,
            created_at=workspace.created_at,
            role=role,
            site_count=count,
        )
        for workspace, role, count in memberships_for(db, principal.user)
    ]


@router.post("/workspaces", status_code=status.HTTP_201_CREATED, response_model=WorkspaceOut)
def create_workspace(
    payload: CreateWorkspaceRequest, principal: CsrfPrincipalDep, db: SessionDep
) -> WorkspaceOut:
    workspace = Workspace(
        name=payload.name.strip(),
        slug=slugify(payload.name, generate_token(4)[:6].lower()),
        kind=payload.kind,
        created_by_id=principal.user.id,
    )
    db.add(workspace)
    db.flush()
    db.add(Membership(workspace_id=workspace.id, user_id=principal.user.id, role=ROLE_OWNER))
    record_audit(
        db,
        workspace_id=workspace.id,
        action="workspace.created",
        actor=principal.user,
        target_type="workspace",
        target_id=workspace.id,
        summary=f"Created {payload.kind} workspace {workspace.name}",
    )
    db.commit()
    return WorkspaceOut(
        id=workspace.id,
        name=workspace.name,
        slug=workspace.slug,
        kind=workspace.kind,
        created_at=workspace.created_at,
        role=ROLE_OWNER,
        site_count=0,
    )


@router.get("/workspaces/{workspace_id}", response_model=WorkspaceOut)
def get_workspace(context: WorkspaceDep, db: SessionDep) -> WorkspaceOut:
    count = db.execute(
        select(func.count(Site.id)).where(
            Site.workspace_id == context.id, Site.archived_at.is_(None)
        )
    ).scalar_one()
    return WorkspaceOut(
        id=context.workspace.id,
        name=context.workspace.name,
        slug=context.workspace.slug,
        kind=context.workspace.kind,
        created_at=context.workspace.created_at,
        role=context.role,
        site_count=int(count),
    )


@router.get("/workspaces/{workspace_id}/members", response_model=list[MembershipOut])
def list_members(context: WorkspaceDep, db: SessionDep) -> list[MembershipOut]:
    rows = db.execute(
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .where(Membership.workspace_id == context.id)
        .order_by(Membership.role.asc(), User.email_normalised.asc())
    ).all()
    return [
        MembershipOut(
            id=membership.id,
            workspace_id=membership.workspace_id,
            user_id=membership.user_id,
            role=membership.role,
            created_at=membership.created_at,
            user_email=user.email,
            user_name=user.full_name,
        )
        for membership, user in rows
    ]


@router.post(
    "/workspaces/{workspace_id}/members",
    status_code=status.HTTP_201_CREATED,
    response_model=MembershipOut,
)
def invite_member(
    payload: InviteMemberRequest, context: WorkspaceOwnerDep, db: SessionDep
) -> MembershipOut:
    """Add a member. Only owners may do this.

    There is no email delivery in this batch, so the owner sets an initial
    password that the new member must change. A generated password is returned
    once and never stored in plaintext.
    """
    email = normalise_email(payload.email)
    if not EMAIL_RE.match(email):
        raise api_error(422, "invalid_email", "Enter a valid email address.", field="email")

    user = db.execute(select(User).where(User.email_normalised == email)).scalar_one_or_none()
    generated: str | None = None
    if user is None:
        raw_password = payload.initial_password or f"Rank-{generate_token(12)}!7"
        try:
            password_hash = hash_password(raw_password)
        except PasswordPolicyError as exc:
            raise api_error(422, "weak_password", str(exc), field="initial_password") from exc
        user = User(
            email=payload.email.strip(),
            email_normalised=email,
            full_name=(payload.full_name or "").strip() or None,
            password_hash=password_hash,
        )
        db.add(user)
        db.flush()
        generated = None if payload.initial_password else raw_password

    existing = db.execute(
        select(Membership).where(
            Membership.workspace_id == context.id, Membership.user_id == user.id
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise api_error(409, "already_a_member", "That person is already in this workspace.")

    current_members = db.execute(select(func.count(Membership.id)).where(Membership.workspace_id == context.id)).scalar_one()
    try:
        check_standing_limit(db, context.id, "max_team_members", current_members)
    except UsageLimitExceeded as exc:
        raise api_error(
            402, "plan_limit_exceeded",
            f"This workspace's plan allows up to {exc.limit} team member(s); it already has {exc.current}. Upgrade the plan to add another.",
        ) from exc

    membership = Membership(workspace_id=context.id, user_id=user.id, role=payload.role)
    db.add(membership)
    record_audit(
        db,
        workspace_id=context.id,
        action="membership.created",
        actor=context.principal.user,
        target_type="membership",
        target_id=user.id,
        summary=f"Added {user.email} as {payload.role}",
        new_value={"role": payload.role},
    )
    db.commit()
    result = MembershipOut(
        id=membership.id,
        workspace_id=membership.workspace_id,
        user_id=membership.user_id,
        role=membership.role,
        created_at=membership.created_at,
        user_email=user.email,
        user_name=user.full_name,
    )
    if generated:
        # Surfaced once in the response body only; never logged or persisted.
        result_dict = result.model_dump()
        result_dict["initial_password"] = generated
        return MembershipOut.model_validate(result_dict)
    return result


@router.patch("/workspaces/{workspace_id}/members/{membership_id}", response_model=MembershipOut)
def update_member(
    membership_id: str,
    payload: UpdateMemberRequest,
    context: WorkspaceOwnerDep,
    db: SessionDep,
) -> MembershipOut:
    membership = db.execute(
        select(Membership).where(
            Membership.id == membership_id, Membership.workspace_id == context.id
        )
    ).scalar_one_or_none()
    if membership is None:
        raise api_error(404, "membership_not_found", "Membership not found.")
    previous = membership.role
    if previous == ROLE_OWNER and payload.role != ROLE_OWNER:
        owners = db.execute(
            select(func.count(Membership.id)).where(
                Membership.workspace_id == context.id, Membership.role == ROLE_OWNER
            )
        ).scalar_one()
        if owners <= 1:
            raise api_error(
                409, "last_owner", "A workspace must keep at least one owner."
            )
    membership.role = payload.role
    user = db.get(User, membership.user_id)
    record_audit(
        db,
        workspace_id=context.id,
        action="membership.role_changed",
        actor=context.principal.user,
        target_type="membership",
        target_id=membership.id,
        summary=f"Changed {user.email if user else membership.user_id} from {previous} to {payload.role}",
        previous_value={"role": previous},
        new_value={"role": payload.role},
    )
    db.commit()
    return MembershipOut(
        id=membership.id,
        workspace_id=membership.workspace_id,
        user_id=membership.user_id,
        role=membership.role,
        created_at=membership.created_at,
        user_email=user.email if user else None,
        user_name=user.full_name if user else None,
    )


@router.delete(
    "/workspaces/{workspace_id}/members/{membership_id}", status_code=status.HTTP_204_NO_CONTENT
)
def remove_member(membership_id: str, context: WorkspaceOwnerDep, db: SessionDep) -> None:
    membership = db.execute(
        select(Membership).where(
            Membership.id == membership_id, Membership.workspace_id == context.id
        )
    ).scalar_one_or_none()
    if membership is None:
        raise api_error(404, "membership_not_found", "Membership not found.")
    if membership.role == ROLE_OWNER:
        owners = db.execute(
            select(func.count(Membership.id)).where(
                Membership.workspace_id == context.id, Membership.role == ROLE_OWNER
            )
        ).scalar_one()
        if owners <= 1:
            raise api_error(409, "last_owner", "A workspace must keep at least one owner.")
    user = db.get(User, membership.user_id)
    # Removing access revokes that user's live sessions for immediacy.
    now = utcnow()
    for record in db.execute(
        select(UserSession).where(
            UserSession.user_id == membership.user_id, UserSession.revoked_at.is_(None)
        )
    ).scalars():
        record.revoked_at = now
    db.delete(membership)
    record_audit(
        db,
        workspace_id=context.id,
        action="membership.removed",
        actor=context.principal.user,
        target_type="membership",
        target_id=membership_id,
        summary=f"Removed {user.email if user else membership.user_id} from the workspace",
        previous_value={"role": membership.role},
    )
    db.commit()
