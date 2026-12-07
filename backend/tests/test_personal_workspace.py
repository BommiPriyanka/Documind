import pytest
from fastapi.testclient import TestClient

from app.database import engine
from app.main import app
from test_workflows import upload


def test_public_accounts_are_isolated_from_each_other_and_team_features(monkeypatch):
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")
    monkeypatch.setenv("DOCUMIND_PROCESSING_MODE", "inline")
    credentials = {"username": "sample-personal", "password": "synthetic-password-only"}
    headers = {"X-DocuMind-Request": "1"}
    with TestClient(app, headers=headers) as first, TestClient(app, headers=headers) as second:
        monkeypatch.delenv("DOCUMIND_PUBLIC_SIGNUP", raising=False)
        assert first.post("/api/v1/auth/sign-up", json=credentials).status_code == 404
        monkeypatch.setenv("DOCUMIND_PUBLIC_SIGNUP", "1")
        for target, username in ((first, credentials["username"]), (second, "another-personal")):
            assert target.post("/api/v1/auth/sign-up", json={**credentials, "username": username, "role": "admin"}).status_code == 201
            assert target.post("/api/v1/auth/sign-in", json={"email": username, "password": credentials["password"]}).status_code == 200
            session = target.get("/api/v1/auth/me").json()
            assert session["personal"] is True and session["role"] == "analyst"
        assert first.post("/api/v1/auth/sign-up", json=credentials).status_code == 409

        invoice = upload(first, "invoice", "Invoice INV-PUBLIC-1\nVendor: Sample Supplies\n"
                         "Purchase order PO-PUBLIC-1\n12 keyboards at INR 500 each\nTotal: INR 6000")
        po = upload(first, "purchase_order", "Purchase order PO-PUBLIC-1\nVendor: Sample Supplies\n"
                    "10 keyboards at INR 500 each\nTotal: INR 5000")
        assert second.get("/api/v1/documents").json()["items"] == []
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
