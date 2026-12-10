"""Metadata-only queries for the explicitly granted platform dashboard."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, or_, select

from .models import documents, field_corrections, jobs, users, versions

PERSONAL_DOMAIN = "@personal.documind.invalid"


def _account(email, login_email):
    username = email.removesuffix(PERSONAL_DOMAIN) if email.endswith(PERSONAL_DOMAIN) else email
    return {"account": username, "contact_email": login_email}


def summary(db):
    since = datetime.now(timezone.utc) - timedelta(days=30)
    registered_users = db.scalar(select(func.count()).select_from(users)) or 0
    registrations_30d = db.scalar(
        select(func.count()).select_from(users).where(users.c.created_at >= since)
    ) or 0
    users_without_registration_date = db.scalar(
        select(func.count()).select_from(users).where(users.c.created_at.is_(None))
    ) or 0
    uploads = db.scalar(select(func.count()).select_from(versions)) or 0
    corrections = db.scalar(select(func.count()).select_from(field_corrections)) or 0
    outcomes = dict(db.execute(
        select(jobs.c.status, func.count()).group_by(jobs.c.status)
    ).all())
    return {
        "registered_users": registered_users,
        "registrations_30d": registrations_30d,
        "users_without_registration_date": users_without_registration_date,
        "uploads": uploads,
        "corrections": corrections,
        "processing_outcomes": {
            status: outcomes.get(status, 0)
            for status in ("queued", "processing", "ready", "partial", "failed")
        },
    }


def users_page(db, *, offset, limit, query=None):
    statement = select(
        users.c.id, users.c.email, users.c.login_email, users.c.created_at,
    ).order_by(users.c.created_at.desc().nullslast(), users.c.id.desc())
    if query:
        search = query.strip()
        if search:
            statement = statement.where(or_(
                users.c.email.icontains(search, autoescape=True),
                users.c.login_email.icontains(search, autoescape=True),
            ))
    rows = db.execute(statement.offset(offset).limit(limit + 1)).mappings().all()
    page_rows = rows[:limit]
    user_ids = [row["id"] for row in page_rows]
    upload_stats = {}
    correction_stats = {}
    if user_ids:
        upload_stats = {
            row["user_id"]: row
            for row in db.execute(
                select(
                    versions.c.uploader_id.label("user_id"),
                    func.count(versions.c.id).label("uploads"),
                    func.count(case((jobs.c.status == "queued", 1))).label("queued"),
                    func.count(case((jobs.c.status == "processing", 1))).label("processing"),
                    func.count(case((jobs.c.status == "ready", 1))).label("ready"),
                    func.count(case((jobs.c.status == "partial", 1))).label("partial"),
                    func.count(case((jobs.c.status == "failed", 1))).label("failed"),
                )
                .select_from(versions.join(jobs))
                .where(versions.c.uploader_id.in_(user_ids))
                .group_by(versions.c.uploader_id)
            ).mappings()
        }
        correction_stats = dict(db.execute(
            select(field_corrections.c.actor_id, func.count())
            .where(field_corrections.c.actor_id.in_(user_ids))
            .group_by(field_corrections.c.actor_id)
        ).all())
    return {
        "items": [
            {
                **_account(row["email"], row["login_email"]),
                "registered_at": row["created_at"],
                "uploads": upload_stats.get(row["id"], {}).get("uploads", 0),
                "queued": upload_stats.get(row["id"], {}).get("queued", 0),
                "processing": upload_stats.get(row["id"], {}).get("processing", 0),
                "ready": upload_stats.get(row["id"], {}).get("ready", 0),
                "partial": upload_stats.get(row["id"], {}).get("partial", 0),
                "failed": upload_stats.get(row["id"], {}).get("failed", 0),
                "corrections": correction_stats.get(row["id"], 0),
            }
            for row in page_rows
        ],
        "has_more": len(rows) > limit,
    }


def uploads_page(db, *, offset, limit, query=None):
    statement = (
        select(
            versions.c.id.label("version_id"),
            versions.c.filename,
            versions.c.created_at,
            versions.c.page_count,
            documents.c.kind,
            jobs.c.status,
            users.c.email,
            users.c.login_email,
        )
        .select_from(
            documents.join(versions).join(jobs).join(users, users.c.id == versions.c.uploader_id)
        )
        .order_by(versions.c.created_at.desc(), versions.c.id.desc())
    )
    if query:
        search = query.strip()
        if search:
            statement = statement.where(or_(
                versions.c.filename.icontains(search, autoescape=True),
                users.c.email.icontains(search, autoescape=True),
                users.c.login_email.icontains(search, autoescape=True),
            ))
    rows = db.execute(statement.offset(offset).limit(limit + 1)).mappings().all()
    return {
        "items": [
            {
                "version_id": row["version_id"],
                "filename": row["filename"],
                "uploaded_at": row["created_at"],
                "page_count": row["page_count"],
                "kind": row["kind"],
                "status": row["status"],
                **_account(row["email"], row["login_email"]),
            }
            for row in rows[:limit]
        ],
        "has_more": len(rows) > limit,
    }
