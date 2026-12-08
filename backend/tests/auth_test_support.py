sent_codes: list[tuple[str, str]] = []


def sign_in(client, credentials):
    started = client.post("/api/v1/auth/sign-in", json=credentials)
    if started.status_code != 202:
        return started
    step = started.json()
    if step["stage"] == "collect_email":
        email = credentials.get("contact_email")
        if not email:
            return started
        enrolled = client.post("/api/v1/auth/email/enroll", json={
            "challenge": step["challenge"], "email": email,
        })
        if enrolled.status_code != 202:
            return enrolled
        step = enrolled.json()
    _, code = sent_codes.pop()
    return client.post("/api/v1/auth/verify-login", json={
        "challenge": step["challenge"], "code": code,
    })
