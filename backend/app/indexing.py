"""Build searchable, page-scoped chunks from committed page text."""
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from .database import Session
from .embeddings import BATCH_SIZE, EmbeddingUnavailable, local_embedder
from .models import document_chunks, indexing_jobs, jobs, pages, versions

CHUNK_SIZE = 760
OVERLAP = 100
MAX_EMBEDDING_CHUNKS = 256


def chunk_page(text):
    start = 0
    while start < len(text):
        end = min(start + CHUNK_SIZE, len(text))
        if end < len(text):
            boundary = max(text.rfind("\n", start + CHUNK_SIZE // 2, end),
                           text.rfind(" ", start + CHUNK_SIZE // 2, end))
            if boundary > start:
                end = boundary
        fragment = text[start:end]
        if source := fragment.strip():
            yield {
                "start_offset": start + (len(fragment) - len(fragment.lstrip())),
                "end_offset": start + len(fragment.rstrip()),
                "source_text": source,
            }
        if end == len(text):
            break
        start = end - OVERLAP


def enqueue_index(db, version_id):
    result = db.execute(insert(indexing_jobs).values(version_id=version_id, status="queued").on_conflict_do_update(
        index_elements=[indexing_jobs.c.version_id], set_={"status": "queued", "note": None, "updated_at": func.now()},
        where=indexing_jobs.c.status != "queued",
    ))
    return result.rowcount > 0


def run_one_index_job():
    with Session.begin() as db:
        job = db.execute(
            select(indexing_jobs.c.version_id, versions.c.organization_id)
            .select_from(indexing_jobs.join(versions))
            .where(indexing_jobs.c.status == "queued").order_by(indexing_jobs.c.version_id)
            .limit(1).with_for_update(of=indexing_jobs, skip_locked=True)
        ).mappings().first()
        if job is None:
            return False
        build_index(db, job["version_id"], job["organization_id"])
        return True


def build_index(db, version_id, organization_id, *, semantic=True):
    rows = db.execute(select(pages.c.page_number, pages.c.text)
                      .where(pages.c.version_id == version_id).order_by(pages.c.page_number))
    chunks = [
        dict(chunk, organization_id=organization_id, version_id=version_id,
             page_number=page, position=position)
        for page, source in rows for position, chunk in enumerate(chunk_page(source), 1)
    ]
    model = None
    embeddings = []
    note = None
    if chunks and semantic:
        try:
            with local_embedder() as embedder:
                if embedder is not None:
                    model = embedder.version
                    preferred = sorted(chunks, key=lambda row: (row["position"], row["page_number"]))
                    preferred = preferred[:MAX_EMBEDDING_CHUNKS]
                    for offset in range(0, len(preferred), BATCH_SIZE):
                        embeddings.extend(embedder.encode([
                            row["source_text"] for row in preferred[offset:offset + BATCH_SIZE]
                        ]))
                    for chunk, vector in zip(preferred, embeddings):
                        chunk.update(embedding=vector, embedding_model=model)
                    if len(preferred) < len(chunks):
                        note = "The remaining passages are available through keyword search."
                else:
                    note = "Local semantic indexing is disabled."
        except EmbeddingUnavailable:
            model = None
            note = "The local embedding model was unavailable. Keyword search is ready."
    db.execute(document_chunks.delete().where(document_chunks.c.version_id == version_id))
    for offset in range(0, len(chunks), MAX_EMBEDDING_CHUNKS):
        fields = [dict(embedding=None, embedding_model=None) | chunk
                  for chunk in chunks[offset:offset + MAX_EMBEDDING_CHUNKS]]
        db.execute(document_chunks.insert(), fields)
    status = ("ready" if model else "keyword_only") if chunks else "empty"
    db.execute(indexing_jobs.update().where(indexing_jobs.c.version_id == version_id).values(
        status=status, chunk_count=len(chunks), note=note,
        embedding_model=model, updated_at=func.now(),
    ))


def index_available_pages(db, scoped, org):
    enqueue_candidates = select(scoped.c.version_id).select_from(
        scoped.join(jobs, jobs.c.version_id == scoped.c.version_id)
        .outerjoin(indexing_jobs, indexing_jobs.c.version_id == scoped.c.version_id)
    ).where(jobs.c.status.in_(("ready", "partial")), indexing_jobs.c.version_id.is_(None)).limit(8)
    for version_id in db.scalars(enqueue_candidates).all():
        enqueue_index(db, version_id)
    pending = db.scalars(select(indexing_jobs.c.version_id).select_from(
        indexing_jobs.join(scoped, indexing_jobs.c.version_id == scoped.c.version_id)
        .join(jobs, jobs.c.version_id == scoped.c.version_id)
    ).where(indexing_jobs.c.status == "queued", jobs.c.status.in_(("ready", "partial")))
        .order_by(indexing_jobs.c.version_id).limit(8).with_for_update(of=indexing_jobs, skip_locked=True)).all()
    for version_id in pending:
        build_index(db, version_id, org, semantic=False)
