"""Durable invoice orchestration. A separate human-review service records decisions."""
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import case, func, select, text
from sqlalchemy.dialects.postgresql import insert

from .answers import explain_match
from .database import Session
from .extraction import read_extraction
from .integrity import audit, corrections_for, effective_fields
from .matching import canonical
from .matching_repository import available, create_comparison, existing
from .models import documents, extractions, jobs, review_cases, review_decisions, users, versions
from .models import workflow_executions as executions
from .models import workflow_steps as steps
from .retrieval import cite
from .reviews import queue_for_review, saved_case

ACTIVE = ("QUEUED", "EXTRACTING", "MATCHING", "INVESTIGATING")
MAX_RETRIES = 3
TRANSITIONS = {
    "CREATED": {"QUEUED"},
    "QUEUED": {"EXTRACTING", "CANCELLED"},
    "EXTRACTING": {"MATCHING", "FAILED", "CANCELLED"},
    "MATCHING": {"INVESTIGATING", "FAILED", "CANCELLED"},
    "INVESTIGATING": {"AWAITING_REVIEW", "FAILED", "CANCELLED"},
    "AWAITING_REVIEW": {"COMPLETED"},
    "FAILED": {"QUEUED"},
}


def workflow_query(org):
    invoice = versions.alias("workflow_invoice")
    po = versions.alias("workflow_po")
    return (
        select(executions, invoice.c.filename.label("invoice_filename"), po.c.filename.label("po_filename"),
               invoice.c.document_id.label("invoice_document_id"), po.c.document_id.label("po_document_id"),
               users.c.email.label("creator_email"))
        .select_from(executions.join(invoice, executions.c.invoice_version_id == invoice.c.id)
                     .outerjoin(po, func.coalesce(executions.c.po_version_id, executions.c.requested_po_version_id) == po.c.id)
                     .join(users, users.c.id == executions.c.creator_id))
        .where(executions.c.organization_id == org)
    )


def workflow_detail(db, org, identifier):
    row = db.execute(workflow_query(org).where(executions.c.id == identifier)).mappings().first()
    if row is None:
        raise HTTPException(404, "Workflow not found.")
    timeline = db.execute(select(steps.c.id, steps.c.state, steps.c.from_state, steps.c.action,
                                 steps.c.message, steps.c.created_at, users.c.email.label("actor_email"))
                          .select_from(steps.outerjoin(users, steps.c.actor_id == users.c.id))
                          .where(steps.c.workflow_id == identifier, steps.c.organization_id == org)
                          .order_by(steps.c.id)).mappings()
    visible = {key: value for key, value in row.items() if key not in {"operation_id", "next_run_at"}}
    return {**visible, "timeline": [dict(entry) for entry in timeline],
            "review": saved_case(db, org, row["comparison_id"]) if row["review_case_id"] else None}


def target(db, org, version_id, kind):
    return db.execute(select(versions.c.id, versions.c.document_id, jobs.c.status)
                      .select_from(versions.join(documents).join(jobs))
                      .where(versions.c.organization_id == org, versions.c.id == version_id,
                             documents.c.kind == kind)).mappings().first()


def append_step(db, run, state, message, action, actor_id=None, operation_id=None, from_state=None):
    db.execute(steps.insert().values(
        organization_id=run["organization_id"], workflow_id=run["id"], state=state, from_state=from_state,
        action=action, message=message, actor_id=actor_id, operation_id=operation_id,
    ))


def advance(db, run, state, message, *, action="transition", actor_id=None, operation_id=None, **values):
    before = run["state"]
    if state not in TRANSITIONS.get(before, set()):
        raise RuntimeError("Invalid workflow transition.")
    db.execute(executions.update().where(executions.c.id == run["id"]).values(
        state=state, next_run_at=func.now(), updated_at=func.now(), **values,
    ))
    append_step(db, run, state, message, action, actor_id, operation_id, from_state=before)


def start_workflow(db, current, body, request_id):
    org, actor_id = current["organization_id"], current["user_id"]
    invoice = target(db, org, body.invoice_version_id, "invoice")
    if invoice is None or (body.po_version_id and target(db, org, body.po_version_id, "purchase_order") is None):
        raise HTTPException(404, "Choose an accessible invoice and purchase order version.")
    operation = str(body.operation_id)
    values = dict(organization_id=org, creator_id=actor_id, operation_id=operation,
                  invoice_version_id=body.invoice_version_id, requested_po_version_id=body.po_version_id,
                  absolute_tolerance=body.absolute_tolerance, percentage_tolerance=body.percentage_tolerance)
    identifier = db.scalar(insert(executions).values(state="CREATED", **values).on_conflict_do_nothing(
        constraint="unique_workflow_operation",
    ).returning(executions.c.id))
    if identifier is None:
        existing_run = db.execute(executions.select().where(
            executions.c.organization_id == org, executions.c.operation_id == operation,
        )).mappings().one()
        if any(existing_run[key] != value for key, value in values.items()):
            raise HTTPException(409, "This start request identifier has already been used.")
        return workflow_detail(db, org, existing_run["id"])
    run = {"id": identifier, "organization_id": org, "state": "CREATED"}
    append_step(db, run, "CREATED", "Workflow created for this invoice version.", "created", actor_id)
    advance(db, run, "QUEUED", "Workflow queued for processing.", action="started", actor_id=actor_id)
    audit(db, current, invoice["document_id"], body.invoice_version_id, "workflow_started", identifier, request_id)
    return workflow_detail(db, org, identifier)


def command(db, current, identifier, action, operation_id, request_id):
    org, actor_id = current["organization_id"], current["user_id"]
    run = db.execute(executions.select().where(executions.c.id == identifier, executions.c.organization_id == org)
                     .with_for_update()).mappings().first()
    if run is None:
        raise HTTPException(404, "Workflow not found.")
    token = str(operation_id)
    prior = db.execute(steps.select().where(steps.c.organization_id == org, steps.c.operation_id == token)).mappings().first()
    if prior is not None:
        if (prior["workflow_id"], prior["action"], prior["actor_id"]) != (identifier, action, actor_id):
            raise HTTPException(409, "This workflow request identifier has already been used.")
        return workflow_detail(db, org, identifier)
    if action == "cancelled":
        if run["state"] not in ACTIVE:
            raise HTTPException(409, "This workflow can no longer be cancelled.")
        advance(db, run, "CANCELLED", "A workspace member cancelled this workflow.", action=action,
                actor_id=actor_id, operation_id=token)
    else:
        if run["state"] != "FAILED" or run["retry_count"] >= MAX_RETRIES:
            raise HTTPException(409, "Only a failed workflow with retries remaining can be retried.")
        advance(db, run, "QUEUED", "Workflow queued for another attempt.", action=action, actor_id=actor_id,
                operation_id=token, error=None, retry_count=run["retry_count"] + 1)
    document_id = db.scalar(select(versions.c.document_id).where(versions.c.id == run["invoice_version_id"]))
    audit(db, current, document_id, run["invoice_version_id"], "workflow_" + action, identifier, request_id)
    return workflow_detail(db, org, identifier)


def delay(db, run):
    db.execute(executions.update().where(executions.c.id == run["id"]).values(
        next_run_at=func.now() + text("interval '2 seconds'"),
    ))


def fail(db, run, problem):
    advance(db, run, "FAILED", problem, error=problem)


def check_extraction(db, run):
    org = run["organization_id"]
    required = [(run["invoice_version_id"], "invoice")]
    if po := (run["po_version_id"] or run["requested_po_version_id"]):
        required.append((po, "purchase_order"))
    waiting = False
    for version_id, kind in required:
        source = target(db, org, version_id, kind)
        if source is None or source["status"] == "failed":
            fail(db, run, f"The {kind.replace('_', ' ')} could not be read. Fix its processing and retry.")
            return
        ready = source["status"] in {"ready", "partial"} and db.scalar(
            select(extractions.c.version_id).where(extractions.c.version_id == version_id)
        )
        waiting |= not bool(ready)
    if waiting:
        delay(db, run)
    else:
        advance(db, run, "MATCHING", "Saved extraction is ready. Checking the purchase order.")


def select_po(db, run):
    org, version_id = run["organization_id"], run["invoice_version_id"]
    extraction = read_extraction(db, version_id)
    if extraction is None:
        return None
    fields = effective_fields(extraction, corrections_for(db, org, version_id))
    reference = canonical(fields["po_reference"])
    if not reference:
        return None
    vendor = canonical(fields["vendor"])
    tax_id = canonical(fields["vendor_tax_id"])
    candidates = []
    for row in available(db, org, "purchase_order"):
        if canonical(row["document_number"]) != reference:
            continue
        candidate_vendor, candidate_tax_id = canonical(row["vendor"]), canonical(row["vendor_tax_id"])
        before, after = (tax_id, candidate_tax_id) if tax_id and candidate_tax_id else (vendor, candidate_vendor)
        if before and after and before != after:
            continue
        candidates.append((row["version_id"], bool(before and after)))
    verified = [identifier for identifier, certain in candidates if certain]
    if len(verified) == 1:
        return verified[0]
    return candidates[0][0] if len(candidates) == 1 else None


def match_documents(db, run):
    if run["comparison_id"] is not None:
        advance(db, run, "INVESTIGATING", "Resuming from the saved comparison.")
        return
    po = run["po_version_id"] or run["requested_po_version_id"] or select_po(db, run)
    if po is None:
        fail(db, run, "No unique compatible PO was found. Add the matching PO and retry, or start with an explicit PO.")
        return
    comparison = create_comparison(
        db, run["organization_id"], run["creator_id"], run["invoice_version_id"], po,
        run["absolute_tolerance"], run["percentage_tolerance"], uuid4().hex,
        queue_exceptions=False,
    )
    if comparison is None:
        fail(db, run, "A selected version no longer has readable extraction. Retry after processing it.")
        return
    advance(db, run, "INVESTIGATING", "Comparison saved. Preparing evidence for finance review.",
            po_version_id=po, comparison_id=comparison["id"])


def prepare_review(db, run):
    org, identifier = run["organization_id"], run["comparison_id"]
    comparison = existing(db, org, identifier)
    if comparison is None:
        fail(db, run, "The comparison could not be loaded.")
        return
    explanation = explain_match(comparison)
    findings = [finding for finding in comparison["findings"] if finding["severity"] != "within_tolerance"]
    citations = explanation["citations"]
    if not citations:
        for finding in findings[:5]:
            for document_key, source_key in (("invoice", "invoice_source"), ("purchase_order", "po_source")):
                if source := finding[source_key]:
                    citations.append(cite(comparison[document_key], source["page_number"], source["source_text"]))
        if not citations:
            for document_key in ("invoice", "purchase_order"):
                document = comparison[document_key]
                if source := document["evidence"].get("printed_total"):
                    citations.append(cite(document, source["page_number"], source["source_text"]))
    recommendation = (
        explanation["answer"] if explanation["status"] == "answered" else
        f"The comparison found {len(findings)} item(s) to investigate." if findings else
        "The comparison found no differences outside the saved tolerances."
    )
    advisory = {"outcome": comparison["outcome"], "summary": recommendation,
                "findings": [entry["explanation"] for entry in findings[:8]], "citations": citations}
    case_id = queue_for_review(db, org, identifier)
    if case_id is None:
        case_id = db.scalar(select(review_cases.c.id).where(
            review_cases.c.organization_id == org, review_cases.c.comparison_id == identifier,
        ))
    advance(db, run, "AWAITING_REVIEW", "Evidence is ready for an authorized finance reviewer.",
            review_case_id=case_id, advisory=advisory)


def run_one_workflow():
    with Session.begin() as db:
        decision_recorded = select(review_decisions.c.id).where(
            review_decisions.c.organization_id == executions.c.organization_id,
            review_decisions.c.case_id == executions.c.review_case_id,
        ).exists()
        run = db.execute(executions.select().where(
            ((executions.c.state.in_(ACTIVE)) & (executions.c.next_run_at <= func.now())) |
            ((executions.c.state == "AWAITING_REVIEW") & decision_recorded),
        ).order_by(case((executions.c.state == "AWAITING_REVIEW", 0), else_=1),
                   executions.c.next_run_at, executions.c.id)
          .limit(1).with_for_update(of=executions, skip_locked=True)).mappings().first()
        if run is None:
            return False
        process_step(db, run)
        return True


def process_step(db, run):
    if run["state"] == "QUEUED":
        advance(db, run, "EXTRACTING", "Checking saved invoice and purchase-order text.")
    elif run["state"] == "EXTRACTING":
        check_extraction(db, run)
    elif run["state"] == "MATCHING":
        match_documents(db, run)
    elif run["state"] == "INVESTIGATING":
        prepare_review(db, run)
    else:
        advance(db, run, "COMPLETED", "An authorized finance reviewer recorded a decision.")


def progress_inline(db, org, identifier):
    """Drive one hosted workflow using its existing durable transitions."""
    for _ in range(len(ACTIVE) + 1):
        run = db.execute(executions.select().where(
            executions.c.organization_id == org, executions.c.id == identifier,
        ).with_for_update()).mappings().first()
        if run is None:
            return
        if run["state"] == "AWAITING_REVIEW":
            decided = db.scalar(select(review_decisions.c.id).where(
                review_decisions.c.organization_id == org, review_decisions.c.case_id == run["review_case_id"],
            ).limit(1))
            if decided:
                process_step(db, run)
            return
        if run["state"] not in ACTIVE:
            return
        process_step(db, run)
        if db.scalar(select(executions.c.state).where(executions.c.id == identifier)) == run["state"]:
            return
