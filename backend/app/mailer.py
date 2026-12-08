import os
import smtplib
from email.message import EmailMessage


def send_login_code(recipient: str, code: str) -> None:
    host = os.getenv("DOCUMIND_SMTP_HOST", "").strip()
    sender = os.getenv("DOCUMIND_SMTP_FROM", "").strip()
    if not host or not sender:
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
