import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlsplit

import httpx

from .database import STORAGE

logger = logging.getLogger("uvicorn.error").getChild("storage")


def uses_supabase():
    backend = os.getenv("DOCUMIND_STORAGE_BACKEND", "local")
    if backend not in {"local", "supabase"}:
        logger.warning("Private PDF storage configuration: unknown DOCUMIND_STORAGE_BACKEND")
        raise OSError("Unknown PDF storage backend.")
    return backend == "supabase"


def storage_request(method, key=None, **kwargs):
    base = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    bucket = os.getenv("SUPABASE_STORAGE_BUCKET", "").strip()
    credential = os.getenv("SUPABASE_STORAGE_KEY", "").strip()
    missing = [name for name, value in (
        ("SUPABASE_URL", base), ("SUPABASE_STORAGE_BUCKET", bucket), ("SUPABASE_STORAGE_KEY", credential),
    ) if not value]
    if missing:
        logger.warning("Supabase Storage configuration: missing %s", ", ".join(missing))
        raise OSError("Supabase Storage settings are incomplete.")
    try:
        parsed = urlsplit(base)
        valid = (parsed.scheme == "https" and parsed.hostname and not parsed.username
                 and not parsed.path and not parsed.query and not parsed.fragment)
    except ValueError:
        valid = False
    if not valid:
        logger.warning("Supabase Storage configuration: SUPABASE_URL must be an HTTPS origin")
        raise OSError("Supabase Storage project URL is invalid.")
    endpoint = f"{base}/storage/v1/object"
    if method == "GET":
        endpoint += "/authenticated"
    endpoint += "/" + quote(bucket, safe="")
    if key is not None:
        endpoint += "/" + quote(key, safe="")
    headers = {"apikey": credential}
    if not credential.startswith("sb_secret_"):
        headers["Authorization"] = "Bearer " + credential
    headers.update(kwargs.pop("headers", {}))
    try:
        response = httpx.request(method, endpoint, headers=headers, timeout=15, **kwargs)
        if method == "GET" and response.status_code == 404:
            raise FileNotFoundError
        response.raise_for_status()
        return response
    except httpx.HTTPStatusError as exc:
        logger.warning("Supabase Storage %s returned HTTP %s", method, exc.response.status_code)
        raise OSError("Supabase Storage request failed.") from None
    except httpx.RequestError as exc:
        logger.warning("Supabase Storage %s transport failure (%s)", method, type(exc).__name__)
        raise OSError("Supabase Storage request failed.") from None


def write_pdf(key: str, data: bytes) -> None:
    if uses_supabase():
        storage_request("POST", key, content=data, headers={"Content-Type": "application/pdf", "x-upsert": "false"})
        return
    STORAGE.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(dir=STORAGE, prefix=".incoming-", delete=False) as stream:
            temp_path = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temp_path.replace(STORAGE / key)
        directory_fd = os.open(STORAGE, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def read_pdf(key: str) -> bytes:
    if uses_supabase():
        return storage_request("GET", key).content
    return (STORAGE / key).read_bytes()


def delete_pdf(key: str) -> None:
    if uses_supabase():
        storage_request("DELETE", json={"prefixes": [key]})
    else:
        (STORAGE / key).unlink(missing_ok=True)
