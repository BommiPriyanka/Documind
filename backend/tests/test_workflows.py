from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import workflows
from app.accounts import create_account
from app.database import Session, engine
from app.main import app
from app.models import review_cases, workflow_executions, workflow_steps
from app.worker import run_one_job
from auth_test_support import sign_in


def upload(client, kind, text):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((60, 60), text)
        data = pdf.tobytes()
    response = client.post("/api/v1/documents", data={"kind": kind},
                           files={"file": (f"{kind}.pdf", data, "application/pdf")})
    assert response.status_code == 201, response.text
    return response.json()["version_id"]


def test_missing_po_retry_cancel_concurrent_claim_and_rollback(monkeypatch):
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")
    auth = {"email": "workflow@example.test", "password": "synthetic-workflow-only"}
    create_account(auth["email"], auth["password"], "Workflow Tests", "analyst")
    with TestClient(app, headers={"X-DocuMind-Request": "1"}) as client:
        assert sign_in(client, auth).status_code == 200
        version = upload(client, "invoice", "Invoice INV-WF-9\nVendor: Example Supplies\n"
                         "Purchase order PO-WF-9\n2 keyboards at INR 500 each\nTotal: INR 1000")
        body = {"invoice_version_id": version, "operation_id": str(uuid4())}
        response = client.post("/api/v1/workflows", json=body)
        assert response.status_code == 202
        identifier = response.json()["id"]
        path = f"/api/v1/workflows/{identifier}"
        assert workflows.run_one_workflow()
        # The workflow reaches extraction before its upload was processed.
        assert workflows.run_one_workflow()
        assert client.get(path).json()["state"] == "EXTRACTING"
        assert not workflows.run_one_workflow()
        assert run_one_job()
        with Session.begin() as db:
            db.execute(workflow_executions.update().where(workflow_executions.c.id == identifier)
                       .values(next_run_at=func.now()))
        assert workflows.run_one_workflow()
        assert workflows.run_one_workflow()
        assert client.get(path).json()["state"] == "FAILED"

        po = upload(client, "purchase_order", "Purchase order PO-WF-9\nVendor: Example Supplies\n"
                    "2 keyboards at INR 500 each\nTotal: INR 1000")
        assert run_one_job()
        retry = {"operation_id": str(uuid4())}
        assert client.post(path + "/retry", json=retry).status_code == 202
        assert client.post(path + "/retry", json=retry).json()["retry_count"] == 1
        assert client.post(path + "/retry", json={"operation_id": str(uuid4())}).status_code == 409
        for _ in range(3):
            assert workflows.run_one_workflow()
        assert client.get(path).json()["state"] == "INVESTIGATING"
        real = workflows.prepare_review

        def interrupted(db, run):
            real(db, run)
            raise RuntimeError("Synthetic interruption after writing review")

        with monkeypatch.context() as patch:
            patch.setattr(workflows, "prepare_review", interrupted)
            with pytest.raises(RuntimeError, match="Synthetic interruption"):
                workflows.run_one_workflow()
        unfinished = client.get(path).json()
        assert unfinished["state"] == "INVESTIGATING"
        assert unfinished["advisory"] is None
        assert unfinished["review"] is None
        with Session() as db:
            assert not db.scalar(select(review_cases.c.id).where(review_cases.c.comparison_id == unfinished["comparison_id"]))

        with ThreadPoolExecutor(max_workers=2) as workers:
            completed = list(workers.map(lambda _: workflows.run_one_workflow(), range(2)))
        assert sorted(completed) == [False, True]
        awaiting = client.get(path).json()
        assert awaiting["state"] == "AWAITING_REVIEW"
        assert awaiting["review"]["status"] == "pending"
        assert awaiting["comparison_id"] == unfinished["comparison_id"]
        assert awaiting["po_version_id"] == po
        assert client.post(path + "/cancel", json={"operation_id": str(uuid4())}).status_code == 409
        with Session() as db:
            assert db.scalar(select(func.count()).select_from(workflow_steps).where(
                workflow_steps.c.workflow_id == identifier, workflow_steps.c.state == "AWAITING_REVIEW",
            )) == 1

        created = client.post("/api/v1/workflows", json={
            **body, "po_version_id": po, "operation_id": str(uuid4()),
        }).json()
        cancel = f"/api/v1/workflows/{created['id']}/cancel"
        operation = {"operation_id": str(uuid4())}
        assert client.post(cancel, json=operation).json()["state"] == "CANCELLED"
        assert client.post(cancel, json=operation).json()["state"] == "CANCELLED"
        assert not workflows.run_one_workflow()


def test_hosted_workflow_reaches_review_and_completes_without_worker(monkeypatch):
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")
    monkeypatch.setenv("DOCUMIND_PROCESSING_MODE", "inline")
    organization = str(uuid4())
    headers = {"X-DocuMind-Request": "1"}
    with TestClient(app, headers=headers) as analyst, TestClient(app, headers=headers) as reviewer:
        for client, role in ((analyst, "analyst"), (reviewer, "reviewer")):
            auth = {"email": f"{uuid4()}@example.test", "password": "synthetic-workflow-only"}
            create_account(auth["email"], auth["password"], organization, role)
            assert client.post("/api/v1/auth/sign-in", json=auth).status_code == 200
        invoice = upload(analyst, "invoice", "Invoice INV-891\nVendor: Example Supplies\nTotal: INR 6000")
        po = upload(analyst, "purchase_order", "Purchase order PO-891\nVendor: Example Supplies\nTotal: INR 5000")
        payload = {"operation_id": str(uuid4()), "invoice_version_id": invoice, "po_version_id": po}
        response = analyst.post("/api/v1/workflows", json=payload)
        assert response.status_code == 202, response.text
        run = response.json()
        assert run["state"] == "AWAITING_REVIEW"
        assert run["comparison_id"] and run["review_case_id"]
        duplicate = analyst.post("/api/v1/workflows", json=payload).json()
        assert duplicate["id"] == run["id"]
        assert duplicate["timeline"] == run["timeline"]
        url = f"/api/v1/reviews/{run['review_case_id']}/decision"
        decision = {"operation_id": str(uuid4()), "decision": "correction_requested", "reason": "Verify totals"}
        assert analyst.post(url, json=decision).status_code == 403
        assert reviewer.post(url, json=decision).status_code == 201
        listing = analyst.get("/api/v1/workflows?state=COMPLETED").json()
        assert listing["items"][0]["id"] == run["id"]
