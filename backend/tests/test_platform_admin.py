from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.accounts import create_account
from app.database import Session, engine
from app.main import app
from app.models import documents, field_corrections, jobs, organizations, platform_admins, users, versions

HEADERS = {"X-DocuMind-Request": "1"}
PASSWORD = "synthetic-platform-admin-only"
PREFIX = "/api/v1/platform-admin"


def test_platform_dashboard_requires_explicit_grant_and_returns_metadata_only():
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")

    suffix = uuid4().hex
    admin_email = f"platform-admin-{suffix}@example.test"
    public_email = f"platform-user-{suffix}@example.test"
    organization_name = f"Platform dashboard {suffix}"
    create_account(admin_email, PASSWORD, organization_name, "admin")
    create_account(public_email, PASSWORD, organization_name, "public")

    with TestClient(app, headers=HEADERS) as anonymous, \
            TestClient(app, headers=HEADERS) as admin, \
            TestClient(app, headers=HEADERS) as public:
        assert anonymous.get(PREFIX + "/summary").status_code == 401
        assert admin.post("/api/v1/auth/sign-in", json={"email": admin_email, "password": PASSWORD}).status_code == 200
        assert public.post("/api/v1/auth/sign-in", json={"email": public_email, "password": PASSWORD}).status_code == 200
        assert admin.get(PREFIX + "/summary").status_code == 403
        assert public.get(PREFIX + "/users").status_code == 403

        with Session.begin() as db:
            admin_id = db.scalar(select(users.c.id).where(users.c.email == admin_email))
            public_id = db.scalar(select(users.c.id).where(users.c.email == public_email))
            organization_id = db.scalar(select(organizations.c.id).where(organizations.c.name == organization_name))
            db.execute(platform_admins.insert().values(user_id=admin_id))
            document_id = db.scalar(documents.insert().values(
                organization_id=organization_id, uploader_id=public_id, kind="invoice",
            ).returning(documents.c.id))
            version_id = db.scalar(versions.insert().values(
                document_id=document_id, organization_id=organization_id, uploader_id=public_id, version=1,
                filename="metadata-only-invoice.pdf", storage_key=f"{suffix}.pdf",
                sha256=(suffix * 2), size_bytes=1234, page_count=2,
            ).returning(versions.c.id))
            db.execute(jobs.insert().values(version_id=version_id, status="ready", attempts=1))
            revision_id = db.scalar(versions.insert().values(
                document_id=document_id, organization_id=organization_id, uploader_id=admin_id, version=2,
                filename="platform-admin-revision.pdf", storage_key=f"{suffix}-revision.pdf",
                sha256=(uuid4().hex * 2), size_bytes=567, page_count=1,
            ).returning(versions.c.id))
            db.execute(jobs.insert().values(version_id=revision_id, status="partial", attempts=1))
            db.execute(field_corrections.insert().values(
                organization_id=organization_id, actor_id=public_id, version_id=version_id,
                operation_id=str(uuid4()), field="printed_total", reason="Synthetic test correction",
            ))

        summary = admin.get(PREFIX + "/summary")
        assert summary.status_code == 200, summary.text
        stats = summary.json()
        assert stats["uploads"] >= 2
        assert stats["corrections"] >= 1
        assert stats["processing_outcomes"]["ready"] >= 1
        assert stats["processing_outcomes"]["partial"] >= 1

        accounts = admin.get(PREFIX + "/users", params={"query": public_email}).json()["items"]
        account = next(item for item in accounts if item["account"] == public_email)
        assert account["uploads"] == 1
        assert account["ready"] == 1
        assert account["corrections"] == 1
        admin_account = next(
            item for item in admin.get(PREFIX + "/users", params={"query": admin_email}).json()["items"]
            if item["account"] == admin_email
        )
        assert admin_account["uploads"] == 1
        assert admin_account["partial"] == 1

        uploads = admin.get(PREFIX + "/uploads", params={"query": "platform-admin-revision"}).json()["items"]
        upload = next(item for item in uploads if item["filename"] == "platform-admin-revision.pdf")
        assert upload["account"] == admin_email
        assert upload["page_count"] == 2
        assert set(upload) == {
            "version_id", "filename", "uploaded_at", "page_count", "kind", "status", "account", "contact_email",
        }
