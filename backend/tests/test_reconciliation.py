import csv
from io import StringIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.accounts import create_account
from app.database import engine
from app.main import app
from app.worker import run_one_job
from auth_test_support import sign_in

from test_workflows import upload


def test_corrected_line_receipt_and_tenant_scoped_csv():
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")
    password = "synthetic-reconciliation-test"
    headers = {"X-DocuMind-Request": "1"}
    with TestClient(app, headers=headers) as analyst, TestClient(app, headers=headers) as reviewer, \
            TestClient(app, headers=headers) as outside:
        for client, role, organization in (
            (analyst, "analyst", "Reconciliation"), (reviewer, "reviewer", "Reconciliation"),
            (outside, "viewer", "Outside Reconciliation"),
        ):
            email = f"reconciliation-{role}@example.test"
            create_account(email, password, organization, role)
            assert sign_in(client, {"email": email, "password": password}).status_code == 200
        po = upload(analyst, "purchase_order", "Purchase order PO-REC-1\nVendor: Example Supplies\n"
                    "10 keyboards at INR 500 each\nTotal: INR 5000")
        assert run_one_job()
        invoice = upload(analyst, "invoice", "Invoice INV-REC-1\nVendor: Example Supplies\n"
                         "Purchase order PO-REC-1\n10 keyboards at INR 500 each\nTotal: INR 5000")
        assert run_one_job()
        baseline_body = {"invoice_version_id": invoice, "po_version_id": po}
        baseline = analyst.post("/api/v1/matching", json=baseline_body).json()
        path = f"/api/v1/documents/{baseline['invoice']['id']}"
        document = analyst.get(path).json()
        item, = document["extraction"]["effective_items"]
        correction_path = f"{path}/versions/{invoice}/corrections"
        correction = {"operation_id": str(uuid4()), "field": "quantity", "value": "9",
                      "line_position": item["position"], "expected_line_key": item["line_key"],
                      "reason": "Verified nine units with the supplier."}
        assert reviewer.post(correction_path, json=correction).status_code == 403
        assert analyst.post(correction_path, json={**correction, "expected_line_key": "0" * 64}).status_code == 409
        corrected = analyst.post(correction_path, json=correction)
        assert corrected.status_code == 201, corrected.text
        assert analyst.post(correction_path, json=correction).json() == corrected.json()
        document = analyst.get(path).json()
        assert document["extraction"]["items"][0]["quantity"] == "10.0000"
        assert document["extraction"]["effective_items"][0]["quantity"] == "9.0000"
        assert document["corrections"][0]["original_evidence"]["quantity"] == "10.0000"
        assert any(event["action"] == "line_item_corrected" for event in analyst.get(path + "/activity").json()["items"])
        assert analyst.get(f"/api/v1/matching/{baseline['id']}").json()["invoice"]["items"][0]["quantity"] == "10.0000"

        body = {**baseline_body, "goods_receipt": {"reference": "=GRN-1", "received_on": "2026-12-01",
                "lines": [{"po_position": 1, "quantity": "8"}]}}
        compared = analyst.post("/api/v1/matching", json=body)
        assert compared.status_code == 201, compared.text
        result = compared.json()
        received, = result["goods_receipt"]["lines"]
        assert (received["ordered"], received["billed_total"], received["received"], received["billed_minus_received"]) == (
            "10", "9", "8", "1",
        )
        assert any(row["field"] == "goods_receipt_quantity" for row in result["findings"])
        assert analyst.post("/api/v1/matching", json=body).json() == result
        match_path = f"/api/v1/matching/{result['id']}"
        case = reviewer.get(match_path + "/review").json()
        assert case["status"] == "pending"
        decision = {"operation_id": str(uuid4()), "decision": "correction_requested", "reason": "Confirm delivery."}
        assert reviewer.post(f"/api/v1/reviews/{case['id']}/decision", json=decision).status_code == 201
        assert outside.get(match_path + "/export.csv").status_code == 404
        exported = reviewer.get(match_path + "/export.csv")
        assert exported.status_code == 200, exported.text
        rows = list(csv.DictReader(StringIO(exported.text)))
        assert any(row["decision"] == "correction_requested" and row["details"] == "Confirm delivery." for row in rows)
        assert any(row["receipt_reference"] == "'=GRN-1" and row["received_quantity"] == "8" for row in rows)
