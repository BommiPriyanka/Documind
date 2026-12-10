import hashlib
import logging
import os
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID, uuid4

from alembic.script import ScriptDirectory
from alembic.config import Config
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi import Path as ApiPath
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .access import (EMAIL, Role, accept, invite, list_access_events, list_invitations, list_members,
                     revoke_invitation, update_role)
from .accounts import passwords
from .answers import answer
from .database import STORAGE, Session
from .extraction import read_extraction, save_extraction
from .indexing import build_index, enqueue_index, index_available_pages
from .ingestion import (INLINE_LIMIT_BYTES, INLINE_LIMIT_PAGES, MAX_BYTES, MAX_PAGES, digital_pages,
                        image_set_to_pdf, ocr_pages, validate_pdf)
from .integrity import audit, correct, corrections_for, document_activity, effective_fields, effective_items, line_key, retry_processing
from .matching_repository import create_comparison, existing, suggestions
from .platform_analytics import summary as platform_summary, uploads_page as platform_uploads_page
from .platform_analytics import users_page as platform_users_page
from .models import (WORKFLOW_STATES, documents, indexing_jobs, jobs, matching_results, memberships, organizations,
                     pages, platform_admins, review_cases, review_questions, sessions, users, versions,
                     workflow_executions)
from .workflows import command as workflow_command
from .workflows import progress_inline, start_workflow, workflow_detail, workflow_query
from .retrieval import index_summary, resolve_scope, search
from .reconciliation import comparison_csv
from .reviews import (answer_question, ask_analyst, assign_case, case_query, dashboard_counts,
                      participants, record_decision, request_case, saved_case)
from .security import RequestBodyLimit, clear_account_window, reserve_login
from .storage import delete_pdf, read_pdf, uses_supabase, write_pdf

app = FastAPI(title="DocuMind AI")
PREFIX = "/api/v1"
PathId = Annotated[int, ApiPath(gt=0, le=2**63 - 1)]
COOKIE = "documind_session"
request_log = logging.getLogger("uvicorn.error").getChild("requests")
app.add_middleware(RequestBodyLimit, prefix=PREFIX)
EXPIRY = timedelta(hours=8)
DUMMY_HASH = passwords.hash(secrets.token_urlsafe())
HEAD = ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))).get_current_head()


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    return JSONResponse({"detail": "Check the supplied fields and try again."}, status_code=422)


@app.middleware("http")
async def request_controls(request: Request, call_next):
    request.state.request_id = uuid4().hex
    writes = request.method in {"POST", "PUT", "PATCH", "DELETE"}
    if writes and (request.headers.get("X-DocuMind-Request") != "1" or
                   request.headers.get("Sec-Fetch-Site") == "cross-site"):
        response = JSONResponse({"detail": "This request must come from the DocuMind workspace."}, status_code=403)
    else:
        response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    if request.url.path.startswith(PREFIX + "/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        route = request.scope.get("route")
        request_log.info("%s %s %s request_id=%s", request.method, getattr(route, "path", "unmatched"),
                         response.status_code, request.state.request_id)
    return response


@app.exception_handler(SQLAlchemyError)
async def database_error(request: Request, exc: SQLAlchemyError):
    request_log.error("Database operation failed (%s) request_id=%s", type(exc).__name__, request.state.request_id)
    return JSONResponse({"detail": "The database operation could not be completed."}, status_code=503)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def actor(request: Request):
    token = request.cookies.get(COOKIE, "")
    if len(token) != 43 or not token.isascii():
        raise HTTPException(401, "Sign in to continue.")
    with Session() as db:
        current = db.execute(
            select(sessions.c.organization_id, sessions.c.user_id, memberships.c.role, users.c.email,
                   organizations.c.personal,
                   select(platform_admins.c.user_id).where(platform_admins.c.user_id == sessions.c.user_id)
                   .exists().label("is_platform_admin"))
            .select_from(sessions.join(memberships).join(users, users.c.id == sessions.c.user_id)
                         .join(organizations, organizations.c.id == sessions.c.organization_id))
            .where(sessions.c.token_hash == token_hash(token), sessions.c.expires_at > func.now())
        ).mappings().first()
    if current is None:
        raise HTTPException(401, "Sign in to continue.")
    return current


def contributor(current=Depends(actor)):
    if current["role"] not in {"admin", "public"}:
        raise HTTPException(403, "Your workspace role cannot perform this action.")
    return current


def team_member(current=Depends(actor)):
    if current["personal"]:
        raise HTTPException(403, "This feature is available in team workspaces.")
    return current


def team_contributor(current=Depends(team_member)):
    return contributor(current)


PERSONAL_DOMAIN = "@personal.documind.invalid"
USERNAME = re.compile(r"[a-z0-9][a-z0-9_-]{2,31}")


class Signup(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=12, max_length=256)


@app.get(PREFIX + "/auth/options")
def auth_options():
    inline = os.getenv("DOCUMIND_PROCESSING_MODE") == "inline"
    return {
        "public_signup": os.getenv("DOCUMIND_PUBLIC_SIGNUP") == "1",
        "upload_limit_mib": (INLINE_LIMIT_BYTES if inline else MAX_BYTES) // (1024 * 1024),
        "upload_page_limit": INLINE_LIMIT_PAGES if inline else MAX_PAGES,
        "digital_only": inline,
    }


@app.post(PREFIX + "/auth/sign-up", status_code=201)
def sign_up(body: Signup, request: Request):
    if os.getenv("DOCUMIND_PUBLIC_SIGNUP") != "1":
        raise HTTPException(404, "Public signup is unavailable.")
    username = body.username.strip().lower()
    if not USERNAME.fullmatch(username):
        raise HTTPException(422, "Use 3–32 letters, digits, hyphens or underscores. Start with a letter or digit.")
    email = body.email.strip().lower()
    if not EMAIL.fullmatch(email) or email.endswith(PERSONAL_DOMAIN):
        raise HTTPException(422, "Enter a valid contact email address.")
    address = request.client.host if request.client else "unknown"
    if retry_after := reserve_login(username, address, namespace="signup:"):
        raise HTTPException(429, "Too many sign-up attempts. Try again later.",
                            headers={"Retry-After": str(retry_after)})
    try:
        password_hash = passwords.hash(body.password)
        with Session.begin() as db:
            user_id = db.scalar(users.insert().values(
                email=username + PERSONAL_DOMAIN, login_email=email, password_hash=password_hash,
            ).returning(users.c.id))
            org = db.scalar(organizations.insert().values(name="Personal " + uuid4().hex, personal=True)
                            .returning(organizations.c.id))
            db.execute(memberships.insert().values(organization_id=org, user_id=user_id, role="public"))
    except IntegrityError as exc:
        raise HTTPException(409, "That username or email address is already in use.") from exc
    return {"username": username}


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


@app.get(PREFIX + "/ready")
def ready():
    try:
        with Session() as db:
            revision = db.scalar(text("SELECT version_num FROM alembic_version"))
            vector = db.scalar(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
        if revision != HEAD or not vector:
            raise HTTPException(503, "Database migrations are incomplete.")
    except SQLAlchemyError:
        raise HTTPException(503, "PostgreSQL is unavailable.")
    return {"status": "ready"}


@app.post(PREFIX + "/auth/sign-in")
def sign_in(body: Credentials, request: Request, response: Response):
    email = body.email.strip().lower()
    if USERNAME.fullmatch(email):
        email += PERSONAL_DOMAIN
    retry_after = reserve_login(email, request.client.host if request.client is not None else "unknown")
    if retry_after:
        raise HTTPException(429, "Too many sign-in attempts. Try again later.",
                            headers={"Retry-After": str(retry_after)})
    session_token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    with Session.begin() as db:
        account = db.execute(select(
            users.c.id, users.c.email, users.c.password_hash,
        ).where(users.c.email == email)).mappings().first()
        try:
            passwords.verify(account["password_hash"] if account else DUMMY_HASH, body.password)
        except VerifyMismatchError:
            raise HTTPException(401, "Email or password is incorrect.")
        if account is None:
            raise HTTPException(401, "Email or password is incorrect.")
        membership = db.execute(select(
            memberships.c.organization_id, memberships.c.role, organizations.c.personal,
        ).select_from(memberships.join(
            organizations, organizations.c.id == memberships.c.organization_id,
        )).where(memberships.c.user_id == account["id"])
                                .order_by(memberships.c.organization_id).limit(1)).mappings().first()
        if membership is None:
            raise HTTPException(403, "This account has no workspace.")
        previous = request.cookies.get(COOKIE)
        if previous and len(previous) == 43 and previous.isascii():
            db.execute(sessions.delete().where(sessions.c.token_hash == token_hash(previous)))
        clear_account_window(db, account["email"])
        db.execute(sessions.insert().values(
            token_hash=token_hash(session_token), organization_id=membership["organization_id"],
            user_id=account["id"], expires_at=now + EXPIRY,
        ))
        result = {"email": account["email"], "role": membership["role"], "personal": membership["personal"]}
    response.set_cookie(COOKIE, session_token, httponly=True, samesite="strict",
                        secure=os.getenv("DOCUMIND_SECURE_COOKIE") == "1", max_age=int(EXPIRY.total_seconds()))
    return result


@app.get(PREFIX + "/auth/me")
def me(current=Depends(actor)):
    return dict(current)


def platform_admin(current=Depends(actor)):
    if not current["is_platform_admin"]:
        raise HTTPException(403, "Platform admin access is required.")
    return current


@app.get(PREFIX + "/platform-admin/summary", dependencies=[Depends(platform_admin)])
def platform_admin_summary():
    with Session() as db:
        return platform_summary(db)


@app.get(PREFIX + "/platform-admin/users", dependencies=[Depends(platform_admin)])
def platform_admin_users(
    offset: int = Query(0, ge=0, le=1_000_000),
    limit: int = Query(50, ge=1, le=100),
    query: str | None = Query(None, max_length=200),
):
    with Session() as db:
        return platform_users_page(db, offset=offset, limit=limit, query=query)


@app.get(PREFIX + "/platform-admin/uploads", dependencies=[Depends(platform_admin)])
def platform_admin_uploads(
    offset: int = Query(0, ge=0, le=1_000_000),
    limit: int = Query(50, ge=1, le=100),
    query: str | None = Query(None, max_length=200),
):
    with Session() as db:
        return platform_uploads_page(db, offset=offset, limit=limit, query=query)


@app.post(PREFIX + "/auth/sign-out", status_code=204)
def sign_out(request: Request, response: Response):
    with Session.begin() as db:
        db.execute(sessions.delete().where(sessions.c.token_hash == token_hash(request.cookies.get(COOKIE, ""))))
    response.delete_cookie(COOKIE, httponly=True, samesite="strict",
                           secure=os.getenv("DOCUMIND_SECURE_COOKIE") == "1")


def document_query(org):
    return (
        select(documents.c.id, documents.c.kind, versions.c.id.label("version_id"), versions.c.version,
               versions.c.filename, versions.c.size_bytes, versions.c.page_count, versions.c.created_at,
               jobs.c.status, jobs.c.error, jobs.c.attempts)
        .select_from(documents.join(versions).join(jobs)).where(documents.c.organization_id == org)
    )


def get_document(db, current, document_id, version_id=None):
    query = document_query(current["organization_id"]).where(documents.c.id == document_id)
    if version_id is not None:
        query = query.where(versions.c.id == version_id)
    row = db.execute(query.order_by(versions.c.version.desc()).limit(1)).mappings().first()
    if row is None:
        raise HTTPException(404, "Document not found.")
    return dict(row)


@app.get(PREFIX + "/documents")
def library(offset: int = Query(0, ge=0, le=1_000_000), q: str = Query("", max_length=160),
            kind: Literal["all", "invoice", "purchase_order"] = "all",
            sort: Literal["newest", "oldest", "filename"] = "newest", current=Depends(actor)):
    newer = versions.alias("newer")
    query = document_query(current["organization_id"]).where(
        ~select(newer.c.id).where(newer.c.document_id == versions.c.document_id,
                                  newer.c.version > versions.c.version).exists(),
    )
    if q.strip():
        query = query.where(versions.c.filename.icontains(q.strip(), autoescape=True))
    if kind != "all":
        query = query.where(documents.c.kind == kind)
    order = {
        "newest": versions.c.created_at.desc(), "oldest": versions.c.created_at.asc(),
        "filename": func.lower(versions.c.filename),
    }
    with Session() as db:
        rows = db.execute(query.order_by(order[sort], documents.c.id.desc()).offset(offset).limit(51)).mappings().all()
    return {"items": [dict(row) for row in rows[:50]], "has_more": len(rows) > 50}


@app.post(PREFIX + "/documents", status_code=201)
def upload(request: Request, file: list[UploadFile] = File(), kind: Literal["invoice", "purchase_order"] = Form(),
           current=Depends(contributor)):
    return store_upload(request, current, file, kind=kind)


@app.post(PREFIX + "/documents/{document_id}/versions", status_code=201)
def upload_revision(request: Request, document_id: PathId, file: list[UploadFile] = File(),
                    current=Depends(contributor)):
    return store_upload(request, current, file, document_id=document_id)


def store_upload(request, current, files: list[UploadFile], *, kind=None, document_id=None):
    mode = os.getenv("DOCUMIND_PROCESSING_MODE", "worker")
    if mode not in {"worker", "inline"}:
        raise HTTPException(503, "Document processing is unavailable.")
    inline = mode == "inline"
    byte_limit = INLINE_LIMIT_BYTES if inline else MAX_BYTES
    page_limit = INLINE_LIMIT_PAGES if inline else MAX_PAGES
    if not files:
        raise HTTPException(422, "Choose a PDF or one or more JPEG/PNG images.")
    if len(files) > page_limit:
        raise HTTPException(422, f"A document may contain at most {page_limit} images.")
    uploaded_files = []
    total_size = 0
    for uploaded_file in files:
        content = uploaded_file.file.read(byte_limit - total_size + 1)
        total_size += len(content)
        if total_size > byte_limit:
            raise HTTPException(413, f"Document size exceeds {byte_limit // (1024 * 1024)} MiB.")
        original_name = (uploaded_file.filename or "").replace("\\", "/").split("/")[-1]
        uploaded_files.append((original_name, content))

    is_pdf = len(uploaded_files) == 1 and (
        Path(uploaded_files[0][0]).suffix.lower() == ".pdf" or uploaded_files[0][1].startswith(b"%PDF-")
    )
    image_upload = not is_pdf
    if is_pdf:
        original_name, data = uploaded_files[0]
    elif all(Path(name).suffix.lower() in {".jpg", ".jpeg", ".png"} for name, _ in uploaded_files):
        try:
            data = image_set_to_pdf(uploaded_files, max_pages=page_limit)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        first_name = uploaded_files[0][0]
        original_name = (Path(first_name).stem or "images") + ".pdf"
    else:
        raise HTTPException(422, "Upload one PDF or a set of JPEG/PNG images; do not mix file types.")
    if len(data) > byte_limit:
        raise HTTPException(413, f"Document size exceeds {byte_limit // (1024 * 1024)} MiB.")
    try:
        page_count = validate_pdf(data, max_pages=page_limit)
        extracted_pages = (ocr_pages(data) if image_upload else digital_pages(data)) if inline else []
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    org = current["organization_id"]
    digest = hashlib.sha256(data).hexdigest()
    key = uuid4().hex + ".pdf"
    wrote_file = False
    status = ("partial" if any(row["warning"] for row in extracted_pages) else "ready") if inline else "queued"
    revision = document_id is not None
    filename = "".join(character for character in original_name if character.isprintable()).strip()[:255] or "document.pdf"
    try:
        with Session.begin() as db:
            if current["personal"]:
                db.execute(select(organizations.c.id).where(organizations.c.id == org).with_for_update())
                count = db.scalar(select(func.count()).select_from(versions).where(versions.c.organization_id == org))
                if count >= 25:
                    raise HTTPException(409, "Personal workspaces can store up to 25 document versions.")
            if revision:
                owner = db.scalar(select(documents.c.kind).where(
                    documents.c.id == document_id, documents.c.organization_id == org).with_for_update())
                if owner is None:
                    raise HTTPException(404, "Document not found.")
                kind = owner
                number = db.scalar(select(func.max(versions.c.version)).where(versions.c.document_id == document_id)) + 1
            else:
                document_id = db.scalar(documents.insert().values(
                    organization_id=org, uploader_id=current["user_id"], kind=kind).returning(documents.c.id))
                number = 1
            version_id = db.scalar(versions.insert().values(
                document_id=document_id, organization_id=org, uploader_id=current["user_id"], version=number,
                filename=filename,
                storage_key=key, sha256=digest, size_bytes=len(data), page_count=page_count,
            ).returning(versions.c.id))
            db.execute(jobs.insert().values(version_id=version_id, status=status, attempts=int(inline)))
            if inline:
                db.execute(pages.insert(), [dict(row, version_id=version_id) for row in extracted_pages])
                save_extraction(db, version_id, kind, extracted_pages)
                enqueue_index(db, version_id)
                build_index(db, version_id, org, semantic=False)
            audit(db, current, document_id, version_id, "revision_uploaded" if revision else "document_uploaded",
                  version_id, request.state.request_id)
            write_pdf(key, data)
            wrote_file = True
    except IntegrityError as exc:
        if wrote_file:
            try:
                delete_pdf(key)
            except OSError:
                request_log.warning("Could not clean up a PDF after rollback request_id=%s", request.state.request_id)
        with Session() as db:
            existing = db.execute(select(versions.c.document_id, versions.c.id, versions.c.version)
                                  .where(versions.c.organization_id == org, versions.c.sha256 == digest)).first()
        if existing is not None:
            return JSONResponse({"detail": "This document has already been uploaded.", "id": existing.document_id,
                                 "version_id": existing.id, "version": existing.version}, status_code=409)
        raise HTTPException(500, "Document could not be saved.") from exc
    except OSError as exc:
        raise HTTPException(503, "Private storage is unavailable.") from exc
    except SQLAlchemyError as exc:
        # A dropped connection during commit can leave its outcome unknown.
        # Keep the file until PostgreSQL can confirm it is unreferenced.
        raise HTTPException(503, "Could not confirm the upload. Check the library before retrying.") from exc
    return {"id": document_id, "version_id": version_id, "version": number, "status": status}


@app.get(PREFIX + "/documents/{document_id}")
def detail(document_id: PathId, version_id: int | None = Query(None, gt=0, le=2**63 - 1), current=Depends(actor)):
    with Session() as db:
        result = get_document(db, current, document_id, version_id)
        rows = db.execute(pages.select().where(pages.c.version_id == result["version_id"])
                          .order_by(pages.c.page_number)).mappings()
        page_rows = [dict(row) for row in rows]
        extraction = read_extraction(db, result["version_id"])
        corrections = corrections_for(db, current["organization_id"], result["version_id"])
        if extraction is not None:
            extraction["effective_fields"] = effective_fields(extraction, corrections)
            extraction["effective_items"] = [
                {**item, "line_key": line_key(original)}
                for item, original in zip(effective_items(extraction, corrections), extraction["items"], strict=True)
            ]
        return {**result, "pages": page_rows, "extraction": extraction, "corrections": corrections}


@app.post(PREFIX + "/documents/{document_id}/versions/{version_id}/refresh-extraction")
def refresh_extraction(request: Request, document_id: PathId, version_id: PathId, current=Depends(contributor)):
    org = current["organization_id"]
    with Session.begin() as db:
        target = db.execute(document_query(org).add_columns(versions.c.storage_key, versions.c.sha256)
                            .where(documents.c.id == document_id, versions.c.id == version_id)
                            .with_for_update(of=jobs)).mappings().first()
        if target is None:
            raise HTTPException(404, "Document version not found.")
        if target["status"] not in {"ready", "partial"}:
            raise HTTPException(409, "Wait for this version to finish processing.")
        if target["size_bytes"] > INLINE_LIMIT_BYTES or target["page_count"] > INLINE_LIMIT_PAGES:
            raise HTTPException(422, "Refreshing extraction supports PDFs up to 5 MiB and 10 pages.")
        if any(entry.get("line_key") for entry in corrections_for(db, org, version_id)):
            raise HTTPException(409, "This version has manual line-item corrections. Upload a new revision to re-extract it.")
        try:
            data = read_pdf(target["storage_key"])
            if hashlib.sha256(data).hexdigest() != target["sha256"]:
                raise HTTPException(409, "The stored PDF does not match this version.")
            extracted_pages = digital_pages(data)
        except FileNotFoundError as exc:
            raise HTTPException(404, "The original PDF could not be found in storage.") from exc
        except OSError as exc:
            raise HTTPException(503, "Private storage is unavailable.") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        for row in extracted_pages:
            db.execute(pages.update().where(pages.c.version_id == version_id,
                                           pages.c.page_number == row["page_number"]).values(
                text=row["text"], method=row["method"], warning=None))
        save_extraction(db, version_id, target["kind"], extracted_pages)
        db.execute(jobs.update().where(jobs.c.version_id == version_id).values(status="ready", error=None))
        enqueue_index(db, version_id)
        if os.getenv("DOCUMIND_PROCESSING_MODE") == "inline":
            build_index(db, version_id, org, semantic=False)
        audit(db, current, document_id, version_id, "extraction_refreshed", version_id, request.state.request_id)
    return {"status": "ready"}


@app.get(PREFIX + "/documents/{document_id}/versions/{version_id}/pdf")
def download(document_id: PathId, version_id: PathId, current=Depends(actor)):
    with Session() as db:
        row = db.execute(versions.select().where(
            versions.c.document_id == document_id, versions.c.id == version_id,
            versions.c.organization_id == current["organization_id"],
        )).mappings().first()
    if row is None:
        raise HTTPException(404, "PDF not found.")
    try:
        if uses_supabase():
            data = read_pdf(row["storage_key"])
            return Response(data, media_type="application/pdf", headers={
                "Content-Disposition": "inline; filename*=UTF-8''" + quote(row["filename"], safe=""),
            })
    except FileNotFoundError as exc:
        raise HTTPException(404, "PDF not found.") from exc
    except OSError as exc:
        raise HTTPException(503, "Private storage is unavailable.") from exc
    if not (STORAGE / row["storage_key"]).is_file():
        raise HTTPException(404, "PDF not found.")
    return FileResponse(STORAGE / row["storage_key"], media_type="application/pdf",
                        filename=row["filename"], content_disposition_type="inline")


@app.post(PREFIX + "/documents/{document_id}/retry", status_code=202)
def retry(request: Request, document_id: PathId, version_id: int | None = Query(None, gt=0, le=2**63 - 1),
          operation_id: UUID | None = None, current=Depends(contributor)):
    try:
        with Session.begin() as db:
            document = get_document(db, current, document_id, version_id)
            status = retry_processing(db, current, document_id, document["version_id"],
                                      request.state.request_id, str(operation_id) if operation_id else None)
    except IntegrityError as exc:
        raise HTTPException(409, "This retry request identifier has already been used.") from exc
    return {"status": status}


class ReceiptLine(BaseModel):
    po_position: int = Field(gt=0, le=2147483647)
    quantity: Decimal = Field(ge=0, max_digits=20, decimal_places=4)


class GoodsReceipt(BaseModel):
    reference: str = Field(min_length=1, max_length=120)
    received_on: date
    lines: list[ReceiptLine] = Field(min_length=1, max_length=5000)


class ComparisonRequest(BaseModel):
    goods_receipt: GoodsReceipt | None = None
    invoice_version_id: int = Field(gt=0, le=2**63 - 1)
    po_version_id: int = Field(gt=0, le=2**63 - 1)
    absolute_tolerance: Decimal = Field(default=Decimal("0"), ge=0, max_digits=20, decimal_places=4)
    percentage_tolerance: Decimal = Field(default=Decimal("0"), ge=0, le=100, decimal_places=4)


@app.get(PREFIX + "/matching/candidates/{invoice_id}")
def comparison_candidates(invoice_id: PathId, q: str = Query("", max_length=160),
                          offset: int = Query(0, ge=0, le=1_000_000), current=Depends(actor)):
    with Session() as db:
        source = get_document(db, current, invoice_id)
        if source["kind"] != "invoice":
            raise HTTPException(404, "Invoice not found.")
        extraction = read_extraction(db, source["version_id"])
        if extraction is None or source["status"] not in {"ready", "partial"}:
            raise HTTPException(409, "Wait for invoice extraction before comparing.")
        fields = effective_fields(extraction, corrections_for(db, current["organization_id"], source["version_id"]))
        results = suggestions(db, current["organization_id"], fields["po_reference"], fields["vendor"],
                              fields["vendor_tax_id"], q, offset)
        return {**results, "invoice_version_id": source["version_id"], "po_reference": fields["po_reference"],
                "invoice_filename": source["filename"]}


@app.get(PREFIX + "/matching")
def comparison_history(invoice_id: int | None = Query(None, gt=0, le=2**63 - 1), offset: int = Query(0, ge=0, le=1_000_000),
                       current=Depends(actor)):
    with Session() as db:
        query = select(matching_results.c.id, matching_results.c.outcome, matching_results.c.created_at,
                       matching_results.c.invoice["filename"].astext.label("invoice_filename"),
                       matching_results.c.purchase_order["filename"].astext.label("po_filename")).where(
            matching_results.c.organization_id == current["organization_id"],
        )
        if invoice_id is not None:
            query = query.where(matching_results.c.invoice_version_id.in_(select(versions.c.id).where(
                versions.c.document_id == invoice_id, versions.c.organization_id == current["organization_id"],
            )))
        rows = db.execute(query.order_by(matching_results.c.id.desc()).offset(offset).limit(51)).mappings().all()
        return {"items": [dict(row) for row in rows[:50]], "has_more": len(rows) > 50}


@app.get(PREFIX + "/matching/{identifier}")
def comparison_detail(identifier: PathId, current=Depends(actor)):
    with Session() as db:
        result = existing(db, current["organization_id"], identifier)
    if result is None:
        raise HTTPException(404, "Comparison not found.")
    return result


@app.get(PREFIX + "/matching/{identifier}/export.csv")
def export_comparison(identifier: PathId, current=Depends(actor)):
    org = current["organization_id"]
    with Session() as db:
        result = existing(db, org, identifier)
        if result is None:
            raise HTTPException(404, "Comparison not found.")
        content = comparison_csv(result, saved_case(db, org, identifier))
    return Response(content, media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="documind-comparison-{identifier}.csv"',
        "Cache-Control": "no-store",
    })


@app.post(PREFIX + "/matching", status_code=201)
def compare_and_save(request: Request, body: ComparisonRequest, current=Depends(contributor)):
    with Session.begin() as db:
        result = create_comparison(
            db, current["organization_id"], current["user_id"], body.invoice_version_id, body.po_version_id,
            body.absolute_tolerance, body.percentage_tolerance, request.state.request_id, receipt=body.goods_receipt,
            queue_exceptions=not current["personal"],
        )
    if result is None:
        raise HTTPException(404, "Choose an accessible invoice and purchase order with extracted fields.")
    return result


class CorrectionRequest(BaseModel):
    operation_id: UUID
    field: str = Field(max_length=40)
    value: str | None = Field(max_length=256)
    reason: str = Field(min_length=1, max_length=500)
    line_position: int | None = Field(default=None, gt=0, le=2147483647)
    expected_line_key: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


@app.post(PREFIX + "/documents/{document_id}/versions/{version_id}/corrections", status_code=201)
def add_correction(request: Request, document_id: PathId, version_id: PathId, body: CorrectionRequest,
                   current=Depends(contributor)):
    with Session.begin() as db:
        identifier = correct(db, current, document_id, version_id, body, request.state.request_id)
    return {"id": identifier}


@app.get(PREFIX + "/documents/{document_id}/versions")
def version_history(document_id: PathId, current=Depends(actor)):
    with Session() as db:
        get_document(db, current, document_id)
        rows = db.execute(document_query(current["organization_id"]).where(documents.c.id == document_id)
                          .order_by(versions.c.version.desc())).mappings()
        return {"items": [dict(row) for row in rows]}


@app.get(PREFIX + "/documents/{document_id}/activity")
def activity(document_id: PathId, current=Depends(actor)):
    with Session() as db:
        get_document(db, current, document_id)
        return {"items": document_activity(db, current["organization_id"], document_id)}


@app.get(PREFIX + "/overview")
def overview(current=Depends(actor)):
    with Session() as db:
        return dashboard_counts(db, current["organization_id"])


@app.get(PREFIX + "/reviews")
def review_queue(status: Literal["pending", "closed", "all"] = "pending",
                 assignment: Literal["all", "mine", "unassigned", "overdue", "questions"] = "all",
                 today: date | None = None,
                 offset: int = Query(0, ge=0, le=1_000_000), current=Depends(team_member)):
    query = case_query(current["organization_id"])
    if status == "pending":
        query = query.where(review_cases.c.status == "pending")
    elif status == "closed":
        query = query.where(review_cases.c.status != "pending")
    if assignment == "mine":
        query = query.where(review_cases.c.assigned_to == current["user_id"])
    elif assignment == "unassigned":
        query = query.where(review_cases.c.assigned_to.is_(None))
    elif assignment == "questions":
        query = query.where(select(review_questions.c.id).where(
            review_questions.c.organization_id == current["organization_id"],
            review_questions.c.case_id == review_cases.c.id,
            review_questions.c.analyst_id == current["user_id"],
            review_questions.c.answer.is_(None),
        ).exists())
    elif assignment == "overdue":
        query = query.where(review_cases.c.status == "pending",
                            review_cases.c.due_date < (today or datetime.now(timezone.utc).date()))
    with Session() as db:
        rows = db.execute(query.order_by(review_cases.c.id.desc()).offset(offset).limit(51)).mappings().all()
    return {"items": [dict(row) for row in rows[:50]], "has_more": len(rows) > 50}


@app.get(PREFIX + "/matching/{identifier}/review")
def comparison_review(identifier: PathId, current=Depends(team_member)):
    org = current["organization_id"]
    with Session() as db:
        comparison_id = db.scalar(select(matching_results.c.id).where(
            matching_results.c.organization_id == org, matching_results.c.id == identifier,
        ))
        if comparison_id is None:
            raise HTTPException(404, "Comparison not found.")
        return saved_case(db, org, comparison_id)


@app.post(PREFIX + "/matching/{identifier}/review", status_code=201)
def send_for_review(request: Request, identifier: PathId, current=Depends(team_contributor)):
    with Session.begin() as db:
        return request_case(db, current, identifier, request.state.request_id)


class DecisionRequest(BaseModel):
    operation_id: UUID
    decision: Literal["accepted", "rejected", "correction_requested"]
    reason: str = Field(min_length=1, max_length=1000)


@app.post(PREFIX + "/reviews/{identifier}/decision", status_code=201)
def decide_review(request: Request, identifier: PathId, body: DecisionRequest, current=Depends(team_member)):
    if current["role"] != "admin":
        raise HTTPException(403, "Only a workspace admin can record a decision.")
    with Session.begin() as db:
        decision = record_decision(db, current, identifier, body, request.state.request_id)
        if os.getenv("DOCUMIND_PROCESSING_MODE") == "inline":
            org = current["organization_id"]
            runs = db.scalars(select(workflow_executions.c.id).where(
                workflow_executions.c.organization_id == org,
                workflow_executions.c.review_case_id == identifier,
                workflow_executions.c.state == "AWAITING_REVIEW",
            ).order_by(workflow_executions.c.id)).all()
            for run_id in runs:
                progress_inline(db, org, run_id)
        return decision


class AssignmentRequest(BaseModel):
    assigned_to: int | None = Field(ge=1, le=9223372036854775807)
    due_date: date | None


class ReviewQuestionRequest(BaseModel):
    analyst_id: int = Field(ge=1, le=9223372036854775807)
    finding_position: int = Field(ge=1, le=2147483647)
    side: Literal["invoice", "po"]
    question: str = Field(min_length=1, max_length=2000)
    operation_id: UUID


class ReviewAnswerRequest(BaseModel):
    answer: str = Field(min_length=1, max_length=2000)


@app.get(PREFIX + "/reviews/{identifier}/participants")
def review_participants(identifier: PathId, current=Depends(team_member)):
    if current["role"] not in ("admin", "public"):
        raise HTTPException(403, "Review collaboration access required.")
    with Session() as db:
        return participants(db, current["organization_id"], identifier)


@app.patch(PREFIX + "/reviews/{identifier}/assignment")
def update_assignment(request: Request, identifier: PathId, body: AssignmentRequest, current=Depends(team_contributor)):
    with Session.begin() as db:
        return assign_case(db, current, identifier, body, request.state.request_id)


@app.post(PREFIX + "/reviews/{identifier}/questions", status_code=201)
def create_review_question(request: Request, identifier: PathId, body: ReviewQuestionRequest, current=Depends(team_member)):
    with Session.begin() as db:
        return ask_analyst(db, current, identifier, body, request.state.request_id)


@app.post(PREFIX + "/reviews/{identifier}/questions/{question_id}/answer")
def respond_to_review_question(request: Request, identifier: PathId, question_id: PathId, body: ReviewAnswerRequest,
                               current=Depends(team_member)):
    with Session.begin() as db:
        return answer_question(db, current, identifier, question_id, body, request.state.request_id)


class RagQuery(BaseModel):
    scope: Literal["document", "pair", "comparison", "organization"]
    text: str = Field(min_length=2, max_length=500)
    document_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    version_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    comparison_id: int | None = Field(default=None, gt=0, le=2**63 - 1)

    invoice_version_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    po_version_id: int | None = Field(default=None, gt=0, le=2**63 - 1)

    @model_validator(mode="after")
    def check_scope(self):
        if not self.text.strip():
            raise ValueError("Enter a question or search terms.")
        if self.scope == "pair":
            if (not self.invoice_version_id or not self.po_version_id or self.document_id is not None
                    or self.version_id is not None or self.comparison_id is not None):
                raise ValueError("Choose an invoice and purchase order.")
            return self
        if self.invoice_version_id is not None or self.po_version_id is not None:
            raise ValueError("Choose the documents for this scope.")
        valid = {
            "document": self.document_id is not None and self.comparison_id is None,
            "comparison": self.comparison_id is not None and self.document_id is None and self.version_id is None,
            "organization": self.document_id is None and self.version_id is None and self.comparison_id is None,
        }
        if not valid[self.scope]:
            raise ValueError("Choose the documents for this scope.")
        return self


@app.post(PREFIX + "/rag/search")
def search_documents(body: RagQuery, current=Depends(actor)):
    if current["personal"] and body.scope != "document":
        raise HTTPException(403, "Personal workspaces can search only an individual document.")
    org = current["organization_id"]
    with Session.begin() as db:
        scoped, _ = resolve_scope(db, org, body)
        if os.getenv("DOCUMIND_PROCESSING_MODE") == "inline":
            index_available_pages(db, scoped, org)
        mode, hits = search(db, org, scoped, body.text)
        return {"retrieval": mode, "hits": hits, "index": index_summary(db, scoped)}


@app.post(PREFIX + "/rag/ask")
def ask_documents(body: RagQuery, current=Depends(actor)):
    if current["personal"] and body.scope != "document":
        raise HTTPException(403, "Personal workspaces can ask only about an individual document.")
    org = current["organization_id"]
    with Session.begin() as db:
        scoped, comparison = resolve_scope(db, org, body)
        if os.getenv("DOCUMIND_PROCESSING_MODE") == "inline":
            index_available_pages(db, scoped, org)
        return answer(db, org, scoped, comparison, body.scope, body.text)


def indexed_version(db, org, version_id):
    record = db.execute(select(versions.c.document_id, jobs.c.status.label("processing_status"),
                               indexing_jobs.c.status, indexing_jobs.c.chunk_count,
                               indexing_jobs.c.embedding_model, indexing_jobs.c.note, indexing_jobs.c.updated_at)
                        .select_from(versions.join(jobs).outerjoin(indexing_jobs))
                        .where(versions.c.organization_id == org, versions.c.id == version_id)).mappings().first()
    if record is None:
        raise HTTPException(404, "Document version not found.")
    return dict(record)


@app.get(PREFIX + "/rag/versions/{version_id}/status")
def index_status(version_id: PathId, current=Depends(actor)):
    with Session() as db:
        return indexed_version(db, current["organization_id"], version_id)


@app.post(PREFIX + "/rag/versions/{version_id}/reindex", status_code=202)
def reindex(request: Request, version_id: PathId, current=Depends(team_contributor)):
    with Session.begin() as db:
        record = indexed_version(db, current["organization_id"], version_id)
        if record["processing_status"] not in {"ready", "partial"}:
            raise HTTPException(409, "Wait for readable pages before building the search index.")
        queued = enqueue_index(db, version_id)
        if os.getenv("DOCUMIND_PROCESSING_MODE") == "inline":
            db.execute(select(indexing_jobs.c.version_id).where(
                indexing_jobs.c.version_id == version_id).with_for_update())
            build_index(db, version_id, current["organization_id"], semantic=False)
        if queued:
            audit(db, current, record["document_id"], version_id, "search_reindexed", version_id,
                  request.state.request_id)
    return {"status": "queued"}


class WorkflowRequest(BaseModel):
    operation_id: UUID
    invoice_version_id: int = Field(gt=0, le=2**63 - 1)
    po_version_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    absolute_tolerance: Decimal = Field(default=Decimal("0"), ge=0, max_digits=20, decimal_places=4)
    percentage_tolerance: Decimal = Field(default=Decimal("0"), ge=0, le=100, decimal_places=4)


class WorkflowCommand(BaseModel):
    operation_id: UUID


@app.post(PREFIX + "/workflows", status_code=202)
def create_workflow(request: Request, body: WorkflowRequest, current=Depends(team_contributor)):
    with Session.begin() as db:
        run = start_workflow(db, current, body, request.state.request_id)
        if os.getenv("DOCUMIND_PROCESSING_MODE") == "inline":
            progress_inline(db, current["organization_id"], run["id"])
            return workflow_detail(db, current["organization_id"], run["id"])
        return run


@app.get(PREFIX + "/workflows")
def workflows(state: str = Query("all", max_length=24), offset: int = Query(0, ge=0, le=1_000_000),
              current=Depends(team_member)):
    if state not in ("all", *WORKFLOW_STATES):
        raise HTTPException(422, "Choose a valid workflow state.")
    query = workflow_query(current["organization_id"])
    columns = query.selected_columns
    query = query.with_only_columns(
        workflow_executions.c.id, workflow_executions.c.state, workflow_executions.c.updated_at,
        columns.invoice_filename, columns.po_filename,
        maintain_column_froms=True,
    )
    if state != "all":
        query = query.where(workflow_executions.c.state == state)
    with Session() as db:
        rows = db.execute(query.order_by(workflow_executions.c.id.desc()).offset(offset).limit(51)).mappings().all()
    return {"items": [dict(row) for row in rows[:50]], "has_more": len(rows) > 50}


@app.get(PREFIX + "/workflows/{identifier}")
def get_workflow(identifier: PathId, current=Depends(team_member)):
    if os.getenv("DOCUMIND_PROCESSING_MODE") == "inline":
        with Session.begin() as db:
            progress_inline(db, current["organization_id"], identifier)
            return workflow_detail(db, current["organization_id"], identifier)
    with Session() as db:
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        return workflow_detail(db, current["organization_id"], identifier)


@app.post(PREFIX + "/workflows/{identifier}/{action}", status_code=202)
def change_workflow(request: Request, identifier: PathId, action: Literal["cancel", "retry"],
                    body: WorkflowCommand, current=Depends(team_contributor)):
    action_key = "cancelled" if action == "cancel" else "retried"
    try:
        with Session.begin() as db:
            run = workflow_command(db, current, identifier, action_key, body.operation_id, request.state.request_id)
            if action == "retry" and os.getenv("DOCUMIND_PROCESSING_MODE") == "inline":
                progress_inline(db, current["organization_id"], identifier)
                return workflow_detail(db, current["organization_id"], identifier)
            return run
    except IntegrityError as exc:
        raise HTTPException(409, "This workflow request identifier has already been used.") from exc


def workspace_admin(current=Depends(actor)):
    if current["role"] != "admin":
        raise HTTPException(403, "Only a workspace admin can manage access.")
    return current


class InvitationRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    role: Role


class ActivationRequest(BaseModel):
    token: str = Field(min_length=43, max_length=43)
    password: str = Field(min_length=12, max_length=256)


class RoleRequest(BaseModel):
    role: Role


@app.get(PREFIX + "/admin/members")
def members(offset: int = Query(0, ge=0, le=1_000_000), q: str = Query("", max_length=160),
            current=Depends(workspace_admin)):
    with Session() as db:
        return list_members(db, current["organization_id"], offset, q.strip())


@app.post(PREFIX + "/admin/invitations", status_code=201)
def create_invitation(request: Request, body: InvitationRequest, current=Depends(workspace_admin)):
    with Session.begin() as db:
        return invite(db, current, body.email, body.role, request.state.request_id)


@app.post(PREFIX + "/auth/activate", status_code=201)
def activate_account(request: Request, body: ActivationRequest):
    with Session.begin() as db:
        return accept(db, body.token, body.password, request.state.request_id)


@app.patch(PREFIX + "/admin/members/{identifier}")
def set_member_role(request: Request, identifier: PathId, body: RoleRequest, current=Depends(workspace_admin)):
    with Session.begin() as db:
        return update_role(db, current, identifier, body.role, request.state.request_id)


@app.get(PREFIX + "/admin/activity")
def admin_activity(current=Depends(workspace_admin)):
    with Session() as db:
        return {"items": list_access_events(db, current["organization_id"])}


@app.get(PREFIX + "/admin/invitations")
def invitations(current=Depends(workspace_admin)):
    with Session() as db:
        return {"items": list_invitations(db, current["organization_id"])}


@app.delete(PREFIX + "/admin/invitations/{identifier}", status_code=204)
def cancel_invitation(request: Request, identifier: PathId, current=Depends(workspace_admin)):
    with Session.begin() as db:
        revoke_invitation(db, current, identifier, request.state.request_id)
