"""Request limits and database-backed authentication throttling."""
import hashlib
from datetime import datetime, timezone

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert

from .database import Session
from .ingestion import MAX_BYTES
from .models import login_challenges, login_windows, sessions

LOGIN_WINDOW_SECONDS = 600
LOGIN_ACCOUNT_LIMIT = 8
LOGIN_ADDRESS_LIMIT = 120
UPLOAD_BODY_LIMIT = MAX_BYTES + 64 * 1024
API_BODY_LIMIT = 16 * 1024


class RequestBodyLimit:
    def __init__(self, app, prefix):
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith(self.prefix + "/") or scope["method"] not in {
            "POST", "PUT", "PATCH", "DELETE",
        }:
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        is_upload = scope["method"] == "POST" and (
            path == self.prefix + "/documents" or
            (path.startswith(self.prefix + "/documents/") and path.endswith("/versions"))
        )
        limit = UPLOAD_BODY_LIMIT if is_upload else API_BODY_LIMIT
        raw_length = Headers(scope=scope).get("content-length")
        if is_upload and raw_length is None:
            await JSONResponse({"detail": "Content length is required."}, status_code=411)(scope, receive, send)
            return
        if raw_length is not None:
            if not raw_length.isascii() or not raw_length.isdecimal() or len(raw_length) > 20:
                await JSONResponse({"detail": "Content length is invalid."}, status_code=400)(scope, receive, send)
                return
            if int(raw_length) > limit:
                await JSONResponse({"detail": "Request body exceeds the allowed size."}, status_code=413)(scope, receive, send)
                return
        consumed = 0

        async def limited_receive():
            nonlocal consumed
            message = await receive()
            if message["type"] == "http.request":
                consumed += len(message.get("body", b""))
                if consumed > limit:
                    raise HTTPException(413, "Request body exceeds the allowed size.")
            return message

        await self.app(scope, limited_receive, send)


def hashed_bucket(kind, value):
    return hashlib.sha256((kind + "\x00" + value).encode()).hexdigest()


def reserve_login(email, address, *, namespace=""):
    now = int(datetime.now(timezone.utc).timestamp())
    window = now // LOGIN_WINDOW_SECONDS
    expires = (window + 1) * LOGIN_WINDOW_SECONDS
    with Session.begin() as db:
        for kind, value, limit in (("address", address, LOGIN_ADDRESS_LIMIT), ("account", email, LOGIN_ACCOUNT_LIMIT)):
            entry = insert(login_windows).values(
                bucket=hashed_bucket(namespace + kind, value), window=window, attempts=1,
                expires_at=datetime.fromtimestamp(expires, timezone.utc),
            )
            count = db.scalar(entry.on_conflict_do_update(
                index_elements=[login_windows.c.bucket, login_windows.c.window],
                set_={"attempts": login_windows.c.attempts + 1},
                where=login_windows.c.attempts < limit,
            ).returning(login_windows.c.attempts))
            if count is None:
                return expires - now
    return None


def clear_account_window(db, email):
    db.execute(login_windows.delete().where(login_windows.c.bucket == hashed_bucket("account", email)))


def purge_expired_authentication():
    with Session.begin() as db:
        db.execute(sessions.delete().where(sessions.c.expires_at <= func.now()))
        db.execute(login_challenges.delete().where(login_challenges.c.expires_at <= func.now()))
        db.execute(login_windows.delete().where(login_windows.c.expires_at <= func.now()))
