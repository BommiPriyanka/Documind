from copy import deepcopy
from decimal import Decimal

from app.matching import compare

ZERO = Decimal(0)


def docs():
    po = {
        "fields": {
            "vendor": "Office Supplies", "vendor_tax_id": None, "currency": "INR",
            "printed_total": "10000", "subtotal": None, "discount": None, "tax": None, "shipping": None,
            "po_reference": None, "document_number": "PO-1",
        },
        "items": [{
            "sku": "K-1", "description": "Keyboard", "quantity": "10", "unit_price": "1000",
            "discount": None, "tax": None, "line_total": None, "unit_of_measure": None,
        }],
        "evidence": {},
    }
    invoice = deepcopy(po)
    invoice["fields"].update(document_number="INV-1", po_reference="PO-1")
    return invoice, po


def test_exact_and_within_tolerance():
    invoice, po = docs()
    assert compare(invoice, po, ZERO, ZERO) == ("exact", [])
    invoice["fields"]["printed_total"] = "10004"
    outcome, findings = compare(invoice, po, Decimal("1"), Decimal(".05"))
    assert outcome == "within_tolerance"
    assert findings[0]["delta"] == "4"
    assert compare(invoice, po, ZERO, ZERO)[0] == "discrepancy"


def test_currency_mismatch_and_missing_required_values():
    invoice, po = docs()
    invoice["fields"].update(currency="USD", printed_total="50")
    outcome, findings = compare(invoice, po, ZERO, ZERO)
    assert outcome == "discrepancy"
    assert [row["field"] for row in findings] == ["currency"]
    invoice["fields"]["currency"] = None
    assert compare(invoice, po, ZERO, ZERO)[0] == "insufficient"


def test_prior_quantities_and_duplicate_invoice():
    invoice, po = docs()
    previous = deepcopy(invoice)
    previous["items"][0]["quantity"] = "7"
    invoice["items"][0]["quantity"] = "5"
    outcome, findings = compare(invoice, po, ZERO, ZERO, earlier=[previous])
    assert outcome == "discrepancy"
    by_field = {row["field"]: row for row in findings}
    assert by_field["quantity"]["invoice_value"] == "5"
    assert by_field["cumulative_quantity"]["invoice_value"] == "12"
    assert by_field["cumulative_quantity"]["delta"] == "2"
    _, findings = compare(invoice, po, ZERO, ZERO, earlier=[previous], duplicate_invoices=[42])
    assert "duplicate_invoice" in {row["field"] for row in findings}
    assert "cumulative_quantity" not in {row["field"] for row in findings}


def test_sku_identity_and_ambiguous_rows_need_review():
    invoice, po = docs()
    invoice["items"][0]["description"] = "Different name, same SKU"
    assert compare(invoice, po, ZERO, ZERO)[0] == "exact"
    po["items"].append(deepcopy(po["items"][0]))
    assert compare(invoice, po, ZERO, ZERO)[0] == "insufficient"
