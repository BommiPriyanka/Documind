import json
import os
import smtplib
from email.message import EmailMessage
from urllib.request import Request, urlopen

RESEND_API_URL = "https://api.resend.com/emails"


def _send_with_resend(recipient: str, code: str, sender: str, api_key: str) -> None:
    payload = json.dumps({
        "from": sender,
        "to": [recipient],
        "subject": "Your DocuMind sign-in code",
        "text": (
            f"Your DocuMind sign-in code is {code}.\n\n"
            "It expires in 10 minutes. If you did not request this code, you can ignore this message."
        ),
    }).encode("utf-8")
    request = Request(
        RESEND_API_URL,
        data=payload,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=10) as response:
        if not 200 <= response.status < 300:
            raise RuntimeError(f"Resend returned HTTP {response.status}.")
        response.read()


def send_login_code(recipient: str, code: str) -> None:
    sender = os.getenv("DOCUMIND_SMTP_FROM", "").strip()
    if not sender:
        raise RuntimeError("Email delivery is not configured.")

    api_key = os.getenv("DOCUMIND_RESEND_API_KEY", "").strip()
    if api_key:
        _send_with_resend(recipient, code, sender, api_key)
        return

    host = os.getenv("DOCUMIND_SMTP_HOST", "").strip()
    if not host:
        raise RuntimeError("Email delivery is not configured.")

    port = int(os.getenv("DOCUMIND_SMTP_PORT", "587"))
    message = EmailMessage()
    message["Subject"] = "Your DocuMind sign-in code"
    message["From"] = sender
    message["To"] = recipient
    message.set_content(
        f"Your DocuMind sign-in code is {code}.\n\n"
        "It expires in 10 minutes. If you did not request this code, you can ignore this message."
    )

    with smtplib.SMTP(host, port, timeout=10) as smtp:
        if os.getenv("DOCUMIND_SMTP_STARTTLS", "1") == "1":
            smtp.starttls()
        username = os.getenv("DOCUMIND_SMTP_USERNAME", "")
        if username:
            smtp.login(username, os.getenv("DOCUMIND_SMTP_PASSWORD", ""))
        smtp.send_message(message)
