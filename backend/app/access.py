"""Workspace member administration and one-time account activation."""
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from .accounts import passwords
from .models import memberships, organizations, sessions, users, workspace_access_events, workspace_invitations

Role = Literal["admin", "analyst", "reviewer", "viewer"]
INVITE_LIFETIME = timedelta(hours=24)
EMAIL = re.compile(r"[^@\s\x00-\x1f]+@[^@\s\x00-\x1f.]+(?:\.[^@\s\x00-\x1f.]+)+")


def lock_admin(db, current):
    org = current["organization_id"]
    # Serialize workspace role and invitation changes without blocking FK key-share locks.
    db.execute(select(organizations.c.id).where(organizations.c.id == org).with_for_update(key_share=True))
    role = db.scalar(select(memberships.c.role).where(
        memberships.c.organization_id == org, memberships.c.user_id == current["user_id"],
    ))
    if role != "admin":
        raise HTTPException(403, "Only a workspace admin can manage access.")
    return org


def record(db, org, actor_id, email, action, role, request_id, previous=None):
    db.execute(workspace_access_events.insert().values(
        organization_id=org, actor_id=actor_id, subject_email=email, action=action,
        role=role, previous_role=previous, request_id=request_id,
    ))


def list_members(db, org, offset, query):
    statement = select(users.c.id, users.c.email, memberships.c.role).select_from(users.join(memberships)).where(
        memberships.c.organization_id == org,
    )
    if query:
        statement = statement.where(users.c.email.icontains(query, autoescape=True))
    rows = db.execute(statement.order_by(users.c.email, users.c.id).offset(offset).limit(51)).mappings().all()
    return {"items": [dict(row) for row in rows[:50]], "has_more": len(rows) > 50}


def invite(db, current, email, role, request_id):
    email = email.strip().lower()
    if email.endswith("@personal.documind.invalid"):
        raise HTTPException(422, "Enter a team member’s email address.")
    if EMAIL.fullmatch(email) is None:
        raise HTTPException(422, "Enter a valid email address.")
    org = lock_admin(db, current)
    if db.scalar(select(users.c.id).where(
        or_(users.c.email == email, func.lower(users.c.login_email) == email),
    )):
        raise HTTPException(409, "This email already belongs to a workspace member.")
    invitations = workspace_invitations
    db.execute(invitations.update().where(
        invitations.c.organization_id == org, invitations.c.email == email,
        invitations.c.accepted_at.is_(None), invitations.c.revoked_at.is_(None),
    ).values(revoked_at=func.now()))
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + INVITE_LIFETIME
    identifier = db.scalar(invitations.insert().values(
        organization_id=org, created_by=current["user_id"], email=email, role=role,
        token_hash=hashlib.sha256(token.encode()).hexdigest(), expires_at=expires,
    ).returning(invitations.c.id))
    record(db, org, current["user_id"], email, "member_invited", role, request_id)
    return {"id": identifier, "token": token, "expires_at": expires}


def accept(db, token, password, request_id):
    unavailable = "This invitation is invalid, expired, or already used."
    if not token.isascii():
        raise HTTPException(400, unavailable)
    digest = hashlib.sha256(token.encode()).hexdigest()
    invitations = workspace_invitations
    active = and_(invitations.c.token_hash == digest, invitations.c.expires_at > func.now(),
                  invitations.c.accepted_at.is_(None), invitations.c.revoked_at.is_(None))
    target_org = db.scalar(select(invitations.c.organization_id).where(active))
    if target_org is None:
        raise HTTPException(400, unavailable)
    db.execute(select(organizations.c.id).where(organizations.c.id == target_org).with_for_update(key_share=True))
    invite_row = db.execute(invitations.select().where(active).with_for_update()).mappings().first()
    if invite_row is None:
        raise HTTPException(400, unavailable)
    email, org, role = invite_row["email"], invite_row["organization_id"], invite_row["role"]
    issuer_role = db.scalar(select(memberships.c.role).where(
        memberships.c.organization_id == org, memberships.c.user_id == invite_row["created_by"],
    ))
    if issuer_role != "admin":
        raise HTTPException(400, unavailable)
    if db.scalar(select(users.c.id).where(func.lower(users.c.login_email) == email)):
        raise HTTPException(400, unavailable)
    identifier = db.scalar(insert(users).values(
        email=email, login_email=email, password_hash=passwords.hash(password),
    ).on_conflict_do_nothing(index_elements=[users.c.email]).returning(users.c.id))
    if identifier is None:
        raise HTTPException(400, unavailable)
    db.execute(memberships.insert().values(organization_id=org, user_id=identifier, role=role))
    db.execute(invitations.update().where(invitations.c.id == invite_row["id"]).values(accepted_at=func.now()))
    record(db, org, identifier, email, "member_joined", role, request_id)
    return {"email": email}


def list_invitations(db, org):
    invitations = workspace_invitations
    return [dict(row) for row in db.execute(select(
        invitations.c.id, invitations.c.email, invitations.c.role, invitations.c.expires_at,
    ).where(
        invitations.c.organization_id == org, invitations.c.expires_at > func.now(),
        invitations.c.accepted_at.is_(None), invitations.c.revoked_at.is_(None),
    ).order_by(invitations.c.id.desc()).limit(50)).mappings()]


def revoke_invitation(db, current, identifier, request_id):
    org = lock_admin(db, current)
    invitations = workspace_invitations
    row = db.execute(invitations.update().where(
        invitations.c.id == identifier, invitations.c.organization_id == org,
        invitations.c.accepted_at.is_(None), invitations.c.revoked_at.is_(None),
    ).values(revoked_at=func.now()).returning(invitations.c.email, invitations.c.role)).first()
    if row is None:
        raise HTTPException(404, "Active invitation not found.")
    record(db, org, current["user_id"], row.email, "invitation_revoked", row.role, request_id)


def update_role(db, current, identifier, role, request_id):
    org = lock_admin(db, current)
    scoped = and_(memberships.c.organization_id == org, memberships.c.user_id == identifier)
    account = db.execute(select(users.c.id, users.c.email, memberships.c.role)
                         .select_from(users.join(memberships)).where(scoped)).mappings().first()
    if account is None:
        raise HTTPException(404, "Workspace member not found.")
    previous = account["role"]
    if role == previous:
        return dict(account)
    if previous == "admin" and db.scalar(select(func.count()).select_from(memberships).where(
        memberships.c.organization_id == org, memberships.c.role == "admin",
    )) <= 1:
        raise HTTPException(409, "This workspace must keep at least one admin.")
    db.execute(memberships.update().where(scoped).values(role=role))
    if previous == "admin":
        invitations = workspace_invitations
        db.execute(invitations.update().where(
            invitations.c.organization_id == org, invitations.c.created_by == identifier,
            invitations.c.accepted_at.is_(None), invitations.c.revoked_at.is_(None),
        ).values(revoked_at=func.now()))
    db.execute(sessions.delete().where(sessions.c.organization_id == org, sessions.c.user_id == identifier))
    record(db, org, current["user_id"], account["email"], "role_changed", role, request_id, previous)
    return {**account, "role": role}


def list_access_events(db, org):
    return [dict(row) for row in db.execute(
        select(workspace_access_events.c.id, workspace_access_events.c.subject_email,
               workspace_access_events.c.action, workspace_access_events.c.previous_role,
               workspace_access_events.c.role, workspace_access_events.c.created_at,
               users.c.email.label("actor_email"))
        .select_from(workspace_access_events.join(users, users.c.id == workspace_access_events.c.actor_id))
        .where(workspace_access_events.c.organization_id == org)
        .order_by(workspace_access_events.c.id.desc()).limit(30)
    ).mappings()]
