from pathlib import Path

import httpx
import pytest
import pymupdf
from fastapi.testclient import TestClient

from app import storage
from app.accounts import create_account
from app.database import engine
from app.main import app
from auth_test_support import sign_in

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def test_hosted_upload_processes_digital_text_and_protects_original(monkeypatch):
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")
    for key, value in {
        "DOCUMIND_STORAGE_BACKEND": "supabase", "DOCUMIND_PROCESSING_MODE": "inline",
        "SUPABASE_URL": "https://storage.example.test", "SUPABASE_STORAGE_BUCKET": "private",
        "SUPABASE_STORAGE_KEY": "synthetic-test-credential",
    }.items():
        monkeypatch.setenv(key, value)
    objects = {}
    reject_writes = False

    def fake_storage(request):
        assert request.headers["Authorization"] == "Bearer synthetic-test-credential"
        key = request.url.path.rsplit("/", 1)[-1]
        if request.method == "POST":
            if reject_writes:
                return httpx.Response(503)
            assert request.url.path.startswith("/storage/v1/object/private/")
            objects[key] = request.content
            return httpx.Response(200)
        assert request.method == "GET"
        assert request.url.path.startswith("/storage/v1/object/authenticated/private/")
        return httpx.Response(200, content=objects[key])

    with httpx.Client(transport=httpx.MockTransport(fake_storage)) as remote:
        monkeypatch.setattr(storage.httpx, "request", remote.request)
        headers = {"X-DocuMind-Request": "1"}
        with TestClient(app, headers=headers) as analyst, TestClient(app, headers=headers) as other:
            for client, name in ((analyst, "Owner"), (other, "Other")):
                auth = {"email": f"hosted-{name.lower()}@example.test", "password": "synthetic-upload-only"}
                create_account(auth["email"], auth["password"], "Hosted Test " + name, "public")
                assert sign_in(client, auth).status_code == 200

            def upload(fixture, kind):
                data = (FIXTURES / fixture).read_bytes()
                return analyst.post("/api/v1/documents", data={"kind": kind},
                                    files={"file": (fixture, data, "application/pdf")})

            reject_writes = True
            assert upload("INV-1001-digital.pdf", "invoice").status_code == 503
            assert analyst.get("/api/v1/documents").json()["items"] == []
            reject_writes = False

            uploaded = upload("INV-1001-digital.pdf", "invoice")
            assert uploaded.status_code == 201, uploaded.text
            document = uploaded.json()
            assert document["status"] == "ready"
            path = f"/api/v1/documents/{document['id']}"
            detail = analyst.get(path).json()
            assert detail["pages"][1]["method"] == "native"
            assert "12000" in detail["pages"][1]["text"]
            assert detail["extraction"]["fields"]["document_number"] == "INV-1001"
            pdf = path + f"/versions/{document['version_id']}/pdf"
            assert other.get(pdf).status_code == 404
            assert analyst.get(pdf).content == (FIXTURES / "INV-1001-digital.pdf").read_bytes()
            refresh = path + f"/versions/{document['version_id']}/refresh-extraction"
            assert other.post(refresh).status_code == 404
            response = analyst.post(refresh)
            assert response.status_code == 200, response.text
            assert analyst.get(path).json()["extraction"]["fields"]["document_number"] == "INV-1001"
            assert upload("INV-1001-digital.pdf", "invoice").status_code == 409

            scanned = upload("PO-9001-scanned.pdf", "purchase_order")
            assert scanned.status_code == 422
            assert "needs OCR" in scanned.json()["detail"]
            assert len(objects) == 1

            with pymupdf.open() as invoice:
                page = invoice.new_page()
                for label, value, x in (
                    ("DESCRIPTION", "Consultation", 40), ("QTY", "4 hrs", 220),
                    ("RATE", "$125.00", 320), ("AMOUNT", "$500.00", 430),
                ):
                    page.insert_text((x, 100), label)
                    page.insert_text((x, 120), value)
                for text, x in (("Website design", 40), ("1", 220), ("$850.00", 320), ("$850.00", 430)):
                    page.insert_text((x, 140), text)
                data = invoice.tobytes()
            response = analyst.post("/api/v1/documents", data={"kind": "invoice"},
                                    files={"file": ("mixed-units.pdf", data, "application/pdf")})
            assert response.status_code == 201, response.text
            record = response.json()
            mixed_path = f"/api/v1/documents/{record['id']}"
            refreshed = analyst.post(mixed_path + f"/versions/{record['version_id']}/refresh-extraction")
            assert refreshed.status_code == 200, refreshed.text
            items = analyst.get(mixed_path).json()["extraction"]["items"]
            assert [item["unit_of_measure"] for item in items] == ["hour", None]

            images = []
            for extension, number in (("png", "INV-IMAGE-1001"), ("jpeg", "INV-IMAGE-1002")):
                with pymupdf.open() as source:
                    page = source.new_page()
                    page.insert_text((50, 80), f"Invoice Number: {number}", fontsize=28)
                    images.append((f"{number}.{extension}",
                                   page.get_pixmap(matrix=pymupdf.Matrix(3, 3)).tobytes(extension),
                                   f"image/{'png' if extension == 'png' else 'jpeg'}"))
            response = analyst.post("/api/v1/documents", data={"kind": "invoice"},
                                    files=[("file", image) for image in images])
            assert response.status_code == 201, response.text
            image_record = response.json()
            image_path = f"/api/v1/documents/{image_record['id']}"
            image_detail = analyst.get(image_path).json()
            assert image_record["status"] == "ready"
            assert len(image_detail["pages"]) == 2
            assert [page["method"] for page in image_detail["pages"]] == ["ocr", "ocr"]
            assert "INV-IMAGE-1001" in image_detail["pages"][0]["text"]
            assert "INV-IMAGE-1002" in image_detail["pages"][1]["text"]
            revision = analyst.post(f"{image_path}/versions", files=[("file", images[0])])
            assert revision.status_code == 201, revision.text
            latest = analyst.get(image_path).json()
            assert latest["version"] == 2
            assert len(latest["pages"]) == 1
            assert latest["pages"][0]["method"] == "ocr"
            mixed = analyst.post("/api/v1/documents", data={"kind": "invoice"}, files=[
                ("file", ("invoice.pdf", (FIXTURES / "INV-1001-digital.pdf").read_bytes(), "application/pdf")),
                ("file", images[0]),
            ])
            assert mixed.status_code == 422
