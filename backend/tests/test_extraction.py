from datetime import date
from decimal import Decimal

import pymupdf

from app.ingestion import digital_pages
from app.extraction import extract, parse_amount


def test_total_mismatch_keeps_printed_amount_and_page_evidence():
    fields, sources, items = extract("invoice", [
        {"page_number": 1, "method": "native", "text": "INVOICE INV-1\nVendor: Example Ltd"},
        {"page_number": 2, "method": "ocr", "text":
         "Subtotal: INR 10,000\nTax: INR 700\nDiscount: INR 200\nShipping: INR 50\nTotal: INR 12,000"},
    ])
    assert fields["calculated_total"] == Decimal("10550")
    assert fields["printed_total"] == Decimal("12000")
    assert fields["currency"] == "INR"
    assert "differs" in fields["validation_warning"]
    assert "due_date" not in fields
    assert not items
    total = next(source for source in sources if source["field"] == "printed_total")
    assert total["page_number"] == 2
    assert total["method"] == "ocr"
    assert total["validation_outcome"] == "mismatch"


def test_conflicting_amounts_remain_unset():
    fields, evidence, _ = extract("purchase_order", [
        {"page_number": 1, "method": "native", "text": "Total: INR 5\nTotal: USD 12"},
    ])
    assert "printed_total" not in fields
    assert "currency" not in fields
    assert not evidence
    assert "conflicting" in fields["validation_warning"].lower()
    assert parse_amount("₹1,20,000.25") == Decimal("120000.25")
    assert parse_amount("12,00") is None


def test_labeled_table_retains_sku_and_line_amount():
    fields, _, items = extract("invoice", [{
        "page_number": 1,
        "method": "native",
        "text": "Item | SKU | Qty | UOM | Unit price | Discount | Tax | Amount\n"
                "Keyboard | K-001 | 12 | each | INR 1000 | 0 | 0 | 12000",
    }])
    assert fields["currency"] == "INR"
    assert items[0]["sku"] == "K-001"
    assert items[0]["unit_of_measure"] == "each"
    assert items[0]["line_total"] == Decimal("12000")


def test_gst_invoice_with_side_by_side_blocks_and_missing_rupee_glyph():
    text = (
        "EXAMPLE OFFICE SUPPLIES   TAX INVOICE\n"
        "Example road   Invoice No: TEST/001\n"
        "Example city   Invoice Date: 14-Nov-2026\n"
        "BILL TO   SHIP TO\n"
        "Sample Buyer Ltd.   Sample Shipping Ltd.\n"
        "GSTIN: 33AABCD1234F1Z5\n"
        "#   Description of Goods   HSN   Qty   Rate (I)   Taxable Value (I)\n"
        "1   Keyboard   847160   2   500.00   1,000.00\n"
        "Taxable Subtotal   I 1,000.00\n"
        "CGST @ 9%   I 90.00\n"
        "SGST @ 9%   I 90.00\n"
        "Grand Total   I 1,180.00\n"
        "Amount in Words: Indian Rupees One Thousand One Hundred Eighty Only."
    )
    fields, evidence, items = extract("invoice", [{"page_number": 1, "method": "native", "text": text}])
    assert fields["vendor"] == "EXAMPLE OFFICE SUPPLIES"
    assert fields["buyer"] == "Sample Buyer Ltd."
    assert fields["buyer_tax_id"] == "33AABCD1234F1Z5"
    assert "vendor_tax_id" not in fields
    assert fields["document_number"] == "TEST/001"
    assert fields["issue_date"].isoformat() == "2026-11-14"
    assert fields["printed_total"] == Decimal("1180.00")
    assert fields["tax"] == Decimal("180.00")
    assert next(entry for entry in evidence if entry["field"] == "printed_total")["page_number"] == 1
    assert items[0]["line_total"] == Decimal("1000.00")
    assert "sku" not in items[0]


def test_service_invoice_with_split_labels_and_decimal_comma():
    fields, evidence, items = extract("invoice", [{
        "page_number": 3, "method": "ocr",
        "text": "Invoice #: SVC-42\nDate: 31/05/2026\nDue on: 06/07/2026\n"
                "Issued by: Example Services\nCurrency: EUR\n"
                "Service | Hours | Hourly rate | Amount\n"
                "Consulting | 5 | 200,00 | 1.000,00\n"
                "Net amount - 1.000,00\nVAT (20%): 200,00\n"
                "Total including VAT\n1.200,00 EUR",
    }])
    assert fields["document_number"] == "SVC-42"
    assert fields["issue_date"].isoformat() == "2026-05-31"
    assert "due_date" not in fields
    assert fields["printed_total"] == Decimal("1200.00")
    assert fields["tax"] == Decimal("200.00")
    assert items[0]["quantity"] == 5
    assert items[0]["line_total"] == Decimal("1000.00")
    assert next(entry for entry in evidence if entry["field"] == "printed_total")["source_text"] == (
        "Total including VAT\n1.200,00 EUR"
    )


def test_currency_symbols_grouping_and_signed_amounts():
    fields, _, _ = extract("invoice", [{
        "page_number": 1, "method": "native",
        "text": "Invoice No: CR-261\nInvoice Date: June 1, 2026\n"
                "Invoice total: (CA$ 1,250.50)\nShipping fee: CA$ 0.00",
    }])
    assert fields["currency"] == "CAD"
    assert fields["printed_total"] == Decimal("-1250.50")
    assert parse_amount("CHF 1’234.50") == Decimal("1234.50")
    assert parse_amount("€ 1 234,50") == Decimal("1234.50")
    assert parse_amount("-USD 25.50") == Decimal("-25.50")
    assert parse_amount("$ 15.50") == Decimal("15.50")
    unknown, _, _ = extract("invoice", [{"page_number": 1, "method": "native", "text": "Total: $15.50"}])
    assert "currency" not in unknown


def test_invoice_number_below_tabular_header_in_digital_pdf():
    with pymupdf.open() as document:
        page = document.new_page()
        for x, label, value in (
            (50, "INVOICE NUMBER", "NS-2026-014"),
            (175, "ISSUE DATE", "06 Dec 2026"),
            (290, "DUE DATE", "05 Jan 2027"),
            (405, "PAYMENT TERMS", "Net 30"),
        ):
            page.insert_text((x, 75), label)
            page.insert_text((x, 92), value)
        rows = digital_pages(document.tobytes())
    fields, evidence, _ = extract("invoice", rows)
    assert fields["document_number"] == "NS-2026-014"
    assert fields["issue_date"] == date(2026, 12, 6)
    assert fields["due_date"] == date(2027, 1, 5)
    assert fields["payment_terms"] == "Net 30"
    citation = next(entry for entry in evidence if entry["field"] == "document_number")
    assert citation["page_number"] == 1
    assert "INVOICE NUMBER" in citation["source_text"]
    assert citation["source_text"] in rows[0]["text"]


def test_invoice_number_table_does_not_take_value_from_misaligned_row():
    fields, _, _ = extract("invoice", [{
        "page_number": 1, "method": "native",
        "text": "INVOICE NUMBER | ISSUE DATE | PAYMENT TERMS\n06 Dec 2026 | Net 30",
    }])
    assert "document_number" not in fields


def test_positioned_invoice_recovers_header_sales_tax_and_hourly_lines():
    with pymupdf.open() as document:
        page = document.new_page()
        cells = (
            (46, 50, "NORTHSTAR"), (365, 51, "INVOICE"), (46, 66, "STUDIO"),
            (46, 130, "INVOICE NUMBER"), (185, 131, "ISSUE DATE"),
            (315, 130, "DUE DATE"), (455, 131, "PAYMENT TERMS"),
            (46, 149, "NS-2026-014"), (185, 150, "06 Dec 2026"),
            (315, 149, "05 Jan 2027"), (455, 150, "Net 30"),
            (46, 213, "DESCRIPTION"), (292, 214, "QTY"), (375, 213, "RATE"), (480, 214, "AMOUNT"),
            (46, 233, "Brand and storefront consultation"), (292, 234, "4 hrs"),
            (375, 233, "$125.00"), (480, 234, "$500.00"),
            (46, 253, "Homepage and product page design"), (292, 254, "1"),
            (375, 253, "$850.00"), (480, 254, "$850.00"),
            (46, 273, "Product photography art direction"), (292, 274, "3 hrs"),
            (375, 273, "$100.00"), (480, 274, "$300.00"),
            (315, 320, "Subtotal"), (480, 320, "$1,650.00"),
            (315, 342, "Sales tax (8.00%)"), (480, 342, "$132.00"),
            (315, 364, "TOTAL DUE"), (480, 364, "$1,782.00"),
        )
        for x, y, label in cells:
            page.insert_text((x, y), label)
        rows = digital_pages(document.tobytes())
    fields, evidence, items = extract("invoice", rows)
    assert fields["document_number"] == "NS-2026-014"
    assert fields["vendor"] == "NORTHSTAR STUDIO"
    assert fields["issue_date"] == date(2026, 12, 6)
    assert fields["due_date"] == date(2027, 1, 5)
    assert fields["tax"] == Decimal("132")
    assert fields["printed_total"] == Decimal("1782")
    assert "currency" not in fields
    assert len(items) == 3
    assert items[0]["quantity"] == Decimal(4)
    assert items[0]["unit_of_measure"] == "hour"
    assert all(entry["source_text"] in rows[0]["text"] for entry in evidence)
