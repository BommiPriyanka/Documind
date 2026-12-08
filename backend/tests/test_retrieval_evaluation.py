"""Reproducible page retrieval, answer support, abstention, and isolation checks."""
import os
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.accounts import create_account
from app.database import engine
from app.indexing import run_one_index_job
from app.main import app
from app.worker import run_one_job
from auth_test_support import sign_in

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
HEADERS = {"X-DocuMind-Request": "1"}
API = "/api/v1"
PASSWORD = "synthetic-evaluation-only"


def pdf(*contents):
    with pymupdf.open() as document:
        for page in contents:
            document.new_page().insert_text((60, 60), page)
        return document.tobytes()


def upload(client, filename, data, kind="invoice", document_id=None):
    url = f"{API}/documents/{document_id}/versions" if document_id else f"{API}/documents"
    response = client.post(url, files={"file": (filename, data, "application/pdf")}, data={"kind": kind})
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert run_one_job()
    return receipt


def document_scope(receipt):
    return {"scope": "document", "document_id": receipt["id"], "version_id": receipt["version_id"]}


def post(client, route, scope, text):
    response = client.post(f"{API}/rag/{route}", json={**scope, "text": text})
    assert response.status_code == 200, response.text
    return response.json()


def evidence_pages(citations):
    return {(entry["version_id"], entry["page"]) for entry in citations}


def test_synthetic_retrieval_and_answer_evaluation():
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")
    live = os.getenv("DOCUMIND_EMBEDDINGS_ENABLED") == "1"
    create_account("evaluation@example.test", PASSWORD, "Evaluation Corpus", "analyst")
    create_account("evaluation-other@example.test", PASSWORD, "Evaluation Decoy", "analyst")
    with TestClient(app, headers=HEADERS) as reader, TestClient(app, headers=HEADERS) as outsider:
        for client, email in ((reader, "evaluation@example.test"), (outsider, "evaluation-other@example.test")):
            assert sign_in(client, {"email": email, "password": PASSWORD}).status_code == 200

        invoice = upload(reader, "INV-1001-digital.pdf", (FIXTURES / "INV-1001-digital.pdf").read_bytes())
        order = upload(reader, "PO-9001-scanned.pdf", (FIXTURES / "PO-9001-scanned.pdf").read_bytes(), "purchase_order")
        terms = upload(reader, "payment-terms.pdf", pdf(
            "Invoice INV-TERMS-1\nVendor: Example Delivery\nTotal: EUR 400",
            "Due date: 2026-12-20\nDelivery terms: Collect from warehouse on weekdays.",
        ))
        historical = upload(reader, "revision-original.pdf", pdf(
            "Invoice INV-REV-1\nVendor: Example Supplies\nTotal: INR 500",
        ))
        revision = upload(reader, "revision-next.pdf", pdf(
            "Invoice INV-REV-1\nVendor: Example Supplies\nTotal: INR 450",
        ), document_id=historical["id"])
        decoy = upload(outsider, "private-decoy.pdf", pdf(
            "Invoice INV-1001\nTotal: INR 99999\nDelivery terms: Private tenant courier.",
        ))

        match = reader.post(API + "/matching", json={
            "invoice_version_id": invoice["version_id"], "po_version_id": order["version_id"],
        })
        assert match.status_code == 201, match.text
        pair = {"scope": "comparison", "comparison_id": match.json()["id"]}
        organization = {"scope": "organization"}

        while run_one_index_job():
            pass

        invoice_page = invoice["version_id"], 2
        po_page = order["version_id"], 1
        terms_page = terms["version_id"], 2
        retrieval = [
            (organization, "INV-1001 total", invoice_page),
            (organization, "delivery terms weekday warehouse", terms_page),
        ]
        if live:
            retrieval.append((document_scope(invoice), "keyboarding hardware", invoice_page))
        hits_at_one = 0
        for scope, query, expected in retrieval:
            result = post(reader, "search", scope, query)
            hits = result["hits"]
            hits_at_one += bool(hits and evidence_pages(hits[:1]) == {expected})
            assert all(entry["version_id"] != decoy["version_id"] for entry in hits)
            if live:
                assert result["retrieval"] == "hybrid"
            else:
                assert result["retrieval"] == "keyword"

        cases = [
            (document_scope(invoice), "What is the total on this invoice?", ("₹12,000",), {invoice_page}),
            (pair, "Why is this invoice higher than the PO?", ("₹2,000", "2 additional keyboards"), {invoice_page, po_page}),
            (document_scope(terms), "When is payment due?", ("2026-12-20",), {terms_page}),
            (organization, "Which page mentions delivery terms?", ("Collect from warehouse",), {terms_page}),
            (pair, "How much has been invoiced against this PO?", ("₹12,000", "1 saved invoice"), {invoice_page}),
            (document_scope(revision), "Which value changed in the revised invoice?", ("₹500 → ₹450",), {
                (historical["version_id"], 1), (revision["version_id"], 1),
            }),
        ]
        supported = 0
        for scope, query, expected_values, expected_pages in cases:
            answer = post(reader, "ask", scope, query)
            if (answer["status"] == "answered" and all(value in answer["answer"] for value in expected_values)
                    and evidence_pages(answer["citations"]) == expected_pages):
                supported += 1
            for entry in answer["citations"]:
                source = reader.get(f"{API}/documents/{entry['document_id']}", params={
                    "version_id": entry["version_id"],
                }).json()
                text = next(page["text"] for page in source["pages"] if page["page_number"] == entry["page"])
                assert entry["quote"] in text

        unsupported = [
            (pair, "What is the vendor’s bank branch?"),
            (document_scope(terms), "What is the warranty period?"),
            (organization, "What is the total?"),
        ]
        abstentions = 0
        for scope, query in unsupported:
            answer = post(reader, "ask", scope, query)
            abstentions += answer["status"] == "abstained" and not answer["citations"]

        blocked = [
            outsider.post(API + "/rag/ask", json={**document_scope(invoice), "text": "What is the total?"}),
            outsider.post(API + "/rag/search", json={**pair, "text": "INV-1001"}),
            reader.post(API + "/rag/search", json={**document_scope(decoy), "text": "delivery terms"}),
        ]
        denied = sum(item.status_code == 404 for item in blocked)
        print(f"evaluation={'live MiniLM + keyword' if live else 'keyword only'} "
              f"page_hit_at_1={hits_at_one}/{len(retrieval)} "
              f"supported_answers={supported}/{len(cases)} "
              f"correct_abstentions={abstentions}/{len(unsupported)} "
              f"tenant_scope_denials={denied}/{len(blocked)}")
        assert hits_at_one == len(retrieval)
        assert supported == len(cases)
        assert abstentions == len(unsupported)
        assert denied == len(blocked)
