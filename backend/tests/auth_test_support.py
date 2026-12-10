def sign_in(client, credentials):
    return client.post("/api/v1/auth/sign-in", json=credentials)
