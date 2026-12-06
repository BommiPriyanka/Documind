"""Run against an explicitly selected, isolated PostgreSQL test database."""
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.accounts import create_account
from app.database import Session, engine
from app.ingestion import validate_pdf
from app.main import app
from app.models import extractions, field_evidence, jobs, line_items, pages, versions
from app.worker import run_one_job

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
HEADERS = {"X-DocuMind-Request": "1"}
PASSWORD = "synthetic-test-only"


def test_validation_rejects_empty_corrupt_and_encrypted_pdf():
    import pymupdf

    with pymupdf.open() as pdf:
        pdf.new_page()
        encrypted = pdf.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="synthetic")
    for raw in (b"", b"%PDF-1.7\ncorrupt", encrypted):
        with pytest.raises(ValueError):
            validate_pdf(raw)


def test_persisted_upload_worker_and_tenant_boundaries(monkeypatch):
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")
    create_account("alpha@example.test", PASSWORD, "Alpha", "analyst")
    create_account("beta@example.test", PASSWORD, "Beta", "analyst")
    create_account("viewer@example.test", PASSWORD, "Alpha", "viewer")
    with TestClient(app, headers=HEADERS) as analyst, TestClient(app, headers=HEADERS) as other, \
            TestClient(app, headers=HEADERS) as viewer:
        assert analyst.get("/api/v1/ready").json() == {"status": "ready"}
        assert analyst.get("/api/v1/documents").status_code == 401
        for client, name in [(analyst, "alpha"), (other, "beta"), (viewer, "viewer")]:
            assert client.post("/api/v1/auth/sign-in", json={
                "email": f"{name}@example.test", "password": PASSWORD,
            }).status_code == 200

        documents = []
        samples = [
            ("INV-1001-digital.pdf", "invoice", "native", 2, "12000"),
            ("PO-9001-scanned.pdf", "purchase_order", "ocr", 1, "PO-9001"),
        ]
        for name, kind, method, page_number, expected in samples:
            path = FIXTURES / name
            payload = {"file": (name, path.read_bytes(), "application/pdf")}
            denied = viewer.post("/api/v1/documents", data={"kind": kind}, files=payload)
            assert denied.status_code == 403
            response = analyst.post("/api/v1/documents", data={"kind": kind}, files=payload)
            assert response.status_code == 201, response.text
            record = response.json()
            assert record["status"] == "queued"
            assert analyst.post("/api/v1/documents", data={"kind": kind}, files=payload).status_code == 409
            documents.append((record["id"], path, method, page_number, expected))

        assert run_one_job()
        assert run_one_job()
        assert not run_one_job()

        # Simulate one Phase 1 document with page text and no extraction.
        with Session.begin() as db:
            version = db.scalar(select(versions.c.id).where(versions.c.document_id == documents[0][0]))
            for table in (line_items, field_evidence, extractions):
                db.execute(table.delete().where(table.c.version_id == version))
        assert run_one_job()
        assert not run_one_job()
        assert other.get("/api/v1/documents").json()["items"] == []

        # Fresh clients and database connections read the committed records.
        with TestClient(app, headers=HEADERS, cookies=dict(analyst.cookies)) as reopened, Session() as db:
            for identifier, path, method, page_number, expected in documents:
                url = f"/api/v1/documents/{identifier}"
                record = reopened.get(url).json()
                assert record["status"] == "ready", record
                extraction = record["extraction"]
                fields = extraction["fields"]
                assert fields["document_number"] == path.name.split("-digital")[0].split("-scanned")[0]
                assert fields["currency"] == "INR"
                assert fields["due_date"] is None
                assert fields["printed_total"] == ("12000.0000" if method == "native" else "10000.0000")
                assert extraction["evidence"]["printed_total"]["page_number"] == page_number
                assert extraction["items"][0]["quantity"] == ("12.0000" if method == "native" else "10.0000")
                assert db.scalar(select(extractions.c.printed_total).where(
                    extractions.c.version_id == record["version_id"],
                )) == int(fields["printed_total"].split(".")[0])
                assert other.get(url).status_code == 404
                assert other.post(url + "/retry").status_code == 404
                version_id = record["version_id"]
                pdf = f"{url}/versions/{version_id}/pdf"
                assert other.get(pdf).status_code == 404
                assert viewer.get(pdf).status_code == 200
                assert reopened.get(pdf).content == path.read_bytes()
                stored = db.execute(select(pages).where(
                    pages.c.version_id == version_id, pages.c.page_number == page_number,
                )).mappings().one()
                assert stored["method"] == method
                assert expected in stored["text"]
                assert record["pages"][page_number - 1]["text"] == stored["text"]
                assert db.scalar(select(versions.c.storage_key).where(versions.c.id == version_id)).endswith(".pdf")
                assert db.scalar(select(jobs.c.attempts).where(jobs.c.version_id == version_id)) == 1
        invoice_id, po_id = [record[0] for record in documents]
        options = analyst.get(f"/api/v1/matching/candidates/{invoice_id}").json()
        assert options["po_reference"] == "PO-9001"
        assert options["items"][0]["id"] == po_id
        assert options["items"][0]["reference_matches"]
        payload = {"invoice_version_id": options["invoice_version_id"],
                   "po_version_id": options["items"][0]["version_id"]}
        assert viewer.post("/api/v1/matching", json=payload).status_code == 403
        assert other.post("/api/v1/matching", json=payload).status_code == 404
        response = analyst.post("/api/v1/matching", json=payload)
        assert response.status_code == 201, response.text
        comparison = response.json()
        assert comparison["outcome"] == "discrepancy"
        findings = {row["field"]: row for row in comparison["findings"]}
        assert findings["printed_total"]["delta"] == "2000"
        assert findings["printed_total"]["po_source"]["page_number"] == 1
        assert findings["printed_total"]["invoice_source"]["page_number"] == 2
        assert findings["quantity"]["delta"] == "2"
        url = f"/api/v1/matching/{comparison['id']}"
        assert viewer.get(url).json() == comparison
        assert other.get(url).status_code == 404
        assert other.get("/api/v1/matching").json()["items"] == []
        assert analyst.post("/api/v1/matching", json=payload).json()["id"] == comparison["id"]
        assert viewer.get("/api/v1/matching").json()["items"][0]["id"] == comparison["id"]
        from app.workflows import run_one_workflow
        workflow_path = start_demo_workflow(analyst, viewer, other, payload, comparison)
        verify_review(analyst, viewer, invoice_id, comparison)
        assert run_one_workflow()
        completed = viewer.get(workflow_path).json()
        assert completed["state"] == "COMPLETED"
        assert completed["review"]["decisions"][0]["reviewer_email"] == "finance@example.test"
        verify_rag(analyst, viewer, other, invoice_id, payload, comparison, monkeypatch)
        verify_integrity(analyst, viewer, other, invoice_id, payload, comparison, monkeypatch)
        recorded = viewer.get(f"/api/v1/matching/{comparison['id']}/review").json()
        assert recorded["status"] == "correction_requested"
        assert len(recorded["decisions"]) == 1
        revised = viewer.post("/api/v1/rag/ask", json={
            "scope": "document", "document_id": invoice_id,
            "text": "Which value changed in the revised invoice?",
        }).json()
        assert "Printed total: ₹12,000 → ₹11,000" in revised["answer"]
        assert "Vendor: Northfield Office Supplies → Example Supplies" in revised["answer"]
        assert len(revised["citations"]) == 4
        assert revised["citations"][0]["version_id"] == payload["invoice_version_id"]
        assert revised["citations"][1]["version_id"] != payload["invoice_version_id"]
        assert analyst.post("/api/v1/auth/sign-out").status_code == 204
        assert analyst.get("/api/v1/auth/me").status_code == 401


def verify_integrity(analyst, viewer, other, invoice_id, payload, original_comparison, monkeypatch):
    import pymupdf

    from app import worker

    original_version = payload["invoice_version_id"]
    document_path = f"/api/v1/documents/{invoice_id}"
    correction_path = f"{document_path}/versions/{original_version}/corrections"
    correction = {
        "operation_id": str(uuid4()), "field": "printed_total", "value": "11950",
        "reason": "Verified against the synthetic source.",
    }
    assert viewer.post(correction_path, json=correction).status_code == 403
    assert other.post(correction_path, json=correction).status_code == 404
    result = analyst.post(correction_path, json=correction)
    assert result.status_code == 201, result.text
    assert analyst.post(correction_path, json=correction).json() == result.json()
    assert analyst.post(correction_path, json={**correction, "value": "1"}).status_code == 409
    current = viewer.get(document_path).json()
    assert current["extraction"]["fields"]["printed_total"] == "12000.0000"
    assert current["extraction"]["effective_fields"]["printed_total"] == "11950.0000"
    event, = current["corrections"]
    assert event["actor_email"] == "alpha@example.test"
    assert event["original_evidence"]["page_number"] == 2

    changed = analyst.post("/api/v1/matching", json=payload).json()
    assert changed["id"] != original_comparison["id"]
    assert changed["invoice"]["fields"]["printed_total"] == "11950.0000"
    assert "printed_total" not in changed["invoice"]["evidence"]
    assert analyst.get(f"/api/v1/matching/{original_comparison['id']}").json() == original_comparison

    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((60, 60), "Invoice INV-1001\nVendor: Example Supplies")
        pdf.new_page().insert_text((60, 60), "Total: INR 11000")
        revised = pdf.tobytes()
    upload = {"file": ("revised.pdf", revised, "application/pdf")}
    assert other.post(document_path + "/versions", files=upload).status_code == 404
    assert viewer.post(document_path + "/versions", files=upload).status_code == 403
    result = analyst.post(document_path + "/versions", files=upload)
    assert result.status_code == 201, result.text
    version_id = result.json()["version_id"]
    assert result.json()["version"] == 2
    duplicate = analyst.post(document_path + "/versions", files=upload)
    assert duplicate.status_code == 409
    assert duplicate.json()["version_id"] == version_id

    def interrupted(*args):
        raise RuntimeError("Synthetic interruption before commit")

    with monkeypatch.context() as patch:
        patch.setattr(worker, "persist_fields", interrupted)
        with pytest.raises(RuntimeError, match="Synthetic interruption"):
            worker.run_one_job()
    with Session() as db:
        assert db.scalar(select(jobs.c.status).where(jobs.c.version_id == version_id)) == "queued"
        assert not db.execute(pages.select().where(pages.c.version_id == version_id)).first()

    extract = worker.extract_page

    def partial(page):
        return ("", "ocr", "Synthetic unreadable page") if page.number == 1 else extract(page)

    with monkeypatch.context() as patch:
        patch.setattr(worker, "extract_page", partial)
        assert worker.run_one_job()
    assert analyst.get(document_path).json()["status"] == "partial"
    token = str(uuid4())
    retry = f"{document_path}/retry?version_id={version_id}&operation_id={token}"
    assert analyst.post(retry).json()["status"] == "queued"
    assert analyst.post(retry).json()["status"] == "queued"
    assert worker.run_one_job()
    assert analyst.post(retry).json()["status"] == "ready"
    assert not worker.run_one_job()

    with Session() as db:
        assert db.scalar(select(jobs.c.attempts).where(jobs.c.version_id == version_id)) == 2
        assert len(db.execute(pages.select().where(pages.c.version_id == version_id)).all()) == 2
    latest = analyst.get(document_path).json()
    assert latest["version"] == 2
    assert latest["extraction"]["fields"]["printed_total"] == "11000.0000"
    assert latest["corrections"] == []
    original = analyst.get(f"{document_path}?version_id={original_version}").json()
    assert original["version"] == 1
    assert original["extraction"]["fields"]["printed_total"] == "12000.0000"
    assert original["extraction"]["effective_fields"]["printed_total"] == "11950.0000"
    assert analyst.get(f"{document_path}/versions/{original_version}/pdf").content == (
        FIXTURES / "INV-1001-digital.pdf"
    ).read_bytes()
    assert analyst.get(f"{document_path}/versions/{version_id}/pdf").content == revised
    assert [row["version"] for row in viewer.get(document_path + "/versions").json()["items"]] == [2, 1]
    assert sum(row["id"] == invoice_id for row in viewer.get("/api/v1/documents").json()["items"]) == 1
    assert other.get(document_path + "/activity").status_code == 404
    activity = viewer.get(document_path + "/activity").json()["items"]
    assert [row["action"] for row in activity].count("processing_retried") == 1
    assert [row["action"] for row in activity].count("field_corrected") == 1
    revision = next(row for row in activity if row["action"] == "revision_uploaded")
    assert revision["request_id"] == result.headers["X-Request-ID"]
    assert revision["actor_email"] == "alpha@example.test"
    assert analyst.get(f"/api/v1/matching/{original_comparison['id']}").json() == original_comparison


def verify_review(analyst, viewer, invoice_id, comparison):
    create_account("finance@example.test", PASSWORD, "Alpha", "reviewer")
    create_account("admin@example.test", PASSWORD, "Alpha", "admin")
    create_account("outside-finance@example.test", PASSWORD, "Beta", "reviewer")
    with TestClient(app, headers=HEADERS) as reviewer, TestClient(app, headers=HEADERS) as outside, \
            TestClient(app, headers=HEADERS) as admin:
        for client, name in ((reviewer, "finance"), (outside, "outside-finance"), (admin, "admin")):
            assert client.post("/api/v1/auth/sign-in", json={
                "email": f"{name}@example.test", "password": PASSWORD,
            }).status_code == 200
        assert analyst.get("/api/v1/overview").json() == {
            "documents": 2, "processing_jobs": 0, "discrepancies": 1, "pending_reviews": 1,
        }
        assert outside.get("/api/v1/overview").json() == {
            "documents": 0, "processing_jobs": 0, "discrepancies": 0, "pending_reviews": 0,
        }
        assert outside.get("/api/v1/reviews").json()["items"] == []
        results = analyst.get("/api/v1/documents", params={
            "q": "inv-1001", "kind": "invoice", "sort": "filename",
        }).json()
        assert [row["id"] for row in results["items"]] == [invoice_id]
        assert analyst.get("/api/v1/documents", params={"q": "%"}).json()["items"] == []

        path = f"/api/v1/matching/{comparison['id']}/review"
        case = reviewer.get(path).json()
        assert case["status"] == "pending"
        assert reviewer.get("/api/v1/reviews").json()["items"][0]["id"] == case["id"]
        assert analyst.post(path).json()["id"] == case["id"]
        assert viewer.post(path).status_code == 403
        assert outside.get(path).status_code == 404
        case_path = f"/api/v1/reviews/{case['id']}"
        people = reviewer.get(case_path + "/participants").json()
        reviewer_id = next(person["id"] for person in people if person["role"] == "reviewer")
        analyst_id = next(person["id"] for person in people if person["role"] == "analyst")
        assignment = {"assigned_to": reviewer_id, "due_date": "2026-12-01"}
        assert viewer.patch(case_path + "/assignment", json=assignment).status_code == 403
        assert analyst.patch(case_path + "/assignment", json={**assignment, "assigned_to": analyst_id}).status_code == 422
        assigned = admin.patch(case_path + "/assignment", json=assignment)
        assert assigned.status_code == 200, assigned.text
        assert assigned.json()["assigned_email"] == "finance@example.test"
        assert reviewer.get("/api/v1/reviews?assignment=mine").json()["items"][0]["id"] == case["id"]
        assert reviewer.get("/api/v1/reviews?assignment=overdue&today=2026-12-02").json()["items"][0]["id"] == case["id"]
        assert reviewer.get("/api/v1/reviews?assignment=unassigned").json()["items"] == []

        finding = next(row for row in comparison["findings"] if row["field"] == "quantity")
        question = {"analyst_id": analyst_id, "finding_position": finding["position"], "side": "invoice",
                    "question": "Can you confirm the additional keyboards?", "operation_id": str(uuid4())}
        assert analyst.post(case_path + "/questions", json=question).status_code == 403
        assert outside.get(case_path + "/participants").status_code == 404
        asked = reviewer.post(case_path + "/questions", json=question)
        assert asked.status_code == 201, asked.text
        entry, = asked.json()["questions"]
        assert entry["citation"]["document_id"] == invoice_id
        assert entry["citation"]["version_id"] == comparison["invoice"]["version_id"]
        assert entry["citation"]["page"] == finding["invoice_source"]["page_number"]
        assert reviewer.post(case_path + "/questions", json=question).json()["questions"] == [entry]
        assert analyst.get("/api/v1/reviews?assignment=questions").json()["items"][0]["id"] == case["id"]
        answer_path = case_path + f"/questions/{entry['id']}/answer"
        answer = {"answer": "The invoice contains twelve keyboards."}
        assert admin.post(answer_path, json=answer).status_code == 403
        answered = analyst.post(answer_path, json=answer)
        assert answered.status_code == 200, answered.text
        assert answered.json()["questions"][0]["answer"] == answer["answer"]
        assert analyst.post(answer_path, json=answer).json() == answered.json()
        assert reviewer.get(path).json()["questions"] == answered.json()["questions"]
        assert analyst.get("/api/v1/reviews?assignment=questions").json()["items"] == []

        decision_path = f"/api/v1/reviews/{case['id']}/decision"
        decision = {
            "operation_id": str(uuid4()), "decision": "correction_requested",
            "reason": "Resolve the two additional keyboards.",
        }
        assert analyst.post(decision_path, json=decision).status_code == 403
        assert admin.post(decision_path, json=decision).status_code == 403
        assert viewer.post(decision_path, json=decision).status_code == 403
        assert outside.post(decision_path, json=decision).status_code == 404

        response = reviewer.post(decision_path, json=decision)
        assert response.status_code == 201, response.text
        saved = response.json()
        assert saved["status"] == "correction_requested"
        [record] = saved["decisions"]
        assert record["reviewer_email"] == "finance@example.test"
        assert record["reason"] == decision["reason"]
        assert reviewer.post(decision_path, json=decision).json() == saved
        assert reviewer.post(decision_path, json={**decision, "operation_id": str(uuid4())}).status_code == 409
        assert viewer.get(path).json() == saved
        assert reviewer.get("/api/v1/reviews").json()["items"] == []
        assert reviewer.get("/api/v1/reviews", params={"status": "closed"}).json()["items"][0]["id"] == case["id"]
        assert reviewer.get("/api/v1/overview").json()["pending_reviews"] == 0
        events = reviewer.get(f"/api/v1/documents/{invoice_id}/activity").json()["items"]
        [audit] = [event for event in events if event["action"] == "review_decided"]
        assert audit["request_id"] == response.headers["X-Request-ID"]
        assert audit["actor_email"] == "finance@example.test"


def verify_rag(analyst, viewer, other, invoice_id, payload, comparison, monkeypatch):
    from contextlib import contextmanager

    import pymupdf

    from app import indexing, retrieval
    from app.embeddings import EmbeddingUnavailable

    original = payload["invoice_version_id"]
    invoice = {"scope": "document", "document_id": invoice_id, "version_id": original}
    pair = {"scope": "comparison", "comparison_id": comparison["id"]}
    total_question = {**invoice, "text": "What is the total on this invoice?"}
    result = viewer.post("/api/v1/rag/ask", json=total_question)
    assert result.status_code == 200, result.text
    total = result.json()
    assert total["index"]["pending"] == 1
    assert total["answer"] == "₹12,000"
    assert total["citations"][0]["page"] == 2
    assert total["citations"][0]["version_id"] == original
    why = viewer.post("/api/v1/rag/ask", json={
        **pair, "text": "Why is this invoice higher than the PO?",
    }).json()
    assert why["status"] == "answered"
    assert "₹2,000" in why["answer"]
    assert "2 additional keyboards" in why["answer"].lower()
    assert {entry["version_id"] for entry in why["citations"]} == {original, payload["po_version_id"]}
    cumulative = viewer.post("/api/v1/rag/ask", json={**pair, "text": "How much has been invoiced against this PO?"}).json()
    assert cumulative["answer"].startswith("₹12,000 across 1 saved invoice")
    unknown = viewer.post("/api/v1/rag/ask", json={
        **pair, "text": "What is the vendor’s bank branch?",
    }).json()
    assert unknown["status"] == "abstained"
    assert unknown["citations"] == []
    assert other.post("/api/v1/rag/ask", json=total_question).status_code == 404
    assert other.post("/api/v1/rag/search", json={**pair, "text": "INV-1001"}).status_code == 404

    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((50, 60), "Invoice INV-1001\nPrivate workspace\nDelivery terms: Air courier.\nDue date: 2026-12-20")
        sample = pdf.tobytes()
    upload = other.post("/api/v1/documents", data={"kind": "invoice"},
                        files={"file": ("other-tenant.pdf", sample, "application/pdf")})
    assert upload.status_code == 201
    assert run_one_job()

    class MockEmbedder:
        version = "mock-minilm@test"

        def encode(self, data):
            return [[1.0] + [0.0] * 383 for _ in data]

    @contextmanager
    def embedding():
        yield MockEmbedder()

    with monkeypatch.context() as patch:
        patch.setattr(indexing, "local_embedder", embedding)
        patch.setattr(retrieval, "local_embedder", embedding)
        assert indexing.run_one_index_job()
        assert indexing.run_one_index_job()
        assert indexing.run_one_index_job()
        assert not indexing.run_one_index_job()
        status = viewer.get(f"/api/v1/rag/versions/{original}/status").json()
        assert status["status"] == "ready"
        assert status["embedding_model"] == MockEmbedder.version
        match = viewer.post("/api/v1/rag/search", json={
            "scope": "organization", "text": "INV-1001 total",
        }).json()
        assert match["retrieval"] == "hybrid"
        assert match["hits"][0]["filename"] == "INV-1001-digital.pdf"
        assert match["hits"][0]["page"] == 2
        assert all(row["filename"] != "other-tenant.pdf" for row in match["hits"])
        semantics = viewer.post("/api/v1/rag/search", json={**invoice, "text": "peripherals"}).json()
        assert semantics["retrieval"] == "hybrid"
        assert semantics["hits"]
        assert all(row["version_id"] == original for row in semantics["hits"])
        delivery = other.post("/api/v1/rag/ask", json={
            "scope": "organization", "text": "Which page mentions delivery terms?",
        }).json()
        assert delivery["status"] == "answered"
        assert delivery["citations"][0]["filename"] == "other-tenant.pdf"
        date = other.post("/api/v1/rag/ask", json={
            "scope": "document", "document_id": upload.json()["id"], "text": "When is payment due?",
        }).json()
        assert date["answer"] == "2026-12-20"
        assert date["citations"][0]["page"] == 1
        unsupported = viewer.post("/api/v1/rag/ask", json={**pair, "text": "What is the vendor’s bank branch?"}).json()
        assert unsupported["status"] == "abstained"
        assert unsupported["citations"] == []

    @contextmanager
    def outage():
        raise EmbeddingUnavailable
        yield  # keep this a context manager

    with monkeypatch.context() as patch:
        patch.setattr(indexing, "local_embedder", outage)
        patch.setattr(retrieval, "local_embedder", outage)
        fallback = viewer.post("/api/v1/rag/search", json={**invoice, "text": "INV-1001 total"}).json()
        assert fallback["retrieval"] == "keyword_fallback"
        assert fallback["hits"][0]["page"] == 2
        assert viewer.post(f"/api/v1/rag/versions/{original}/reindex").status_code == 403
        assert other.get(f"/api/v1/rag/versions/{original}/status").status_code == 404
        assert other.post(f"/api/v1/rag/versions/{original}/reindex").status_code == 404
        assert analyst.post(f"/api/v1/rag/versions/{original}/reindex").status_code == 202
        assert indexing.run_one_index_job()
        assert viewer.get(f"/api/v1/rag/versions/{original}/status").json()["status"] == "keyword_only"


def start_demo_workflow(analyst, viewer, other, payload, comparison):
    from app.workflows import run_one_workflow

    start = {**payload, "po_version_id": None, "operation_id": str(uuid4())}
    assert viewer.post("/api/v1/workflows", json=start).status_code == 403
    assert other.post("/api/v1/workflows", json=start).status_code == 404
    response = analyst.post("/api/v1/workflows", json=start)
    assert response.status_code == 202, response.text
    identifier = response.json()["id"]
    assert response.json()["state"] == "QUEUED"
    assert analyst.post("/api/v1/workflows", json=start).json()["id"] == identifier
    assert analyst.post("/api/v1/workflows", json={**start, "absolute_tolerance": "0.01"}).status_code == 409
    path = f"/api/v1/workflows/{identifier}"
    assert other.get(path).status_code == 404
    assert other.get("/api/v1/workflows").json()["items"] == []
    for state in ("EXTRACTING", "MATCHING", "INVESTIGATING", "AWAITING_REVIEW"):
        assert run_one_workflow()
        assert viewer.get(path).json()["state"] == state
    assert not run_one_workflow()
    workflow = viewer.get(path).json()
    assert workflow["comparison_id"] == comparison["id"]
    assert workflow["advisory"]["summary"].startswith("The invoice total is ₹2,000 higher")
    assert workflow["review"]["status"] == "pending"
    assert {entry["version_id"] for entry in workflow["advisory"]["citations"]} == {
        payload["invoice_version_id"], payload["po_version_id"],
    }
    assert [row["state"] for row in workflow["timeline"]] == [
        "CREATED", "QUEUED", "EXTRACTING", "MATCHING", "INVESTIGATING", "AWAITING_REVIEW",
    ]
    listed = viewer.get("/api/v1/workflows", params={"state": "AWAITING_REVIEW"})
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()["items"]] == [identifier]
    return path
