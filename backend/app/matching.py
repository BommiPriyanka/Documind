"""Advisory invoice-to-PO comparison with decimal arithmetic."""
import re
from decimal import Decimal
from unicodedata import normalize


def canonical(value):
    return " ".join(re.findall(r"[^\W_]+", normalize("NFKC", value or "").casefold()))


def number(value):
    return Decimal(value) if value is not None else None


def amount(value):
    if value is None:
        return None
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def item_identifier(value):
    return normalize("NFKC", value or "").strip().casefold()


def same_item(invoice, po):
    sku, po_sku = item_identifier(invoice["sku"]), item_identifier(po["sku"])
    if sku and po_sku:
        return sku == po_sku
    description = canonical(invoice["description"])
    return bool(description and description == canonical(po["description"]))


def compare(invoice, po, absolute, percentage, earlier=(), duplicate_invoices=(), *, tracking=None):
    findings = []
    inv, order = invoice["fields"], po["fields"]

    def finding(field, label, po_value, invoice_value, severity, explanation,
                po_source=None, invoice_source=None, delta=None):
        findings.append({
            "field": field, "label": label, "po_value": po_value, "invoice_value": invoice_value,
            "delta": amount(delta), "severity": severity, "explanation": explanation,
            "po_source": po_source, "invoice_source": invoice_source,
        })

    def compare_identity(field, label, *, required):
        before, after = order[field], inv[field]
        values = (po["evidence"].get(field), invoice["evidence"].get(field))
        if not before or not after:
            if required or before or after:
                finding(field, label, before, after, "insufficient", f"{label} is missing on one or both documents.", *values)
        elif canonical(before) != canonical(after):
            finding(field, label, before, after, "discrepancy", f"{label} differs between the documents.", *values)

    def compare_number(field, label, before, after, sources, *, required=False, tolerance=False, unit=None, unit_price=None):
        expected, actual = number(before), number(after)
        if expected is None or actual is None:
            if required or expected is not None or actual is not None:
                finding(field, label, amount(expected), amount(actual), "insufficient",
                        f"{label} is missing on one or both documents.", *sources)
            return
        difference = actual - expected
        if difference == 0:
            return
        threshold = max(absolute, abs(expected) * percentage / 100) if tolerance else Decimal(0)
        level = "within_tolerance" if abs(difference) <= threshold else "discrepancy"
        explanation = f"{label} differs by {amount(abs(difference))}{' ' + unit if unit else ''}."
        if field == "quantity":
            if difference > 0:
                explanation = f"The invoice bills {amount(difference)} more units of {unit} than the PO orders."
                if unit_price is not None and currency:
                    explanation += f" At the shared unit price, those additional units account for {currency} {amount(difference * unit_price)}."
            else:
                explanation = f"The invoice bills {amount(-difference)} fewer units of {unit}. Check whether this is partial billing."
        elif level == "within_tolerance":
            explanation += " The difference is within the saved tolerance."
        finding(field, label, amount(expected), amount(actual), level, explanation, *sources, delta=difference)

    tax_identity = bool(inv["vendor_tax_id"] and order["vendor_tax_id"])
    compare_identity("vendor_tax_id", "Vendor tax ID", required=False)
    compare_identity("vendor", "Vendor", required=not tax_identity)
    compare_identity("currency", "Currency", required=True)
    currency = inv["currency"] if inv["currency"] and inv["currency"] == order["currency"] else None
    if inv["po_reference"]:
        reference = order["document_number"]
        if not reference or canonical(inv["po_reference"]) != canonical(reference):
            finding("po_reference", "PO reference", reference, inv["po_reference"],
                    "discrepancy" if reference else "insufficient", "The invoice reference does not identify the selected PO.",
                    po["evidence"].get("document_number"), invoice["evidence"].get("po_reference"))
    if duplicate_invoices:
        finding("duplicate_invoice", "Possible duplicate invoice", None, inv["document_number"], "discrepancy",
                f"{len(duplicate_invoices)} other invoice document(s) have the same number. Review before counting this bill.",
                invoice_source=invoice["evidence"].get("document_number"))

    if currency:
        for field, label in (
            ("printed_total", "Printed total"), ("subtotal", "Subtotal"), ("discount", "Discount"),
            ("tax", "Tax"), ("shipping", "Shipping"),
        ):
            compare_number(field, label, order[field], inv[field],
                           (po["evidence"].get(field), invoice["evidence"].get(field)),
                           required=field == "printed_total", tolerance=True, unit=currency)

    invoice_items, po_items = invoice["items"], po["items"]
    if not invoice_items or not po_items:
        finding("items", "Line items", None, None, "insufficient", "One or both documents have no extracted line items.")
    else:
        candidates, sku_matches = [], []
        for line in invoice_items:
            options = [index for index, ordered in enumerate(po_items) if same_item(line, ordered)]
            exact_skus = [index for index in options
                          if item_identifier(line["sku"]) and item_identifier(po_items[index]["sku"]) == item_identifier(line["sku"])]
            candidates.append(options)
            sku_matches.append(exact_skus)
        claimed_by_sku = {index for exact in sku_matches for index in exact}
        candidates = [exact or [index for index in options if index not in claimed_by_sku]
                      for options, exact in zip(candidates, sku_matches)]
        paired = {}
        for line, options in zip(invoice_items, candidates):
            label = line["description"]
            if len(options) == 1 and sum(options[0] in group for group in candidates) == 1:
                paired[options[0]] = line
                continue
            finding("item", label, None, label, "insufficient" if options else "discrepancy",
                    "Multiple possible line matches need review." if options else "No exact PO line was found. Review the item identity.",
                    invoice_source=line)
        for index, ordered in enumerate(po_items):
            line = paired.get(index)
            label = ordered["description"]
            if line is None:
                if not any(index in options for options in candidates):
                    finding("item", label, label, None, "discrepancy",
                            "This PO line is absent from the invoice. Check whether this is partial billing.", po_source=ordered)
                continue
            sources = (ordered, line)
            inv_uom, po_uom = canonical(line["unit_of_measure"]), canonical(ordered["unit_of_measure"])
            units_differ = bool(inv_uom and po_uom and inv_uom != po_uom)
            if units_differ:
                finding("unit", f"{label} unit", ordered["unit_of_measure"], line["unit_of_measure"],
                        "discrepancy", "The units of measure differ. Quantity and unit price require review.", *sources)
            else:
                po_price, invoice_price = number(ordered["unit_price"]), number(line["unit_price"])
                compare_number("quantity", f"{label} quantity", ordered["quantity"], line["quantity"], sources,
                               required=True, unit=label, unit_price=po_price if po_price == invoice_price else None)
            if currency:
                for field, name in (
                    ("unit_price", "unit price"), ("discount", "discount"), ("tax", "tax"), ("line_total", "line total"),
                ):
                    if field != "unit_price" or not units_differ:
                        compare_number(field, f"{label} {name}", ordered[field], line[field], sources,
                                       required=field == "unit_price", tolerance=True, unit=currency)

    identity_field = "vendor_tax_id" if tax_identity else "vendor"
    supplier = canonical(inv[identity_field])
    can_count = bool(currency and supplier and supplier == canonical(order[identity_field]))
    if inv["po_reference"] and canonical(inv["po_reference"]) != canonical(order["document_number"]):
        can_count = False
    quantities = po_tracking(invoice, po, earlier if can_count else (), can_count and not duplicate_invoices)
    if tracking is not None:
        tracking.extend(quantities)
    for row in quantities:
        if number(row["excess"]) and number(row["billed_before"]) > 0 and number(row["billed_now"]) > 0:
            finding("cumulative_quantity", f"{row['description']} cumulative quantity",
                    row["ordered"], row["billed_total"], "discrepancy",
                    f"Previously compared invoices account for {row['billed_before']} units. "
                    f"This invoice adds {row['billed_now']} units.",
                    row["po_source"], row["invoice_source"], delta=number(row["excess"]))

    levels = {row["severity"] for row in findings}
    outcome = next((level for level in ("discrepancy", "insufficient", "within_tolerance") if level in levels), "exact")
    return outcome, findings


def line_quantities(invoice, ordered):
    """Count each invoice line once and leave ambiguous or incompatible links uncounted."""
    allocations = {}
    uncertain = set()
    for billed in invoice["items"]:
        candidates = [index for index, line in enumerate(ordered) if same_item(billed, line)]
        exact = [index for index in candidates if item_identifier(billed["sku"]) and
                 item_identifier(billed["sku"]) == item_identifier(ordered[index]["sku"])]
        candidates = exact or candidates
        if len(candidates) != 1:
            uncertain.update(candidates)
            continue
        index = candidates[0]
        unit, po_unit = canonical(billed["unit_of_measure"]), canonical(ordered[index]["unit_of_measure"])
        if index in allocations or billed["quantity"] is None or (unit and po_unit and unit != po_unit):
            uncertain.add(index)
        else:
            allocations[index] = billed
    return allocations, uncertain


def po_tracking(invoice, po, earlier, count_current):
    ordered = po["items"]
    current, uncertain = line_quantities(invoice, ordered)
    historical = [line_quantities(previous, ordered) for previous in earlier]
    rows = []
    for index, line in enumerate(ordered):
        allowance = number(line["quantity"])
        before = sum((number(items[index]["quantity"]) for items, unclear in historical
                      if index in items and index not in unclear), Decimal(0))
        incomplete = index in uncertain or any(index in unclear for _, unclear in historical)
        current_line = current.get(index)
        now = None if not count_current or index in uncertain or not invoice["items"] else (
            number(current_line["quantity"]) if current_line else Decimal(0)
        )
        total = before + now if now is not None else None
        balance = allowance - total if allowance is not None and total is not None else None
        rows.append({
            "description": line["description"], "ordered": amount(allowance), "billed_before": amount(before),
            "billed_now": amount(now), "billed_total": amount(total),
            "remaining": amount(max(Decimal(0), balance)) if balance is not None else None,
            "excess": amount(max(Decimal(0), -balance)) if balance is not None else None,
            "incomplete": incomplete or now is None or allowance is None,
            "po_source": line, "invoice_source": current_line,
        })
    return rows
