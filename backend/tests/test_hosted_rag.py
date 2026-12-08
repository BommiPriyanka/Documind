from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app import rag_model
from app.accounts import create_account
from app.database import Session, engine
from app.indexing import enqueue_index
from app.main import app
from app.models import document_chunks
from auth_test_support import sign_in
from test_workflows import upload


def test_hosted_index_recovery_and_ad_hoc_pair(monkeypatch):
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")
    monkeypatch.setenv("DOCUMIND_PROCESSING_MODE", "inline")
    monkeypatch.delenv("DOCUMIND_HOSTED_RAG", raising=False)
    headers = {"X-DocuMind-Request": "1"}
    with TestClient(app, headers=headers) as client, TestClient(app, headers=headers) as other:
        for target in (client, other):
            auth = {"email": f"{uuid4()}@example.test", "password": "synthetic-rag-test"}
            create_account(auth["email"], auth["password"], auth["email"], "analyst")
            assert sign_in(target, auth).status_code == 200
        invoice = upload(client, "invoice", "Invoice INV-101\nVendor: Example Supplies\n"
                         "Purchase order PO-101\n12 keyboards at INR 500 each\nTotal: INR 6000")
        po = upload(client, "purchase_order", "Purchase order PO-101\nVendor: Example Supplies\n"
                    "10 keyboards at INR 500 each\nTotal: INR 5000")
        assert client.get(f"/api/v1/rag/versions/{invoice}/status").json()["status"] == "keyword_only"
        with Session.begin() as db:
            db.execute(document_chunks.delete().where(document_chunks.c.version_id == invoice))
            enqueue_index(db, invoice)
        assert client.get(f"/api/v1/rag/versions/{invoice}/status").json()["status"] == "queued"
        body = {"scope": "pair", "invoice_version_id": invoice, "po_version_id": po}
        assert other.post("/api/v1/rag/search", json={**body, "text": "PO"}).status_code == 404
        searched = client.post("/api/v1/rag/search", json={**body, "text": "PO"})
        assert searched.status_code == 200, searched.text
        assert {hit["version_id"] for hit in searched.json()["hits"]} == {invoice, po}
        assert searched.json()["index"]["pending"] == 0
        asked = client.post("/api/v1/rag/ask", json={**body, "text": "Compare the invoice and purchase order"})
        assert asked.status_code == 200, asked.text
        assert "2 more units" in asked.json()["answer"]
        assert {hit["version_id"] for hit in asked.json()["citations"]} == {invoice, po}

        invoice_total = client.post("/api/v1/rag/ask", json={**body, "text": "What is the invoice total?"}).json()
        assert "6,000" in invoice_total["answer"]
        assert {hit["version_id"] for hit in invoice_total["citations"]} == {invoice}
        po_total = client.post("/api/v1/rag/ask", json={**body, "text": "What is the PO total?"}).json()
        assert "5,000" in po_total["answer"]
        assert {hit["version_id"] for hit in po_total["citations"]} == {po}
        reference = client.post("/api/v1/rag/ask", json={**body, "text": "What PO number is on the invoice?"}).json()
        assert "PO-101" in reference["answer"]
        assert {hit["version_id"] for hit in reference["citations"]} == {invoice}


def test_model_requires_exact_quote_from_supplied_excerpt(monkeypatch):
    monkeypatch.setenv("DOCUMIND_HOSTED_RAG", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "mock-test-key")
    evidence = [{"filename": "invoice.pdf", "quote": "Delivery conditions: Ship before Friday.",
                 "document_id": 3, "version_id": 4, "page": 2}]
    for quote, accepted in (("Ship before Friday.", True), ("Ship before Monday.", False)):
        content = (f'{{"answer":"Delivery is Friday.","citations":[{{"excerpt":"1","quote":"{quote}"}}]}}')

        def respond(*args, **kwargs):
            request = httpx.Request("POST", args[0])
            assert kwargs["json"]["model"] == "gpt-4.1-mini"
            return httpx.Response(200, request=request, json={"choices": [{"message": {"content": content}}]})

        monkeypatch.setattr(rag_model.httpx, "post", respond)
        result = rag_model.model_answer("When must it ship?", evidence)
        if accepted:
            assert result[1][0]["page"] == 2
        else:
            assert result is None
