import pytest

from app import main
from auth_test_support import sent_codes


@pytest.fixture(autouse=True)
def capture_login_codes(monkeypatch):
    sent_codes.clear()
    monkeypatch.setattr(main, "send_login_code", lambda recipient, code: sent_codes.append((recipient, code)))
