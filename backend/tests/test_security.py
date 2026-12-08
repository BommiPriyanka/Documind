import json
import logging
import re
from datetime import datetime, timezone

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.accounts import create_account
from app.database import Session, engine
from app.ingestion import MAX_BYTES, MAX_PAGES
from app.main import COOKIE, app, token_hash
from app.models import login_windows, sessions
from app.security import API_BODY_LIMIT, LOGIN_ACCOUNT_LIMIT, purge_expired_authentication
from auth_test_support import sent_codes, sign_in

PREFIX = "/api/v1"
HEADERS = {"X-DocuMind-Request": "1"}


def isolated():
    if not engine.url.database.startswith("documind_test_"):
        pytest.skip("Select a fresh migrated documind_test_* PostgreSQL database.")


def test_request_headers_are_safe_and_private_query_text_is_not_logged(caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error.requests")
    with TestClient(app, headers=HEADERS) as client:
        response = client.get(PREFIX + "/documents", params={"q": "synthetic-private-query-marker"})
        assert response.status_code == 401
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
        identifier = response.headers["X-Request-ID"]
        assert re.fullmatch(r"[a-f0-9]{32}", identifier)
        assert identifier in caplog.text
        assert "synthetic-private-query-marker" not in caplog.text
        cross_site = client.post(PREFIX + "/auth/sign-in", headers={"Sec-Fetch-Site": "cross-site"},
                                 json={"email": "nobody@example.test", "password": "ignored"})
        assert cross_site.status_code == 403
        denied = TestClient(app).post(PREFIX + "/auth/sign-out")
        assert denied.status_code == 403
        assert denied.headers["X-Request-ID"] != identifier


def test_json_and_pdf_size_limits_are_checked_before_persistence():
    def json_chunks():
        yield json.dumps({"email": "nobody@example.test", "password": "unused"}).encode()
        yield b" " * API_BODY_LIMIT

    isolated()
    auth = {"email": "limits@example.test", "password": "synthetic-limits-only"}
    create_account(auth["email"], auth["password"], "Security Limits", "analyst")
    with TestClient(app, headers=HEADERS) as client:
        assert client.post(PREFIX + "/auth/sign-in", content=json_chunks(),
                           headers={"Content-Type": "application/json"}).status_code == 413
        assert sign_in(client, auth).status_code == 200
        with pymupdf.open() as pdf:
            for _ in range(MAX_PAGES + 1):
                pdf.new_page()
            many_pages = pdf.tobytes()
        huge_pdf = b"%PDF-1.7\n" + b" " * MAX_BYTES
        for data, code in ((many_pages, 422), (huge_pdf, 413)):
            result = client.post(PREFIX + "/documents", data={"kind": "invoice"},
                                 files={"file": ("limit-fixture.pdf", data, "application/pdf")})
            assert result.status_code == code
            assert result.headers["X-Request-ID"]
        assert client.get(PREFIX + "/documents").json()["items"] == []
        assert client.get(PREFIX + "/documents/9223372036854775808").status_code == 422


def test_cookie_rotation_expiry_revocation_and_https_flags(monkeypatch):
    isolated()
    monkeypatch.setenv("DOCUMIND_SECURE_COOKIE", "1")
    auth = {"email": "session@example.test", "password": "synthetic-session-only"}
    create_account(auth["email"], auth["password"], "Security Sessions", "viewer")
    with TestClient(app, headers=HEADERS, base_url="https://testserver") as client:
        first = sign_in(client, auth)
        assert first.status_code == 200
        header = first.headers["Set-Cookie"].lower()
        assert all(value in header for value in ("httponly", "secure", "samesite=strict", "max-age=28800"))
        previous = client.cookies.get(COOKIE)
        assert sign_in(client, auth).status_code == 200
        current = client.cookies.get(COOKIE)
        assert current != previous
        with TestClient(app, cookies={COOKIE: previous}, base_url="https://testserver") as replay:
            assert replay.get(PREFIX + "/auth/me").status_code == 401
        with Session.begin() as db:
            db.execute(sessions.update().where(sessions.c.token_hash == token_hash(current))
                       .values(expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc)))
        assert client.get(PREFIX + "/auth/me").status_code == 401
        purge_expired_authentication()
        with Session() as db:
            assert db.scalar(select(sessions.c.token_hash).where(sessions.c.token_hash == token_hash(current))) is None
        assert sign_in(client, auth).status_code == 200
        active_token = client.cookies.get(COOKIE)
        assert client.post(PREFIX + "/auth/sign-out").status_code == 204
        with TestClient(app, cookies={COOKIE: active_token}, base_url="https://testserver") as signed_out:
            assert signed_out.get(PREFIX + "/auth/me").status_code == 401


def test_sign_in_requires_a_one_time_email_code_before_creating_a_session():
    isolated()
    auth = {"email": "otp@example.test", "password": "synthetic-otp-test"}
    create_account(auth["email"], auth["password"], "Email Verification", "analyst")
    with TestClient(app, headers=HEADERS) as client:
        started = client.post(PREFIX + "/auth/sign-in", json=auth)
        assert started.status_code == 202
        assert started.json()["stage"] == "verify_code"
        assert client.cookies.get(COOKIE) is None
        assert client.get(PREFIX + "/auth/me").status_code == 401

        code = sent_codes[-1][1]
        assert code not in started.text
        wrong_code = "999999" if code != "999999" else "888888"
        body = {"challenge": started.json()["challenge"], "code": wrong_code}
        assert client.post(PREFIX + "/auth/verify-login", json=body).status_code == 401

        verified = client.post(PREFIX + "/auth/verify-login", json={**body, "code": code})
        assert verified.status_code == 200
        assert verified.headers["Set-Cookie"]
        assert client.get(PREFIX + "/auth/me").status_code == 200
        assert client.post(PREFIX + "/auth/verify-login", json={**body, "code": code}).status_code == 401


def test_login_throttle_survives_clients_and_stores_only_bucket_hashes():
    isolated()
    auth = {"email": "throttle@example.test", "password": "synthetic-throttle-only"}
    create_account(auth["email"], auth["password"], "Security Throttle", "analyst")
    with TestClient(app, headers=HEADERS) as client:
        for _ in range(LOGIN_ACCOUNT_LIMIT):
            denied = client.post(PREFIX + "/auth/sign-in", json={**auth, "password": "incorrect"})
            assert denied.status_code == 401
    with TestClient(app, headers=HEADERS) as another_client:
        blocked = another_client.post(PREFIX + "/auth/sign-in", json=auth)
        assert blocked.status_code == 429
        assert 0 < int(blocked.headers["Retry-After"]) <= 600
    with Session() as db:
        windows = db.execute(select(login_windows)).mappings().all()
    assert any(row["attempts"] == LOGIN_ACCOUNT_LIMIT for row in windows)
    assert all(re.fullmatch(r"[a-f0-9]{64}", row["bucket"]) for row in windows)
