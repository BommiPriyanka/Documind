"""Queue and record advisory, human finance decisions."""
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from .integrity import audit
from .models import documents, jobs, matching_discrepancies, matching_results, memberships, review_cases, review_decisions, review_questions, users, versions

assignee = users.alias("assigned_reviewer")
question_author = users.alias("question_author")
question_analyst = users.alias("question_analyst")

REVIEW_OUTCOMES = ("discrepancy", "insufficient")


def case_query(org):
    return (
        select(review_cases.c.id, review_cases.c.comparison_id, review_cases.c.status, review_cases.c.created_at,
               matching_results.c.outcome, matching_results.c.invoice["filename"].astext.label("invoice_filename"),
               matching_results.c.purchase_order["filename"].astext.label("po_filename"),
               users.c.email.label("requested_by"), review_cases.c.assigned_to, review_cases.c.due_date,
               assignee.c.email.label("assigned_email"))
        .select_from(review_cases.join(matching_results).outerjoin(users, users.c.id == review_cases.c.requested_by)
                     .outerjoin(assignee, assignee.c.id == review_cases.c.assigned_to))
        .where(review_cases.c.organization_id == org)
    )


def queue_for_review(db, org, comparison_id, requested_by=None):
    return db.scalar(insert(review_cases).values(
        organization_id=org, comparison_id=comparison_id, status="pending", requested_by=requested_by,
    ).on_conflict_do_nothing(index_elements=[review_cases.c.comparison_id]).returning(review_cases.c.id))


def saved_case(db, org, comparison_id):
    row = db.execute(case_query(org).where(review_cases.c.comparison_id == comparison_id)).mappings().first()
    if row is None:
        return None
    history = db.execute(
        select(review_decisions.c.id, review_decisions.c.decision, review_decisions.c.reason,
               review_decisions.c.created_at, users.c.email.label("reviewer_email"))
        .select_from(review_decisions.join(users, users.c.id == review_decisions.c.reviewer_id))
        .where(review_decisions.c.organization_id == org, review_decisions.c.case_id == row["id"])
    ).mappings()
    questions = db.execute(
        select(review_questions.c.id, review_questions.c.created_at, review_questions.c.finding_position,
               review_questions.c.citation, review_questions.c.question, review_questions.c.answer,
               review_questions.c.answered_at, question_author.c.email.label("reviewer_email"),
               question_analyst.c.email.label("analyst_email"))
        .select_from(review_questions.join(question_author, question_author.c.id == review_questions.c.reviewer_id)
                     .join(question_analyst, question_analyst.c.id == review_questions.c.analyst_id))
        .where(review_questions.c.organization_id == org, review_questions.c.case_id == row["id"])
        .order_by(review_questions.c.id)
    ).mappings()
    return {**row, "decisions": [dict(entry) for entry in history], "questions": [dict(entry) for entry in questions]}


def request_case(db, current, comparison_id, request_id):
    org = current["organization_id"]
    comparison = db.execute(select(matching_results.c.id, matching_results.c.invoice_version_id,
                                   matching_results.c.invoice["id"].astext.label("document_id"))
                            .where(matching_results.c.organization_id == org,
                                   matching_results.c.id == comparison_id)).mappings().first()
    if comparison is None:
        raise HTTPException(404, "Comparison not found.")
    created = queue_for_review(db, org, comparison_id, current["user_id"])
    if created is not None:
        audit(db, current, int(comparison["document_id"]), comparison["invoice_version_id"],
              "review_requested", created, request_id)
    return saved_case(db, org, comparison_id)


def record_decision(db, current, identifier, body, request_id):
    org = current["organization_id"]
    role = db.scalar(select(memberships.c.role).where(
        memberships.c.organization_id == org, memberships.c.user_id == current["user_id"],
    ).with_for_update(read=True))
    if role != "reviewer":
        raise HTTPException(403, "Only a finance reviewer can record a decision.")
    case = db.execute(review_cases.select().where(
        review_cases.c.id == identifier, review_cases.c.organization_id == org,
    ).with_for_update()).mappings().first()
    if case is None:
        raise HTTPException(404, "Review case not found.")
    operation = str(body.operation_id)
    reason = body.reason.strip()
    if not reason or "\x00" in reason:
        raise HTTPException(422, "Enter a reason for your decision.")
    prior = db.execute(review_decisions.select().where(
        review_decisions.c.organization_id == org, review_decisions.c.operation_id == operation,
    )).mappings().first()
    if prior is not None:
        if (prior["case_id"], prior["reviewer_id"], prior["decision"], prior["reason"]) != (
            identifier, current["user_id"], body.decision, reason,
        ):
            raise HTTPException(409, "This decision request identifier has already been used.")
        return saved_case(db, org, case["comparison_id"])
    if case["status"] != "pending":
        raise HTTPException(409, "A finance reviewer has already decided this case.")
    decision_id = db.scalar(insert(review_decisions).values(
        organization_id=org, case_id=identifier, reviewer_id=current["user_id"],
        operation_id=operation, decision=body.decision, reason=reason,
    ).on_conflict_do_nothing(constraint="unique_review_operation").returning(review_decisions.c.id))
    if decision_id is None:
        raise HTTPException(409, "This decision request identifier has already been used.")
    db.execute(review_cases.update().where(review_cases.c.id == identifier).values(status=body.decision))
    sources = db.execute(select(matching_results.c.invoice_version_id, matching_results.c.po_version_id)
                         .where(matching_results.c.id == case["comparison_id"])).one()
    for document_id, version_id in db.execute(select(versions.c.document_id, versions.c.id)
                                             .where(versions.c.id.in_(tuple(sources)))):
        audit(db, current, document_id, version_id, "review_decided", decision_id, request_id)
    return saved_case(db, org, case["comparison_id"])


def dashboard_counts(db, org):
    return dict(db.execute(select(
        select(func.count()).select_from(documents).where(documents.c.organization_id == org)
        .scalar_subquery().label("documents"),
        select(func.count()).select_from(jobs.join(versions)).where(
            versions.c.organization_id == org, jobs.c.status.in_(("queued", "processing")),
        ).scalar_subquery().label("processing_jobs"),
        select(func.count()).select_from(matching_results).where(
            matching_results.c.organization_id == org, matching_results.c.outcome == "discrepancy",
        ).scalar_subquery().label("discrepancies"),
        select(func.count()).select_from(review_cases).where(
            review_cases.c.organization_id == org, review_cases.c.status == "pending",
        ).scalar_subquery().label("pending_reviews"),
    )).mappings().one())


def locked_case(db, org, identifier):
    case = db.execute(select(review_cases).where(review_cases.c.organization_id == org,
                                                 review_cases.c.id == identifier)
                      .with_for_update()).mappings().first()
    if case is None:
        raise HTTPException(404, "Review case not found.")
    return case


def require_role(db, org, user_id, role, status=403):
    actual = db.scalar(select(memberships.c.role).where(memberships.c.organization_id == org,
                                                        memberships.c.user_id == user_id).with_for_update(read=True))
    if actual != role:
        raise HTTPException(status, f"A workspace {role} is required.")


def participants(db, org, identifier):
    if db.scalar(select(review_cases.c.id).where(review_cases.c.organization_id == org,
                                                 review_cases.c.id == identifier)) is None:
        raise HTTPException(404, "Review case not found.")
    return [dict(row) for row in db.execute(
        select(users.c.id, users.c.email, memberships.c.role)
        .select_from(memberships.join(users, users.c.id == memberships.c.user_id))
        .where(memberships.c.organization_id == org, memberships.c.role.in_(("reviewer", "analyst")))
        .order_by(users.c.email)
    ).mappings()]


def review_audit(db, current, case, event, entry_id, request_id):
    invoice, version = db.execute(select(matching_results.c.invoice, matching_results.c.invoice_version_id)
                                  .where(matching_results.c.id == case["comparison_id"])).one()
    audit(db, current, invoice["id"], version, event, entry_id, request_id)


def assign_case(db, current, identifier, body, request_id):
    org = current["organization_id"]
    if body.assigned_to is not None:
        require_role(db, org, body.assigned_to, "reviewer", 422)
    case = locked_case(db, org, identifier)
    if case["status"] != "pending":
        raise HTTPException(409, "Only pending cases can be assigned.")
    if (case["assigned_to"], case["due_date"]) != (body.assigned_to, body.due_date):
        db.execute(review_cases.update().where(review_cases.c.id == identifier)
                   .values(assigned_to=body.assigned_to, due_date=body.due_date))
        review_audit(db, current, case, "review_assignment_changed", identifier, request_id)
    return saved_case(db, org, case["comparison_id"])


def review_text(value):
    text = value.strip()
    if not text or "\x00" in text:
        raise HTTPException(422, "Enter valid text for the case history.")
    return text


def ask_analyst(db, current, identifier, body, request_id):
    org, user = current["organization_id"], current["user_id"]
    require_role(db, org, user, "reviewer")
    require_role(db, org, body.analyst_id, "analyst", 422)
    case = locked_case(db, org, identifier)
    result = db.execute(select(matching_results.c.invoice, matching_results.c.purchase_order,
                               matching_discrepancies.c.detail)
                        .join(matching_discrepancies)
                        .where(matching_results.c.id == case["comparison_id"],
                               matching_discrepancies.c.position == body.finding_position)).mappings().first()
    if result is None or not (source := result["detail"].get(body.side + "_source")):
        raise HTTPException(422, "Select a finding with a saved citation.")
    document = result["invoice" if body.side == "invoice" else "purchase_order"]
    citation = {"document_id": document["id"], "version_id": document["version_id"],
                "filename": document["filename"], "page": source["page_number"], "quote": source["source_text"]}
    values = dict(case_id=identifier, reviewer_id=user, analyst_id=body.analyst_id,
                  finding_position=body.finding_position, citation=citation, question=review_text(body.question))
    operation = str(body.operation_id)
    prior = db.execute(select(review_questions).where(review_questions.c.organization_id == org,
                       review_questions.c.operation_id == operation)).mappings().first()
    if prior is not None:
        if any(prior[key] != value for key, value in values.items()):
            raise HTTPException(409, "This question request identifier has already been used.")
    else:
        if case["status"] != "pending":
            raise HTTPException(409, "Only pending cases can receive new questions.")
        entry = db.scalar(insert(review_questions).values(organization_id=org, operation_id=operation, **values)
                          .on_conflict_do_nothing(constraint="unique_review_question_operation")
                          .returning(review_questions.c.id))
        if entry is None:
            raise HTTPException(409, "This question request identifier has already been used.")
        review_audit(db, current, case, "review_question_asked", entry, request_id)
    return saved_case(db, org, case["comparison_id"])


def answer_question(db, current, identifier, question_id, body, request_id):
    org, user = current["organization_id"], current["user_id"]
    require_role(db, org, user, "analyst")
    case = locked_case(db, org, identifier)
    question = db.execute(select(review_questions).where(review_questions.c.organization_id == org,
                          review_questions.c.case_id == identifier, review_questions.c.id == question_id))
    entry = question.mappings().first()
    if entry is None:
        raise HTTPException(404, "Question not found.")
    if entry["analyst_id"] != user:
        raise HTTPException(403, "Only the addressed analyst can answer this question.")
    answer = review_text(body.answer)
    if entry["answer"] is None:
        db.execute(review_questions.update().where(review_questions.c.id == question_id)
                   .values(answer=answer, answered_at=func.now()))
        review_audit(db, current, case, "review_question_answered", question_id, request_id)
    elif entry["answer"] != answer:
        raise HTTPException(409, "This question already has a response.")
    return saved_case(db, org, case["comparison_id"])
