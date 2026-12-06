import hashlib
import json
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from .extraction import CURRENCIES, DATE_FIELDS, LABELED, MONEY_FIELDS, read_extraction
from .models import audit_events, documents, field_corrections, jobs, users, versions

CORRECTABLE = (set(LABELED) | {"document_number", "po_reference"}) - {"calculated_total"}


def audit(db, current, document_id, version_id, action, record_id, request_id, operation_id=None):
    db.execute(audit_events.insert().values(
        organization_id=current["organization_id"], actor_id=current["user_id"],
        document_id=document_id, version_id=version_id, action=action,
        record_id=record_id, request_id=request_id, operation_id=operation_id,
    ))


LINE_FIELDS = {"quantity", "sku", "unit_price"}


def correction_value(field, value, *, line=False):
    if field not in (LINE_FIELDS if line else CORRECTABLE):
        raise HTTPException(422, "This field cannot be corrected.")
    if value is None:
        return None
    value = value.strip()
    if not value or any(ord(character) < 32 for character in value):
        raise HTTPException(422, "Enter a value or explicitly clear the field.")
    try:
        if field in MONEY_FIELDS or field in {"quantity", "unit_price"}:
            if len(value) > 25 or "e" in value.lower():
                raise ValueError
            number = Decimal(value)
            if not number.is_finite() or abs(number) >= Decimal("1e16") or number.as_tuple().exponent < -4:
                raise ValueError
            if line and number < 0:
                raise ValueError
            return format(number.quantize(Decimal("0.0001")), "f")
        if field in DATE_FIELDS:
            return date.fromisoformat(value).isoformat()
        if field == "currency":
            value = value.upper()
            if len(value) != 3 or value not in CURRENCIES.values():
                raise ValueError
    except (ValueError, InvalidOperation):
        raise HTTPException(422, "Enter a valid amount, ISO date, or supported 3-letter currency.") from None
    return value


def corrections_for(db, org, version_id):
    rows = db.execute(
        select(field_corrections.c.id, field_corrections.c.field, field_corrections.c.previous_value,
               field_corrections.c.corrected_value, field_corrections.c.reason, field_corrections.c.created_at,
               field_corrections.c.original_evidence, field_corrections.c.line_key, users.c.email.label("actor_email"))
        .select_from(field_corrections.join(users, field_corrections.c.actor_id == users.c.id))
        .where(field_corrections.c.organization_id == org, field_corrections.c.version_id == version_id)
        .order_by(field_corrections.c.id.desc())
    ).mappings()
    return [{key: value for key, value in row.items() if key != "line_key" or value is not None} for row in rows]


def line_key(item):
    return hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()


def effective_items(extraction, corrections):
    by_key = {}
    for correction in reversed(corrections):
        if key := correction.get("line_key"):
            by_key.setdefault(key, {})[correction["field"]] = correction["corrected_value"]
    return [dict(item, **by_key.get(line_key(item), {})) for item in extraction["items"]]


def effective_fields(extraction, corrections):
    fields = dict(extraction["fields"])
    for row in reversed(corrections):
        if not row.get("line_key"):
            fields[row["field"]] = row["corrected_value"]
    # A previously computed total is tied to its original inputs.
    if any(row["field"] in MONEY_FIELDS for row in corrections):
        fields["calculated_total"] = None
    return fields


def correct(db, current, document_id, version_id, body, request_id):
    org = current["organization_id"]
    field = body.field
    position = body.line_position
    value = correction_value(field, body.value, line=position is not None)
    reason = body.reason.strip()
    if not reason or "\x00" in reason:
        raise HTTPException(422, "A reason for the correction is required.")
    operation = str(body.operation_id)
    # Serialize with the extraction worker and other writers before reading the previous value.
    target = db.execute(select(jobs.c.status).select_from(jobs.join(versions).join(documents)).where(
        versions.c.id == version_id, versions.c.document_id == document_id, documents.c.organization_id == org,
    ).with_for_update(of=jobs)).scalar()
    if target is None:
        raise HTTPException(404, "Document version not found.")
    extraction = read_extraction(db, version_id)
    if extraction is None or target not in {"ready", "partial"}:
        raise HTTPException(409, "Wait for extraction before correcting fields.")
    corrections = corrections_for(db, org, version_id)
    key = None
    if position is None:
        previous = effective_fields(extraction, corrections)[field]
        original = extraction["evidence"].get(field)
    else:
        original = next((item for item in extraction["items"] if item["position"] == position), None)
        if original is None:
            raise HTTPException(404, "Extracted line not found.")
        key = line_key(original)
        if key != body.expected_line_key:
            raise HTTPException(409, "The extracted line changed. Refresh the document and try again.")
        previous = next(item[field] for item in effective_items(extraction, corrections) if item["position"] == position)
    identifier = db.scalar(insert(field_corrections).values(
        organization_id=org, actor_id=current["user_id"], version_id=version_id, operation_id=operation,
        field=field, previous_value=previous, corrected_value=value, reason=reason,
        original_evidence=original, line_key=key,
    ).on_conflict_do_nothing(constraint="unique_correction_operation").returning(field_corrections.c.id))
    if identifier is None:
        existing = db.execute(field_corrections.select().where(
            field_corrections.c.organization_id == org, field_corrections.c.operation_id == operation,
        )).mappings().one()
        if (existing["version_id"], existing["field"], existing["corrected_value"], existing["reason"],
                existing["actor_id"], existing["line_key"]) != (version_id, field, value, reason, current["user_id"], key):
            raise HTTPException(409, "This correction request identifier has already been used.")
        return existing["id"]
    audit(db, current, document_id, version_id, "line_item_corrected" if key else "field_corrected", identifier, request_id)
    return identifier


def retry_processing(db, current, document_id, version_id, request_id, operation_id):
    # Lock the one job before checking its replay token and attempting requeue.
    status = db.scalar(select(jobs.c.status).where(jobs.c.version_id == version_id).with_for_update())
    if operation_id is not None:
        previous = db.execute(audit_events.select().where(
            audit_events.c.organization_id == current["organization_id"],
            audit_events.c.operation_id == operation_id,
        )).mappings().first()
        if previous is not None:
            if (previous["action"], previous["version_id"], previous["actor_id"]) != (
                "processing_retried", version_id, current["user_id"],
            ):
                raise HTTPException(409, "This retry request identifier has already been used.")
            return status
    result = db.execute(jobs.update().where(
        jobs.c.version_id == version_id, jobs.c.status.in_(("partial", "failed")), jobs.c.attempts < 3,
    ).values(status="queued", error=None))
    if result.rowcount != 1:
        raise HTTPException(409, "This document cannot be retried.")
    audit(db, current, document_id, version_id, "processing_retried", version_id, request_id, operation_id)
    return "queued"


def document_activity(db, org, document_id):
    rows = db.execute(select(audit_events.c.id, audit_events.c.action, audit_events.c.created_at,
                             audit_events.c.request_id, audit_events.c.record_id, audit_events.c.version_id,
                             users.c.email.label("actor_email"), versions.c.version)
                      .select_from(audit_events.join(users, audit_events.c.actor_id == users.c.id)
                                   .join(versions, audit_events.c.version_id == versions.c.id))
                      .where(audit_events.c.organization_id == org, audit_events.c.document_id == document_id)
                      .order_by(audit_events.c.id.desc()).limit(50)).mappings()
    return [dict(row) for row in rows]
