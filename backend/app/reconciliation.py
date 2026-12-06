"""Goods receipt comparisons and finance exports."""
import csv
from io import StringIO

from fastapi import HTTPException

from .matching import amount, number


def reconcile_receipt(receipt, tracking, po):
    reference = receipt.reference.strip()
    if not reference or any(ord(character) < 32 for character in reference):
        raise HTTPException(422, "Enter a valid goods receipt reference.")
    delivered = {line.po_position: line.quantity for line in receipt.lines}
    positions = {line["position"] for line in po["items"]}
    if not positions or delivered.keys() != positions or len(delivered) != len(receipt.lines):
        raise HTTPException(422, "Enter the delivered quantity once for each line of the selected purchase order version.")
    lines, findings = [], []
    for item, row in zip(po["items"], tracking, strict=True):
        received = delivered[item["position"]]
        billed, ordered = number(row["billed_total"]), number(row["ordered"])
        line = {**row, "position": item["position"], "sku": item["sku"], "received": amount(received),
                "received_minus_ordered": amount(received - ordered) if ordered is not None else None,
                "billed_minus_received": amount(billed - received) if billed is not None else None}
        lines.append(line)
        if (billed is not None and billed > received) or (ordered is not None and received > ordered):
            severity = "discrepancy"
            note = (f"{amount(billed)} units billed against {amount(received)} received."
                    if billed is not None and billed > received else
                    f"{amount(received)} units received against {amount(ordered)} ordered.")
        elif row["incomplete"]:
            severity, note = "insufficient", "Some ordered or billed quantities could not be verified."
        else:
            continue
        findings.append(dict(field="goods_receipt_quantity", label=f"{item['description']} receipt quantity",
                             severity=severity, explanation=f"Receipt {reference}: {note}",
                             po_value=row["ordered"], invoice_value=row["billed_total"],
                             delta=None,
                             po_source=row["po_source"], invoice_source=row["invoice_source"]))
    return {"reference": reference, "received_on": receipt.received_on.isoformat(), "lines": lines}, findings


def safe_cell(value):
    if not isinstance(value, str):
        return value
    if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\n", "\r")):
        return "'" + value
    return value


def comparison_csv(result, case):
    stream = StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(("comparison_id", "created_at", "invoice", "invoice_version", "purchase_order", "po_version",
                     "outcome", "row_type", "label", "severity", "po_value", "invoice_value", "difference",
                     "details", "invoice_page", "po_page", "case_status", "assigned_reviewer", "due_date",
                     "decision", "decided_by", "decided_at", "receipt_reference", "received_on", "received_quantity"))
    invoice, po = result["invoice"], result["purchase_order"]
    common = (result["id"], result["created_at"].isoformat(), invoice["filename"], invoice["version_id"],
              po["filename"], po["version_id"], result["outcome"])
    review = (case["status"], case["assigned_email"], case["due_date"]) if case else (None,) * 3

    def write(kind, finding=(None,) * 8, decision=(None,) * 3, receipt=(None,) * 3):
        writer.writerow(safe_cell(value) for value in (*common, kind, *finding, *review, *decision, *receipt))

    write("comparison")
    for row in result["findings"]:
        write("finding", (row["label"], row["severity"], row["po_value"], row["invoice_value"], row["delta"],
                          row["explanation"], (row["invoice_source"] or {}).get("page_number"),
                          (row["po_source"] or {}).get("page_number")))
    for entry in case["decisions"] if case else ():
        write("decision", (None,) * 5 + (entry["reason"], None, None),
              (entry["decision"], entry["reviewer_email"], entry["created_at"].isoformat()))
    if receipt := result["goods_receipt"]:
        for line in receipt["lines"]:
            write("receipt", (line["description"], None, line["ordered"], line["billed_total"],
                              line["billed_minus_received"], None,
                              (line["invoice_source"] or {}).get("page_number"), line["po_source"]["page_number"]),
                  receipt=(receipt["reference"], receipt["received_on"], line["received"]))
    return stream.getvalue()
