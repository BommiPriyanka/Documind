"""Tenant-scoped keyword and semantic retrieval plus source citations."""
import re
from collections import defaultdict
from decimal import Decimal
from functools import reduce
from operator import add

from fastapi import HTTPException
from sqlalchemy import case, func, literal_column, or_, select

from .embeddings import EmbeddingUnavailable, local_embedder
from .matching import compare
from .matching_repository import existing, snapshot
from .models import document_chunks, documents, indexing_jobs, jobs, versions

STOP_WORDS = frozenset(
    "a an and are as at be by can could did do does for from had has have how i in is it me of on or our "
    "please show tell than that the their this to was were what when where which who why will with would you "
    "invoice invoices order orders document documents selected page pages mention mentions mentioned say says".split()
)
IDENTIFIER = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:[-/][A-Za-z0-9]+)+\b")
TOKEN = re.compile(r"[\w]+(?:[-/][\w]+)*", re.UNICODE)
LIMIT = 12


def terms(text):
    return list(dict.fromkeys(
        token for token in TOKEN.findall(text.casefold()) if token not in STOP_WORDS and len(token) > 1
    ))[:16]


def visible_versions(org):
    return (
        select(versions.c.id.label("version_id"), versions.c.document_id, versions.c.filename,
               versions.c.version, documents.c.kind)
        .select_from(versions.join(documents)).where(versions.c.organization_id == org)
    )


def resolve_scope(db, org, scope):
    visible = visible_versions(org)
    comparison = None
    if scope.scope == "comparison":
        comparison = existing(db, org, scope.comparison_id)
        if comparison is None:
            raise HTTPException(404, "Comparison not found.")
        selected = [comparison[key]["version_id"] for key in ("invoice", "purchase_order")]
        visible = visible.where(versions.c.id.in_(selected))
    elif scope.scope == "pair":
        invoice = snapshot(db, org, "invoice", scope.invoice_version_id)
        po = snapshot(db, org, "purchase_order", scope.po_version_id)
        if invoice is None or po is None:
            raise HTTPException(404, "Choose an accessible invoice and purchase order with extracted fields.")
        outcome, findings = compare(invoice, po, Decimal(0), Decimal(0))
        comparison = {"invoice": invoice, "purchase_order": po, "outcome": outcome, "findings": findings}
        visible = visible.where(versions.c.id.in_((scope.invoice_version_id, scope.po_version_id)))
    elif scope.scope == "document":
        visible = visible.where(versions.c.document_id == scope.document_id)
        if scope.version_id is not None:
            visible = visible.where(versions.c.id == scope.version_id)
    if scope.scope == "organization" or (scope.scope == "document" and scope.version_id is None):
        next_version = versions.alias("next_version")
        visible = visible.where(~select(next_version.c.id).where(
            next_version.c.document_id == versions.c.document_id, next_version.c.version > versions.c.version,
        ).exists())
    scoped = visible.subquery()
    if scope.scope != "organization" and not db.scalar(select(scoped.c.version_id).limit(1)):
        raise HTTPException(404, "Document version not found.")
    return scoped, comparison


def index_summary(db, scoped):
    records = db.execute(select(
        func.coalesce(indexing_jobs.c.status, case(
            (jobs.c.status == "failed", "failed"), else_="queued",
        )).label("index_state"), func.count(),
    ).select_from(scoped.join(jobs, jobs.c.version_id == scoped.c.version_id)
                  .outerjoin(indexing_jobs, indexing_jobs.c.version_id == scoped.c.version_id))
      .group_by("index_state"))
    statuses = dict(records.all())
    return {
        "indexed": statuses.get("ready", 0) + statuses.get("keyword_only", 0),
        "semantic": statuses.get("ready", 0),
        "pending": statuses.get("queued", 0),
        "unavailable": statuses.get("empty", 0) + statuses.get("failed", 0),
    }


def cite(document, page, quote):
    return {
        "document_id": document["document_id"] if "document_id" in document else document["id"],
        "version_id": document["version_id"], "filename": document["filename"],
        "page": page, "quote": quote,
    }


def search(db, org, scoped, question):
    base = select(document_chunks.c.id, scoped.c.document_id, scoped.c.version_id, scoped.c.filename,
                  document_chunks.c.page_number, document_chunks.c.source_text).select_from(
        document_chunks.join(scoped, document_chunks.c.version_id == scoped.c.version_id),
    ).where(document_chunks.c.organization_id == org)
    key_terms = terms(question)
    if re.search(r"\b(?:PO|purchase order)\b", question, re.I):
        key_terms = list(dict.fromkeys([*key_terms, "po", "purchase order"]))
    references = [term for term in key_terms if IDENTIFIER.fullmatch(term) and any(c.isdigit() for c in term)]
    references = references[:6]
    patterns = [rf"(?<![[:alnum:]_/-]){re.escape(ref)}(?![[:alnum:]_/-])" for ref in references]
    keyword_rows = []
    if key_terms:
        queries = [func.plainto_tsquery(literal_column("'simple'"), token) for token in key_terms]
        query = reduce(lambda left, right: left.op("||")(right), queries)
        keyword_match = document_chunks.c.keywords.op("@@")(query)
        substrings = [document_chunks.c.source_text.op("~*")(pattern) for pattern in patterns]
        matched_terms = [case((document_chunks.c.keywords.op("@@")(token_query), 1), else_=0)
                         for token_query in queries]
        rank = 4 * reduce(add, matched_terms) + func.ts_rank_cd(document_chunks.c.keywords, query)
        if substrings:
            rank = rank + reduce(add, (case((hit, 8), else_=0) for hit in substrings))
        keyword_rows = db.execute(base.where(or_(keyword_match, *substrings)).order_by(
            rank.desc(), document_chunks.c.id,
        ).limit(LIMIT)).mappings().all()

    semantic_rows = []
    mode = "keyword"
    if question.strip() and db.scalar(
        select(indexing_jobs.c.version_id)
        .select_from(scoped.join(indexing_jobs, scoped.c.version_id == indexing_jobs.c.version_id))
        .where(indexing_jobs.c.embedding_model.is_not(None)).limit(1)
    ):
        try:
            with local_embedder() as embedder:
                if embedder is not None:
                    [vector] = embedder.encode([question])
                    distance = document_chunks.c.embedding.cosine_distance(vector)
                    semantic_rows = db.execute(base.where(
                        document_chunks.c.embedding_model == embedder.version,
                        document_chunks.c.embedding.is_not(None),
                        distance <= 0.72,
                    ).order_by(distance, document_chunks.c.id).limit(LIMIT)).mappings().all()
                    mode = "hybrid"
        except EmbeddingUnavailable:
            mode = "keyword_fallback"

    scores = defaultdict(float)
    hits = {}
    for weight, rows in ((1.2, keyword_rows), (1.0, semantic_rows)):
        for position, row in enumerate(rows, 1):
            identifier = row["id"]
            scores[identifier] += weight / (20 + position)
            hits[identifier] = row
            if any(re.search(rf"(?<![\w/-]){re.escape(ref)}(?![\w/-])", row["source_text"], re.I)
                   for ref in references):
                scores[identifier] += .2
    ordered = (hits[identifier] for identifier in sorted(scores, key=lambda key: (-scores[key], key)))
    return mode, [cite(row, row["page_number"], row["source_text"]) for row in ordered][:LIMIT]
