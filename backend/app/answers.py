"""Answer supported questions with stored facts or quoted passages."""
import re
from decimal import Decimal

from sqlalchemy import func, select

from .extraction import read_extraction
from .integrity import corrections_for, effective_fields
from .matching import canonical
from .models import extractions, matching_results
from .rag_model import model_answer
from .retrieval import cite, index_summary, search, terms, visible_versions

NO_ANSWER = "I couldn’t find the answer in the selected documents."
AMOUNT_FIELDS = {"printed_total", "subtotal", "tax", "discount", "shipping"}
CURRENCY_SYMBOLS = {"INR": "₹", "EUR": "€", "GBP": "£", "USD": "US$"}


def money(value, currency):
    whole, _, fraction = format(Decimal(value), ",f").partition(".")
    fraction = fraction.rstrip("0")
    if currency == "INR" and "," in whole:
        sign = "-" if whole.startswith("-") else ""
        digits = whole.replace("-", "").replace(",", "")
        head = digits[:-3]
        groups = [head[max(0, end - 2):end] for end in range(len(head), 0, -2)]
        whole = sign + ",".join([*reversed(groups), digits[-3:]])
    sign, whole = ("-", whole[1:]) if whole.startswith("-") else ("", whole)
    prefix = CURRENCY_SYMBOLS.get(currency, currency + " " if currency else "")
    return sign + prefix + whole + ("." + fraction if fraction else "")


def result(answer, citations=(), mode="structured"):
    unique = {(entry["version_id"], entry["page"], entry["quote"]): entry for entry in citations}
    return {"status": "answered" if answer else "abstained", "answer": answer or NO_ANSWER,
            "citations": list(unique.values()), "retrieval": mode}


def snapshot(db, org, row, *, apply_corrections=True):
    extraction = read_extraction(db, row["version_id"])
    if extraction is None:
        return None
    changes = corrections_for(db, org, row["version_id"]) if apply_corrections else []
    return {
        **row, "fields": effective_fields(extraction, changes),
        "evidence": {key: value for key, value in extraction["evidence"].items()
                     if not any(change["field"] == key for change in changes)},
    }


def source(document, field):
    evidence = document["evidence"].get(field)
    return cite(document, evidence["page_number"], evidence["source_text"]) if evidence else None


def relevant_docs(db, org, scoped, comparison, scope_name, question):
    if comparison:
        ordered = [dict(comparison[kind], kind=kind) for kind in ("invoice", "purchase_order")]
        invoice = bool(re.search(r"\binvoice\b", question, re.I))
        po = bool(re.search(r"\b(?:PO|purchase order)\b", question, re.I))
        return [ordered[0]] if invoice and not po else [ordered[1]] if po and not invoice else ordered
    query = select(scoped)
    if scope_name == "organization":
        statement = query.add_columns(extractions.c.document_number).select_from(
            scoped.join(extractions, extractions.c.version_id == scoped.c.version_id)
        ).where(extractions.c.document_number.is_not(None),
                func.strpos(question.casefold(), func.lower(extractions.c.document_number)) > 0)
        rows = [row for row in db.execute(statement).mappings() if re.search(
            rf"(?<![\w/-]){re.escape(row['document_number'])}(?![\w/-])", question, re.I,
        )]
        if not rows:
            return []
    else:
        rows = db.execute(query).mappings()
    return [value for row in rows if (value := snapshot(db, org, row))]


def field_answer(documents, field):
    if not documents or len(documents) > 8:
        return result(None)
    verified = [
        (doc, doc["fields"][field], source(doc, field)) for doc in documents
        if doc["fields"][field] is not None and source(doc, field) is not None
    ]
    if not verified:
        return result(None)
    text = []
    for doc, value, _ in verified:
        display = money(value, doc["fields"]["currency"]) if field in AMOUNT_FIELDS else value
        name = doc["fields"]["document_number"] or doc["filename"]
        text.append(f"{name}: {display}" if len(documents) > 1 else display)
    if len(documents) > len(verified):
        text.append("I couldn’t verify this field for the other documents in scope.")
    return result("\n".join(text), [citation for _, _, citation in verified])


def explain_match(comparison):
    if comparison is None:
        return result(None)
    inv, po = comparison["invoice"], comparison["purchase_order"]
    delta = next((entry for entry in comparison["findings"] if entry["field"] == "printed_total"), None)
    if not delta or delta["delta"] is None or not delta["po_source"] or not delta["invoice_source"]:
        return result(None)
    currency = inv["fields"]["currency"]
    difference = Decimal(delta["delta"])
    direction = "higher" if difference > 0 else "lower"
    message = f"The invoice total is {money(abs(difference), currency)} {direction} than the PO."
    citations = [cite(inv, delta["invoice_source"]["page_number"], delta["invoice_source"]["source_text"]),
                 cite(po, delta["po_source"]["page_number"], delta["po_source"]["source_text"])]
    for finding in comparison["findings"]:
        ordered, billed = finding["po_source"], finding["invoice_source"]
        if finding["field"] == "quantity" and ordered and billed and finding["delta"]:
            changed = Decimal(finding["delta"])
            label = billed["description"]
            message += f" It bills {abs(changed):f} {'additional' if changed > 0 else 'fewer'} {label}."
            price = billed["unit_price"]
            if price and Decimal(price) == Decimal(ordered["unit_price"] or "-1"):
                impact = changed * Decimal(price)
                if impact == difference:
                    message += f" At {money(price, currency)} each, that accounts for the total difference."
                else:
                    message += f" At {money(price, currency)} each, that changes the line amount by {money(impact, currency)}."
            citations.extend([cite(inv, billed["page_number"], billed["source_text"]),
                              cite(po, ordered["page_number"], ordered["source_text"])])
    return result(message, citations)


def prior_changes(db, org, scoped):
    row = db.execute(select(scoped)).mappings().first()
    if row is None:
        return result(None)
    visible = visible_versions(org).subquery()
    prior = db.execute(select(visible).where(
        visible.c.document_id == row["document_id"], visible.c.version < row["version"],
    ).order_by(visible.c.version.desc()).limit(1)).mappings().first()
    if prior is None:
        return result(None)
    original = snapshot(db, org, prior, apply_corrections=False)
    revision = snapshot(db, org, row, apply_corrections=False)
    if original is None or revision is None:
        return result(None)
    descriptions, citations = [], []
    for field in ("printed_total", "subtotal", "tax", "discount", "shipping", "due_date", "vendor", "document_number"):
        before, after = original["fields"][field], revision["fields"][field]
        old_source, new_source = source(original, field), source(revision, field)
        if before == after or not old_source or not new_source:
            continue
        if field in {"printed_total", "subtotal", "tax", "discount", "shipping"}:
            before, after = money(before, original["fields"]["currency"]), money(after, revision["fields"]["currency"])
        descriptions.append(f"{field.replace('_', ' ').capitalize()}: {before} → {after}")
        citations.extend([old_source, new_source])
    return result("\n".join(descriptions) or None, citations)


def cumulative(db, org, po):
    if po is None:
        return result(None)
    snapshots = db.scalars(select(matching_results.c.invoice).where(
        matching_results.c.organization_id == org, matching_results.c.po_version_id == po["version_id"],
    ).order_by(matching_results.c.id.desc()))
    currency = po["fields"]["currency"]
    vendor = canonical(po["fields"]["vendor_tax_id"] or po["fields"]["vendor"])
    if not currency or not vendor:
        return result(None)
    total = Decimal(0)
    document_ids, invoice_numbers, citations = set(), set(), []
    for doc in snapshots:
        if doc["id"] in document_ids:
            continue
        document_ids.add(doc["id"])
        fields = doc["fields"]
        number = canonical(fields["document_number"])
        if (not number or number in invoice_numbers or fields["currency"] != currency or
                canonical(fields["vendor_tax_id"] or fields["vendor"]) != vendor):
            return result(None)
        proof = source(doc, "printed_total")
        if proof is None or fields["printed_total"] is None or len(citations) == 10:
            return result(None)
        citations.append(proof)
        invoice_numbers.add(number)
        total += Decimal(fields["printed_total"])
    if not citations:
        return result(None)
    return result(f"{money(total, currency)} across {len(citations)} saved invoice comparisons for this PO.", citations)


def passage_answer(question, passages, mode):
    query = question.casefold()
    topic = None
    if re.search(r"\bbank\b.*\bbranch\b|\bbranch\b.*\bbank\b", query):
        topic = re.compile(r"\b(?:bank(?:['’]s)?\s+branch|branch\s+(?:name|location|address))\s*[:=-]?\s+[\w].+", re.I)
    elif re.search(r"\bdelivery\b.*\bterms\b|\bterms\b.*\bdelivery\b", query):
        topic = re.compile(r"\b(?:delivery|shipping)\s+(?:terms|conditions)\b", re.I)
    elif re.search(r"\b(?:payment\s+due|due date|payment terms|when.*(?:paid|payment))\b", query):
        topic = re.compile(r"\b(?:due\s*(?:date|on|within|by|:)|payment terms|net\s+\d+)\b", re.I)
    wanted = set(terms(query))
    for passage in passages:
        for line in passage["quote"].splitlines():
            quote = line.strip()
            if not quote or len(quote) > 520:
                continue
            if topic:
                if not topic.search(quote):
                    continue
            elif len(wanted) < 2 or not wanted <= set(terms(quote)):
                continue
            return result(f"The document says: “{quote}”", [dict(passage, quote=quote)], mode)
    return result(None, mode=mode)


def requested_amount(query):
    if re.search(r"\b(?:when|where|which page|terms|rate|line total|unit price|per unit|each)\b", query):
        return None
    for field, pattern in (
        ("printed_total", r"\b(?:grand total|printed total|grand amount|amount due)\b"),
        ("subtotal", r"\b(?:subtotal|sub-total|before tax)\b"),
        ("tax", r"\b(?:tax|gst|vat)\b"),
        ("shipping", r"\b(?:shipping|freight)\s+(?:cost|charge|fee|amount)\b"),
        ("discount", r"\bdiscount\b"),
        ("printed_total", r"\btotal\b"),
    ):
        if re.search(pattern, query):
            return field
    return None


def answer(db, org, scoped, comparison, scope_name, question):
    query = question.casefold()
    docs = relevant_docs(db, org, scoped, comparison, scope_name, question)
    retrieved = None
    evidence_scope = scoped
    if comparison and len(docs) == 1:
        evidence_scope = select(scoped).where(scoped.c.version_id == docs[0]["version_id"]).subquery()
    if comparison and re.search(r"\b(?:compare|match|differences?|discrepanc\w+)\b", query) and not re.search(r"\b(?:higher|lower)\b", query):
        findings = [entry for entry in comparison["findings"] if entry["severity"] == "discrepancy"]
        citations = []
        for name, key in (("invoice", "invoice_source"), ("purchase_order", "po_source")):
            citations.extend(cite(comparison[name], entry[key]["page_number"], entry[key]["source_text"])
                             for entry in findings[:8] if entry[key])
        if not findings and comparison["outcome"] in {"exact", "within_tolerance"}:
            citations = [proof for name in ("invoice", "purchase_order")
                         if (proof := source(comparison[name], "printed_total"))]
            message = ("The compared fields match." if comparison["outcome"] == "exact"
                       else "The comparison is within tolerance.")
            answer_data = result(message if len(citations) == 2 else None, citations)
        else:
            answer_data = result("\n".join(f"{entry['label']}: {entry['explanation']}" for entry in findings[:8])
                                 if citations else None, citations)
    elif re.search(r"\b(?:total difference|higher|lower|price difference|discrepancy)\b", query):
        answer_data = explain_match(comparison)
    elif re.search(r"\b(?:revised|revision|changed|previous version)\b", query) and scope_name == "document":
        answer_data = prior_changes(db, org, scoped)
    elif re.search(r"\b(?:invoiced|billed)\b.*\b(?:against|so far|to date)\b", query):
        purchase_orders = [comparison["purchase_order"]] if comparison else [
            doc for doc in docs if doc["kind"] == "purchase_order"
        ]
        answer_data = cumulative(db, org, purchase_orders[0] if len(purchase_orders) == 1 else None)
    elif re.search(r"\b(?:po|purchase order)\s+(?:reference|number|no)\b", query):
        if comparison and re.search(r"\binvoice\b", query):
            docs = [doc for doc in docs if doc.get("kind") == "invoice"]
            evidence_scope = select(scoped).where(
                scoped.c.version_id == comparison["invoice"]["version_id"],
            ).subquery()
        field = "document_number" if docs and all(doc.get("kind") == "purchase_order" for doc in docs) else "po_reference"
        answer_data = field_answer(docs, field)
    elif re.search(r"\binvoice\s+(?:number|no|id)\b", query):
        evidence_scope = select(scoped).where(scoped.c.kind == "invoice").subquery()
        answer_data = field_answer([doc for doc in docs if doc.get("kind") == "invoice"], "document_number")
    elif field := requested_amount(query):
        answer_data = field_answer(docs, field)
    else:
        due_date = re.search(r"\b(?:due date|payment due|when.*\bdue\b)\b", query)
        verified = field_answer(docs, "due_date") if due_date else None
        if verified and verified["status"] == "answered":
            answer_data = verified
        else:
            retrieved = search(db, org, evidence_scope, question)
            mode, passages = retrieved
            answer_data = passage_answer(question, passages, mode)
    if answer_data["status"] == "abstained":
        mode, passages = retrieved or search(db, org, evidence_scope, question)
        if synthesized := model_answer(question, passages[:8]):
            answer_data = result(*synthesized, mode="hosted_rag")
        elif answer_data["retrieval"] == "structured":
            answer_data = passage_answer(question, passages, mode)
    return {**answer_data, "index": index_summary(db, scoped)}
