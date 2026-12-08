import pytest
from fastapi.testclient import TestClient

from app.database import Session, engine
from app.main import app
from app.models import users
from auth_test_support import sent_codes, sign_in
from test_workflows import upload


def test_public_accounts_are_isolated_from_each_other_and_team_features(monkeypatch):
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")
    monkeypatch.setenv("DOCUMIND_PROCESSING_MODE", "inline")
    credentials = {
        "username": "sample-personal", "email": "sample-personal@example.test",
        "password": "synthetic-password-only",
    }
    headers = {"X-DocuMind-Request": "1"}
    with TestClient(app, headers=headers) as first, TestClient(app, headers=headers) as second:
        monkeypatch.delenv("DOCUMIND_PUBLIC_SIGNUP", raising=False)
        assert first.post("/api/v1/auth/sign-up", json=credentials).status_code == 404
        monkeypatch.setenv("DOCUMIND_PUBLIC_SIGNUP", "1")
        for target, username, email in (
            (first, credentials["username"], credentials["email"]),
            (second, "another-personal", "another-personal@example.test"),
        ):
            account = {**credentials, "username": username, "email": email, "role": "admin"}
            assert target.post("/api/v1/auth/sign-up", json=account).status_code == 201
            assert sign_in(target, {"email": username, "password": credentials["password"]}).status_code == 200
            session = target.get("/api/v1/auth/me").json()
            assert session["personal"] is True and session["role"] == "analyst"
        assert first.post("/api/v1/auth/sign-up", json=credentials).status_code == 409

        invoice = upload(first, "invoice", "Invoice INV-PUBLIC-1\nVendor: Sample Supplies\n"
                         "Purchase order PO-PUBLIC-1\n12 keyboards at INR 500 each\nTotal: INR 6000")
        po = upload(first, "purchase_order", "Purchase order PO-PUBLIC-1\nVendor: Sample Supplies\n"
                    "10 keyboards at INR 500 each\nTotal: INR 5000")
        assert second.get("/api/v1/documents").json()["items"] == []
        invoice_document = next(
            item for item in first.get("/api/v1/documents").json()["items"] if item["version_id"] == invoice
        )
        document_scope = {
            "scope": "document", "document_id": invoice_document["id"],
            "version_id": invoice, "text": "What is the invoice total?",
        }
        answer = first.post("/api/v1/rag/ask", json=document_scope)
        assert answer.status_code == 200, answer.text
        assert answer.json()["citations"]
        assert all(citation["document_id"] == invoice_document["id"] for citation in answer.json()["citations"])
        assert first.get(f"/api/v1/rag/versions/{invoice}/status").status_code == 200
        assert second.post("/api/v1/rag/ask", json=document_scope).status_code == 404
        assert second.get(f"/api/v1/rag/versions/{invoice}/status").status_code == 404
        assert first.post("/api/v1/rag/search", json={
            **document_scope, "text": "INV-PUBLIC-1",
        }).status_code == 200
        request = {"invoice_version_id": invoice, "po_version_id": po}
        assert second.post("/api/v1/matching", json=request).status_code == 404
        comparison = first.post("/api/v1/matching", json=request)
        assert comparison.status_code == 201, comparison.text
        assert comparison.json()["outcome"] == "discrepancy"
        assert second.get(f"/api/v1/matching/{comparison.json()['id']}").status_code == 404
        for route in ("/reviews", "/workflows", "/admin/members"):
            assert first.get("/api/v1" + route).status_code == 403
        ask = {"scope": "organization", "text": "What does this contain?"}
        assert first.post("/api/v1/rag/ask", json=ask).status_code == 403

        assert first.post("/api/v1/auth/sign-out").status_code == 204
        with Session.begin() as db:
            db.execute(users.update().where(users.c.email == credentials["username"] +
                                           "@personal.documind.invalid").values(login_email=None))
        started = first.post("/api/v1/auth/sign-in", json={
            "email": credentials["username"], "password": credentials["password"],
        })
        assert started.status_code == 202
        assert started.json()["stage"] == "collect_email"
        assert first.get("/api/v1/auth/me").status_code == 401
        enrolled = first.post("/api/v1/auth/email/enroll", json={
            "challenge": started.json()["challenge"], "email": credentials["email"],
        })
        assert enrolled.status_code == 202
        code = sent_codes[-1][1]
        verified = first.post("/api/v1/auth/verify-login", json={
            "challenge": enrolled.json()["challenge"], "code": code,
        })
        assert verified.status_code == 200
        assert first.get("/api/v1/auth/me").json()["email"] == \
            credentials["username"] + "@personal.documind.invalid"
