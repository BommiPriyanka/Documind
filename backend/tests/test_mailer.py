import json
from email.message import EmailMessage

import pytest

from app import mailer


def test_login_code_uses_resend_api_when_key_is_configured(monkeypatch):
    monkeypatch.setenv("DOCUMIND_SMTP_FROM", "DocuMind <no-reply@example.com>")
    monkeypatch.setenv("DOCUMIND_RESEND_API_KEY", "test-api-key")
    monkeypatch.setenv("DOCUMIND_SMTP_HOST", "unused")
    calls = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self):
            return b'{"id":"test-id"}'

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        return Response()

    monkeypatch.setattr(mailer, "urlopen", fake_urlopen)
    mailer.send_login_code("analyst@example.com", "123456")

    request, timeout = calls[0]
    assert request.full_url == mailer.RESEND_API_URL
    assert request.method == "POST"
    assert request.get_header("Authorization") == "Bearer test-api-key"
    assert request.get_header("Content-type") == "application/json"
    assert timeout == 10
    assert json.loads(request.data) == {
        "from": "DocuMind <no-reply@example.com>",
        "to": ["analyst@example.com"],
        "subject": "Your DocuMind sign-in code",
        "text": (
            "Your DocuMind sign-in code is 123456.\n\n"
            "It expires in 10 minutes. If you did not request this code, you can ignore this message."
        ),
    }


def test_login_code_uses_local_smtp_when_resend_key_is_absent(monkeypatch):
    monkeypatch.delenv("DOCUMIND_RESEND_API_KEY", raising=False)
    monkeypatch.setenv("DOCUMIND_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("DOCUMIND_SMTP_PORT", "1025")
    monkeypatch.setenv("DOCUMIND_SMTP_STARTTLS", "0")
    monkeypatch.setenv("DOCUMIND_SMTP_FROM", "DocuMind <no-reply@documind.local>")
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ("127.0.0.1", 1025, 10)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def send_message(self, message: EmailMessage):
            sent.append(message)

    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    mailer.send_login_code("analyst@example.com", "123456")

    assert len(sent) == 1
    assert sent[0]["To"] == "analyst@example.com"
    assert "123456" in sent[0].get_content()


def test_login_code_rejects_missing_sender(monkeypatch):
    monkeypatch.delenv("DOCUMIND_SMTP_FROM", raising=False)
    monkeypatch.setenv("DOCUMIND_RESEND_API_KEY", "test-api-key")

    with pytest.raises(RuntimeError, match="Email delivery is not configured"):
        mailer.send_login_code("analyst@example.com", "123456")
