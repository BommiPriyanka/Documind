import pytest
from fastapi.testclient import TestClient

from app.accounts import create_account
from app.database import engine
from app.main import app
from app.worker import run_one_job
from auth_test_support import sign_in

from test_workflows import upload


def test_three_invoices_preserve_cumulative_po_snapshots():
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")
    auth = {"email": "po-tracking@example.test", "password": "synthetic-billing-only"}
    create_account(auth["email"], auth["password"], "Cumulative Billing Tests", "analyst")
    with TestClient(app, headers={"X-DocuMind-Request": "1"}) as client:
        assert sign_in(client, auth).status_code == 200
        po = upload(client, "purchase_order", "Purchase order PO-TRACK-1\nVendor: Example Supplies\n"
                    "100 keyboards at INR 500 each\nTotal: INR 50000")
        assert run_one_job()
        for i, (quantity, before, total, excess) in enumerate(((40, 0, 40, 0), (35, 40, 75, 0), (30, 75, 105, 5)), 1):
            invoice = upload(client, "invoice", f"Invoice INV-TRACK-{i}\nVendor: Example Supplies\n"
                             f"Purchase order PO-TRACK-1\n{quantity} keyboards at INR 500 each\n"
                             f"Total: INR {quantity * 500}")
            assert run_one_job()
            body = {"invoice_version_id": invoice, "po_version_id": po}
            response = client.post("/api/v1/matching", json=body)
            assert response.status_code == 201, response.text
            saved = response.json()
            row, = saved["po_tracking"]
            assert (row["ordered"], row["billed_before"], row["billed_now"], row["billed_total"], row["excess"]) == (
                "100", str(before), str(quantity), str(total), str(excess),
            )
            findings = [row for row in saved["findings"] if row["field"] == "cumulative_quantity"]
            assert [row["delta"] for row in findings] == (["5"] if excess else [])
            assert client.post("/api/v1/matching", json=body).json() == saved
            if i == 1:
                first = saved
        assert client.get(f"/api/v1/matching/{first['id']}").json() == first
