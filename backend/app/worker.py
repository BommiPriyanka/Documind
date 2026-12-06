import logging
import time

import pymupdf
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from .database import STORAGE, Session
from .extraction import save_extraction
from .indexing import enqueue_index, run_one_index_job
from .ingestion import extract_page
from .llm_extraction import assist_headers
from .models import documents, extractions, jobs, pages, versions
from .security import purge_expired_authentication
from .storage import read_pdf, uses_supabase
from .workflows import run_one_workflow

logger = logging.getLogger(__name__)


def run_one_job() -> bool:
    # The row lock is the claim. A stopped worker rolls back this transaction,
    # returning the job to its previous state without exposing incomplete writes.
    with Session.begin() as db:
        job = db.execute(
            select(jobs, versions.c.storage_key, documents.c.kind).select_from(jobs.join(versions).join(documents))
            .where(jobs.c.status == "queued").order_by(jobs.c.created_at, jobs.c.version_id)
            .limit(1).with_for_update(of=jobs, skip_locked=True)
        ).mappings().first()
        if job is None:
            # Existing uploads already have durable page text. Backfill without rereading their PDFs.
            existing = db.execute(
                select(jobs.c.version_id, documents.c.kind)
                .select_from(jobs.join(versions).join(documents).outerjoin(
                    extractions, extractions.c.version_id == jobs.c.version_id,
                ))
                .where(jobs.c.status.in_(["ready", "partial"]), extractions.c.version_id.is_(None))
                .order_by(jobs.c.version_id).limit(1).with_for_update(of=jobs, skip_locked=True)
            ).mappings().first()
            if existing is None:
                return False
            persist_fields(db, existing)
            return True
        version = job["version_id"]
        update = jobs.update().where(jobs.c.version_id == version)
        db.execute(update.values(status="processing", attempts=jobs.c.attempts + 1))
        done = set(db.scalars(select(pages.c.page_number)
                             .where(pages.c.version_id == version, pages.c.warning.is_(None))))
        try:
            key = job["storage_key"]
            pdf = (pymupdf.open(stream=read_pdf(key), filetype="pdf") if uses_supabase()
                   else pymupdf.open(STORAGE / key))
            with pdf:
                for page in pdf:
                    number = page.number + 1
                    if number in done:
                        continue
                    try:
                        text, method, warning = extract_page(page)
                    except RuntimeError:
                        text, method, warning = "", "native", "The page could not be read."
                    values = dict(text=text.replace("\x00", ""), method=method, warning=warning)
                    db.execute(insert(pages).values(version_id=version, page_number=number, **values)
                               .on_conflict_do_update(index_elements=[pages.c.version_id, pages.c.page_number],
                                                      set_=values))
        except (OSError, RuntimeError):
            db.execute(update.values(status="failed", error="The stored PDF could not be processed."))
            return True
        warnings = persist_fields(db, job)
        db.execute(update.values(status="partial" if warnings else "ready", error=None))
        return True


def persist_fields(db, job):
    version = job["version_id"]
    page_rows = db.execute(pages.select().where(pages.c.version_id == version)
                           .order_by(pages.c.page_number)).mappings().all()
    save_extraction(db, version, job["kind"], page_rows, assist=assist_headers)
    enqueue_index(db, version)
    return any(row["warning"] for row in page_rows)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logger.info("DocuMind worker started")
    next_cleanup = 0
    while True:
        try:
            if time.monotonic() >= next_cleanup:
                purge_expired_authentication()
                next_cleanup = time.monotonic() + 600
            processed = run_one_job()
            indexed = run_one_index_job()
            ran_workflow = run_one_workflow()
            if not processed and not indexed and not ran_workflow:
                time.sleep(1)
        except Exception as exc:
            logger.error("Worker transaction failed (%s); job will be retried", type(exc).__name__)
            time.sleep(5)
