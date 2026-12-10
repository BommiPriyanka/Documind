from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.accounts import create_account
from app.database import Session, engine
from app.main import app
from app.models import workspace_invitations
from auth_test_support import sign_in as sign_in_with_code

HEADERS = {"X-DocuMind-Request": "1"}
PREFIX = "/api/v1"
PASSWORD = "synthetic-access-test-only"


def test_admin_invites_roles_tenant_scope_and_session_revocation():
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")
    create_account("access-admin@example.test", PASSWORD, "Access Workspace", "admin")
    create_account("access-other@example.test", PASSWORD, "Other Access Workspace", "admin")
    create_account("access-public@example.test", PASSWORD, "Access Workspace", "public")
    with TestClient(app, headers=HEADERS) as admin, TestClient(app, headers=HEADERS) as outside, \
            TestClient(app, headers=HEADERS) as public_user, TestClient(app, headers=HEADERS) as invitee:
        def sign_in(client, email):
            return sign_in_with_code(client, {"email": email, "password": PASSWORD})

        path = PREFIX + "/admin/members"
        invitations = PREFIX + "/admin/invitations"
        activate = PREFIX + "/auth/activate"
        assert admin.get(path).status_code == 401
        for client, email in ((admin, "access-admin"), (outside, "access-other"), (public_user, "access-public")):
            assert sign_in(client, email + "@example.test").status_code == 200
        assert public_user.get(path).status_code == 403
        assert public_user.get(PREFIX + "/admin/activity").status_code == 403
        assert public_user.post(invitations, json={"email": "example@example.test", "role": "admin"}).status_code == 403
        own_id = admin.get(PREFIX + "/auth/me").json()["user_id"]
        foreign_id = outside.get(PREFIX + "/auth/me").json()["user_id"]
        assert [row["id"] for row in outside.get(path).json()["items"]] == [foreign_id]
        assert outside.patch(f"{path}/{own_id}", json={"role": "public"}).status_code == 404
        assert admin.patch(f"{path}/{own_id}", json={"role": "public"}).status_code == 409

        email = "access-invitee@example.test"
        payload = {"email": email, "role": "public"}
        issued = admin.post(invitations, json=payload).json()
        assert outside.get(invitations).json()["items"] == []
        assert outside.delete(f"{invitations}/{issued['id']}").status_code == 404
        replaced = admin.post(invitations, json=payload).json()
        activated = {"token": issued["token"], "password": PASSWORD}
        assert invitee.post(activate, json=activated).status_code == 400
        assert admin.delete(f"{invitations}/{replaced['id']}").status_code == 204
        assert invitee.post(activate, json={**activated, "token": replaced["token"]}).status_code == 400

        final = admin.post(invitations, json=payload).json()
        with Session() as db:
            stored = db.execute(workspace_invitations.select().where(
                workspace_invitations.c.id == final["id"],
            )).mappings().one()
            assert stored["token_hash"] != final["token"]
        assert invitee.post(activate, json={**activated, "token": final["token"]}).status_code == 201
        assert invitee.post(activate, json={**activated, "token": final["token"]}).status_code == 400
        response = sign_in(invitee, email)
        assert response.json()["role"] == "public"
        member_id = invitee.get(PREFIX + "/auth/me").json()["user_id"]
        assert invitee.get(path).status_code == 403
        assert invitee.post(PREFIX + "/matching", json={"invoice_version_id": 1, "po_version_id": 2}).status_code == 404
        changed = admin.patch(f"{path}/{member_id}", json={"role": "admin"})
        assert changed.status_code == 200
        assert invitee.get(PREFIX + "/auth/me").status_code == 401
        assert sign_in(invitee, email).json()["role"] == "admin"
        assert outside.patch(f"{path}/{member_id}", json={"role": "admin"}).status_code == 404
        audit = admin.get(PREFIX + "/admin/activity").json()["items"]
        assert audit[0]["action"] == "role_changed" and audit[0]["previous_role"] == "public"
        assert final["token"] not in str(audit)
        assert next(row for row in audit if row["action"] == "member_joined")["actor_email"] == email

        expired = admin.post(invitations, json={"email": "access-expired@example.test", "role": "public"}).json()
        with Session.begin() as db:
            db.execute(workspace_invitations.update().where(workspace_invitations.c.id == expired["id"]).values(
                expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
            ))
        assert invitee.post(activate, json={**activated, "token": expired["token"]}).status_code == 400
