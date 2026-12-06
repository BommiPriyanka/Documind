"""Tenant-scoped persistence for versioned comparison snapshots."""
import hashlib
import json
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from .extraction import read_extraction
from .integrity import audit, corrections_for, effective_fields, effective_items
from .matching import amount, canonical, compare
from .reconciliation import reconcile_receipt
from .reviews import REVIEW_OUTCOMES, queue_for_review
from .models import documents, extractions, field_corrections, jobs, matching_discrepancies, matching_results, organizations, versions


def available(db, org, kind):
    query = (
        select(documents.c.id, versions.c.id.label("version_id"), versions.c.filename,
               extractions.c.document_number, extractions.c.vendor, extractions.c.vendor_tax_id)
        .select_from(documents.join(versions).join(jobs).join(extractions))
        .where(documents.c.organization_id == org, documents.c.kind == kind,
               jobs.c.status.in_(("ready", "partial")))
        .distinct(documents.c.id).order_by(documents.c.id.desc(), versions.c.version.desc())
    )
    rows = [dict(row) for row in db.execute(query).mappings()]
    if not rows:
        return rows
    by_version = {row["version_id"]: row for row in rows}
    latest = db.execute(select(field_corrections.c.version_id, field_corrections.c.field,
                               field_corrections.c.corrected_value).where(
        field_corrections.c.organization_id == org,
        field_corrections.c.version_id.in_(by_version),
        field_corrections.c.field.in_(("document_number", "vendor", "vendor_tax_id")),
    ).distinct(field_corrections.c.version_id, field_corrections.c.field)
        .order_by(field_corrections.c.version_id, field_corrections.c.field, field_corrections.c.id.desc()))
    for version_id, field, value in latest:
        by_version[version_id][field] = value
    return rows


def snapshot(db, org, kind, version_id):
    row = db.execute(
        select(documents.c.id, versions.c.id.label("version_id"), versions.c.filename)
        .select_from(documents.join(versions).join(jobs)).where(
            documents.c.organization_id == org, documents.c.kind == kind, versions.c.id == version_id,
            jobs.c.status.in_(("ready", "partial")),
        ).with_for_update(of=jobs)
    ).mappings().first()
    if row is None:
        return None
    extraction = read_extraction(db, version_id)
    if extraction is None:
        return None
    extraction.pop("assistance_status", None)
    result = {**row, **extraction}
    corrections = corrections_for(db, org, version_id)
    if corrections:
        result["fields"] = effective_fields(extraction, corrections)
        result["items"] = effective_items(extraction, corrections)
        result["corrections"] = [
            {**entry, "created_at": entry["created_at"].isoformat()} for entry in corrections
        ]
        for correction in corrections:
            result["evidence"].pop(correction["field"], None)
    return result


def suggestions(db, org, reference, vendor, vendor_tax_id, query, offset):
    want, supplier = canonical(reference), canonical(vendor)
    needle, tax_id = canonical(query), canonical(vendor_tax_id)
    candidates = []
    for row in available(db, org, "purchase_order"):
        ref = bool(want and canonical(row["document_number"]) == want)
        candidate_tax_id = canonical(row["vendor_tax_id"])
        same_vendor = tax_id == candidate_tax_id if tax_id and candidate_tax_id else bool(
            supplier and canonical(row["vendor"]) == supplier
        )
        if needle and not any(needle in canonical(row[key]) for key in ("document_number", "vendor", "filename")):
            continue
        candidates.append({**row, "reference_matches": ref, "vendor_matches": same_vendor})
    candidates.sort(key=lambda row: (row["reference_matches"], row["vendor_matches"], row["id"]), reverse=True)
    return {"items": candidates[offset:offset + 50], "has_more": len(candidates) > offset + 50}


def existing(db, org, identifier):
    row = db.execute(select(matching_results).where(
        matching_results.c.id == identifier, matching_results.c.organization_id == org,
    )).mappings().first()
    if row is None:
        return None
    details = db.execute(select(matching_discrepancies.c.position, matching_discrepancies.c.detail)
                         .where(matching_discrepancies.c.comparison_id == identifier)
                         .order_by(matching_discrepancies.c.position))
    return {
        "id": row["id"], "created_at": row["created_at"], "outcome": row["outcome"],
        "invoice": row["invoice"], "purchase_order": row["purchase_order"],
        "absolute_tolerance": str(row["absolute_tolerance"]), "percentage_tolerance": str(row["percentage_tolerance"]),
        "findings": [dict(detail, position=position) for position, detail in details],
        "po_tracking": row["po_tracking"], "goods_receipt": row["goods_receipt"],
    }


def create_comparison(db, org, actor_id, invoice_version, po_version, absolute, percentage, request_id,
                      *, queue_exceptions=True, receipt=None):
    # Serializes comparison creation within one workspace so prior comparisons are
    # visible to a concurrent invoice against the same PO.
    db.execute(select(organizations.c.id).where(organizations.c.id == org).with_for_update())
    invoice = snapshot(db, org, "invoice", invoice_version)
    po = snapshot(db, org, "purchase_order", po_version)
    if invoice is None or po is None:
        return None
    absolute, percentage = (value.quantize(Decimal("0.0001")) for value in (absolute, percentage))
    inputs = [invoice, po, str(absolute), str(percentage)]
    if receipt is not None:
        normalized = receipt.model_dump(mode="json")
        normalized["reference"] = receipt.reference.strip()
        normalized["lines"] = sorted(
            ({"po_position": line.po_position, "quantity": amount(line.quantity)} for line in receipt.lines),
            key=lambda row: row["po_position"],
        )
        inputs.append(normalized)
    payload = json.dumps(inputs, sort_keys=True, ensure_ascii=False)
    fingerprint = hashlib.sha256(payload.encode()).hexdigest()
    prior_id = db.scalar(select(matching_results.c.id).where(
        matching_results.c.organization_id == org, matching_results.c.fingerprint == fingerprint,
    ))
    if prior_id is not None:
        saved = existing(db, org, prior_id)
        if queue_exceptions and saved["outcome"] in REVIEW_OUTCOMES:
            queue_for_review(db, org, prior_id)
        return saved

    invoice_number = canonical(invoice["fields"]["document_number"])
    duplicates = [
        row["id"] for row in available(db, org, "invoice")
        if invoice_number and row["id"] != invoice["id"] and canonical(row["document_number"]) == invoice_number
    ]
    previous = db.scalars(select(matching_results.c.invoice).where(
        matching_results.c.organization_id == org, matching_results.c.po_version_id == po_version,
    ).order_by(matching_results.c.id.desc()))
    seen_docs, seen_numbers, earlier = {invoice["id"]}, {invoice_number}, []
    for item in previous:
        if item["id"] in seen_docs:
            continue
        seen_docs.add(item["id"])
        prior_fields = item["fields"]
        prior_number = canonical(prior_fields["document_number"])
        po_fields = po["fields"]
        identity = "vendor_tax_id" if prior_fields["vendor_tax_id"] and po_fields["vendor_tax_id"] else "vendor"
        vendor = canonical(prior_fields[identity])
        reference = canonical(prior_fields["po_reference"])
        if not (prior_number and prior_number not in seen_numbers and vendor and vendor == canonical(po_fields[identity])
                and po_fields["currency"] and prior_fields["currency"] == po_fields["currency"]
                and (not reference or reference == canonical(po_fields["document_number"]))):
            continue
        seen_numbers.add(prior_number)
        earlier.append(item)
    tracking = []
    outcome, findings = compare(invoice, po, absolute, percentage, earlier, duplicates, tracking=tracking)
    receipt_snapshot = None
    if receipt is not None:
        receipt_snapshot, receipt_findings = reconcile_receipt(receipt, tracking, po)
        findings.extend(receipt_findings)
        if any(row["severity"] == "discrepancy" for row in receipt_findings):
            outcome = "discrepancy"
        elif receipt_findings and outcome != "discrepancy":
            outcome = "insufficient"
    identifier = db.scalar(insert(matching_results).values(
        organization_id=org, created_by=actor_id, invoice_version_id=invoice_version, po_version_id=po_version,
        fingerprint=fingerprint, absolute_tolerance=absolute, percentage_tolerance=percentage,
        outcome=outcome, invoice=invoice, purchase_order=po, po_tracking=tracking, goods_receipt=receipt_snapshot,
    ).returning(matching_results.c.id))
    if findings:
        db.execute(matching_discrepancies.insert(), [
            dict(comparison_id=identifier, position=position, severity=row["severity"], field=row["field"], detail=row)
            for position, row in enumerate(findings, start=1)
        ])
    if queue_exceptions and outcome in REVIEW_OUTCOMES:
        queue_for_review(db, org, identifier)
    current = {"organization_id": org, "user_id": actor_id}
    audit(db, current, invoice["id"], invoice_version, "comparison_saved", identifier, request_id)
    audit(db, current, po["id"], po_version, "comparison_saved", identifier, request_id)
    return existing(db, org, identifier)
