"""Deterministic extraction from versioned page text."""
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from .models import extractions, field_evidence, line_items

CURRENCY_CODES = "INR USD EUR GBP CAD AUD NZD SGD AED SAR JPY CNY CHF SEK NOK DKK PLN MXN ZAR HKD"
CURRENCIES = {code: code for code in CURRENCY_CODES.split()}
CURRENCIES.update({"₹": "INR", "€": "EUR", "£": "GBP", "US$": "USD", "CA$": "CAD", "A$": "AUD"})
CURRENCY_TOKEN = "|".join(re.escape(token) for token in sorted(CURRENCIES, key=len, reverse=True))
CURRENCY = rf"(?<![A-Za-z])(?:{CURRENCY_TOKEN})(?![A-Za-z])"
MONEY_TOKEN = rf"(?:{CURRENCY_TOKEN}|\$)"
MONEY = re.compile(
    rf"(-)?\s*(?:{MONEY_TOKEN}\s*)?(-?[0-9][0-9., \u00a0\u202f'’]*?)"
    rf"(?:\s*{MONEY_TOKEN})?", re.I,
)
IDENTIFIER = r"(?=[A-Z0-9/_-]*[0-9])[A-Z0-9][A-Z0-9/_-]{0,79}"
NUMBER_LABELS = {
    "invoice": re.compile(rf"^(?:tax\s+)?invoice(?:\s+(?:number|no\.?|id))?\s*(?:#\s*:?|:|-)?\s*({IDENTIFIER})(?=\s|$)", re.I),
    "purchase_order": re.compile(rf"^(?:purchase\s+order|PO)(?:\s+(?:number|no\.?|id))?\s*[:#]?\s*({IDENTIFIER})(?=\s|$)", re.I),
}
INVOICE_NUMBER_HEADING = re.compile(r"(?:tax\s+)?invoice\s+(?:number|no\.?|id|#)\s*[:=]?", re.I)
INVOICE_NUMBER_VALUE = re.compile(IDENTIFIER, re.I)
PO_REFERENCE = re.compile(rf"^(?:purchase\s+order|PO)(?:\s+(?:reference|number|no\.?|id))?\s*[:#]?\s*({IDENTIFIER})(?=\s|$)", re.I)
LABELED = {
    "issue_date": r"(?:invoice|issue|order|purchase order) date|date (?:of issue|issued)|date",
    "due_date": r"(?:payment )?due date|payment due(?: on)?|due on",
    "delivery_date": r"(?:expected )?delivery date",
    "vendor": r"vendor(?: name)?|supplier(?: name)?|seller|sold by|issued by",
    "buyer": r"buyer(?: name)?|customer(?: name)?|bill(?:ed)? to|sold to|invoice to",
    "vendor_tax_id": r"(?:supplier |vendor |seller )?(?:gstin|tax id)",
    "buyer_tax_id": r"(?:buyer|customer) (?:gstin|tax id)",
    "payment_terms": r"(?:payment )?terms",
    "currency": r"currency",
    "subtotal": r"sub[ -]?total|taxable (?:amount|value|subtotal)|net (?:amount|total)|total excl(?:uding|\.)? (?:tax|vat)",
    "discount": r"(?:total )?discount",
    "tax": r"(?:total )?(?:tax|gst|vat|sales tax)(?:\s*\(\d+(?:[.,]\d+)?%\))?|(?:tax|vat) total",
    "shipping": r"(?:shipping|delivery)(?: (?:charges|fee))?|freight",
    "printed_total": r"grand total|total(?: amount| due| payable)?|amount due|(?:invoice|order|approved) total|total incl(?:uding|\.)? (?:tax|vat)",
}
LABEL_PATTERNS = {
    name: re.compile(rf"^(?:{label})(?:\s*[:=]\s*|\s{{2,}}|\s+-\s+)(\S.*?)\s*$", re.I)
    for name, label in LABELED.items()
}
MONEY_FIELDS = {"subtotal", "discount", "tax", "shipping", "printed_total"}
DATE_FIELDS = {"issue_date", "due_date", "delivery_date"}
ITEM = re.compile(r"^([0-9]+(?:\.[0-9]{1,4})?)\s+(.{1,120}?)\s+(?:at|@)\s+(.+?)(?:\s+each)?$", re.I)


TABLE_COLUMNS = {
    "item": "description", "description": "description", "item description": "description",
    "product": "description", "description of goods": "description", "service": "description", "activity": "description", "sku": "sku", "item code": "sku", "qty": "quantity",
    "quantity": "quantity", "hours": "quantity", "units": "quantity", "uom": "unit_of_measure", "unit": "unit_of_measure",
    "unit price": "unit_price", "price per unit": "unit_price", "hourly rate": "unit_price", "rate": "unit_price", "discount": "discount",
    "tax": "tax", "line total": "line_total", "amount": "line_total", "taxable value": "line_total",
}
TABLE_AMOUNTS = {"quantity", "unit_price", "discount", "tax", "line_total"}


def table_cells(source):
    return [part.strip() for part in re.split(r"\||\t+| {2,}", source.strip("| "))]


def table_item(columns, cells, currency):
    if len(columns) != len(cells):
        return None
    values = {
        name: parse_document_amount(cell, currency) if name in TABLE_AMOUNTS else cell or None
        for name, cell in zip(columns, cells) if name
    }
    if values.get("quantity") is None and "quantity" in columns:
        raw_quantity = cells[columns.index("quantity")]
        quantity_unit = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(hrs?|hours?|pcs?|pieces?|each|ea|units?)", raw_quantity, re.I)
        if quantity_unit:
            values["quantity"] = parse_document_amount(quantity_unit[1], currency)
            unit = quantity_unit[2].casefold()
            values.setdefault("unit_of_measure", "hour" if unit.startswith("h") else "each")
    if values.get("description") and values.get("quantity") is not None and values.get("unit_price") is not None:
        return values
    return None


def parse_amount(raw, currency=None):
    text = raw.strip()
    accounting_negative = text.startswith("(") and text.endswith(")")
    if accounting_negative:
        text = text[1:-1].strip()
    match = MONEY.fullmatch(text)
    if match is None:
        return None
    leading_minus, amount = match.groups()
    minus = amount.startswith("-")
    if sum(bool(sign) for sign in (leading_minus, minus, accounting_negative)) > 1:
        return None
    amount = amount.lstrip("-").replace("\u00a0", " ").replace("\u202f", " ").replace("’", "'")
    code = canonical_currency(raw) or currency
    decimal_comma = (
        "," in amount and "." in amount and amount.rindex(",") > amount.rindex(".")
    ) or (
        code in {"EUR", "SEK", "NOK", "DKK", "PLN"} and
        bool(re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:[ .][0-9]{3})+),[0-9]{1,2}", amount))
    )
    decimal_separator = "," if decimal_comma else "."
    whole, separator, fraction = amount.partition(decimal_separator)
    if separator and not re.fullmatch(r"[0-9]{1,4}", fraction):
        return None
    group_separator = r"[ .'’]" if decimal_comma else r"[, '’]"
    groups = set(re.findall(group_separator, whole))
    if len(groups) > 1:
        return None
    if groups:
        group = re.escape(groups.pop())
        western = re.fullmatch(rf"[0-9]{{1,3}}(?:{group}[0-9]{{3}})+", whole)
        indian = (
            not decimal_comma and "," in whole and
            re.fullmatch(r"[0-9]{1,2}(?:,[0-9]{2})+,[0-9]{3}", whole)
        )
        if not (western or indian):
            return None
        whole = re.sub(group, "", whole)
    if not re.fullmatch(r"[0-9]{1,16}", whole):
        return None
    try:
        value = Decimal(whole + ("." + fraction if separator else ""))
    except InvalidOperation:
        return None
    return -value if leading_minus or minus or accounting_negative else value


GST_COMPONENT = re.compile(r"^(CGST|SGST|UTGST|IGST)(?:\s*@?\s*\d+(?:\.\d+)?%)?\s*[:=]?\s{2,}(.+)$", re.I)
INR_WORDS = re.compile(r"^amount in words:\s*(?:indian rupees|rupees)\b", re.I)
GSTIN = re.compile(r"^GSTIN:\s*([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z])$", re.I)


def parse_document_amount(raw, currency):
    # Some PDFs map an unsupported rupee glyph to I or square. Require explicit
    # INR wording on the page before treating that leading token as currency.
    if currency == "INR":
        raw = re.sub(r"^[I■□�]\s+(?=\d)", "INR ", raw.strip())
    return parse_amount(raw, currency)


def parse_date(raw):
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d %b %Y", "%d %B %Y", "%d-%b-%Y",
                "%b %d, %Y", "%B %d, %Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    candidates = set()
    for fmt in ("%m/%d/%Y", "%d/%m/%Y"):
        try:
            candidates.add(datetime.strptime(raw, fmt).date())
        except ValueError:
            continue
    return next(iter(candidates)) if len(candidates) == 1 else None


def canonical_currency(raw):
    codes = {CURRENCIES[token.upper()] for token in re.findall(CURRENCY, raw, re.I)}
    return next(iter(codes)) if len(codes) == 1 else None


def extract(kind, page_rows, *, assist=None):
    fields = {}
    evidence = {}
    conflicts = set()
    items = []
    currency_sources = {}
    vendor_headers = []

    def capture(field, value, source, page, method):
        if value is None or field in conflicts:
            return
        if field in fields:
            if fields[field] != value:
                fields.pop(field)
                evidence.pop(field)
                conflicts.add(field)
            return
        fields[field] = value
        evidence[field] = dict(field=field, page_number=page, source_text=source,
                               normalized_value=str(value), method=method, validation_outcome="recognized")

    for row in page_rows:
        page, method = row["page_number"], row["method"]
        lines = row["text"].splitlines()
        columns = []
        billing_block = False
        gst_components = {}
        rupee_line = next((line.strip() for line in lines if INR_WORDS.match(line.strip())), None)
        declared_currencies = {
            canonical_currency(match[1]) for line in lines
            if (match := LABEL_PATTERNS["currency"].fullmatch(line.strip()))
        } - {None}
        page_currency = "INR" if rupee_line else (
            next(iter(declared_currencies)) if len(declared_currencies) == 1 else None
        )
        if rupee_line:
            currency_sources.setdefault("INR", (rupee_line, page, method))
        for index, raw_line in enumerate(lines):
            source = raw_line.strip()
            cells = table_cells(source)
            header_cells = [re.sub(r"\s*\([^()]+\)$", "", cell).lower() for cell in cells]
            headings = [TABLE_COLUMNS.get(cell) for cell in header_cells]
            if {"description", "quantity", "unit_price"} <= set(headings):
                columns = headings
                billing_block = False
                continue
            item = table_item(columns, cells, page_currency) if columns else None
            if item:
                items.append(dict(item, page_number=page, source_text=source))
                for column, cell in zip(columns, cells):
                    if column in TABLE_AMOUNTS - {"quantity"} and item.get(column) is not None:
                        code = canonical_currency(cell)
                        if code:
                            currency_sources.setdefault(code, (source, page, method))
                continue
            if source:
                columns = []

            if cells and cells[0].strip(":").lower() in {"bill to", "billed to"}:
                billing_block = True
                buyer_line = next((line.strip() for line in lines[index + 1:] if line.strip()), "")
                buyer = table_cells(buyer_line)[0]
                if buyer and re.search(r"[A-Za-z]", buyer):
                    capture("buyer", buyer, buyer_line, page, method)
                continue
            if billing_block and GSTIN.fullmatch(source):
                capture("buyer_tax_id", GSTIN.fullmatch(source)[1], source, page, method)
                continue
            if len(cells) == 2 and cells[1].lower() == "tax invoice":
                capture("vendor", cells[0], source, page, method)
            elif kind == "invoice" and index < 4 and len(cells) == 2 and cells[1].casefold() == "invoice":
                candidate = cells[0]
                following = lines[index + 1].strip() if index + 1 < len(lines) else ""
                first_cell = table_cells(following)[0]
                if re.fullmatch(r"[A-Z][A-Z &.'-]{2,60}", candidate):
                    if (re.fullmatch(r"[A-Z][A-Z &.'-]{2,40}", first_cell)
                            and not re.search(r"\b(?:INVOICE|SAMPLE|DATE|BILL TO)\b", first_cell)):
                        vendor_headers.append((candidate + " " + first_cell, source + "\n" + following, page, method))
                    else:
                        vendor_headers.append((candidate, source, page, method))
            source_segment = next((cell for cell in cells if re.match(
                r"^(?:invoice\s+(?:no\.?|number|date)|due date)\s*:", cell, re.I
            )), source) if kind == "invoice" else source
            number = NUMBER_LABELS[kind].match(source_segment)
            gst = GST_COMPONENT.fullmatch(source)
            if gst and (amount := parse_document_amount(gst[2], page_currency)) is not None:
                gst_components.setdefault(gst[1].upper(), []).append((index, amount))
            if number:
                capture("document_number", number[1], source, page, method)
                # A dedicated header followed by a named organization is a common letterhead layout.
                if number.end() == len(source) and index + 1 < len(lines):
                    next_line = lines[index + 1].strip()
                    if re.fullmatch(r"[A-Za-z][A-Za-z &.'()-]{3,100}", next_line) and re.search(
                        r"\b(?:supplies|limited|ltd|inc|llc|corp|corporation|pvt|llp|company|gmbh)\b",
                        next_line, re.I,
                    ):
                        vendor_headers.append((next_line, next_line, page, method))
            elif kind == "invoice" and index + 1 < len(lines):
                positions = [column for column, cell in enumerate(cells) if INVOICE_NUMBER_HEADING.fullmatch(cell)]
                if len(positions) == 1:
                    value_line = lines[index + 1]
                    values = table_cells(value_line.strip())
                    if len(values) == len(cells):
                        value = values[positions[0]]
                        if INVOICE_NUMBER_VALUE.fullmatch(value):
                            header_source = (raw_line + "\n" + value_line).strip()
                            capture("document_number", value, header_source, page, method)
                            for field in ("issue_date", "due_date", "payment_terms"):
                                for label, cell in zip(cells, values):
                                    if re.fullmatch(rf"(?:{LABELED[field]})\s*[:=]?", label, re.I):
                                        value = parse_date(cell) if field in DATE_FIELDS else cell or None
                                        capture(field, value, header_source, page, method)
            reference = PO_REFERENCE.match(source) if kind == "invoice" else None
            if reference:
                capture("po_reference", reference[1], source, page, method)
            for name, pattern in LABEL_PATTERNS.items():
                field_source = source
                match = pattern.fullmatch(source_segment)
                if match is None and len(cells) > 1:
                    match = next((candidate for cell in cells if (candidate := pattern.fullmatch(cell))), None)
                if match is None and index + 1 < len(lines) and re.fullmatch(
                    rf"(?:{LABELED[name]})\s*[:=]?", source, re.I
                ) and name in MONEY_FIELDS | DATE_FIELDS | {"currency"}:
                    match = pattern.fullmatch(source.rstrip(":=") + ": " + lines[index + 1].strip())
                    if match:
                        field_source = (raw_line + "\n" + lines[index + 1]).strip()
                if match is None:
                    continue
                if name in MONEY_FIELDS:
                    value = parse_document_amount(match[1], page_currency)
                elif name in DATE_FIELDS:
                    value = parse_date(match[1])
                elif name == "currency":
                    value = canonical_currency(match[1])
                else:
                    value = match[1]
                capture(name, value, field_source, page, method)
                if name in MONEY_FIELDS and value is not None:
                    code = canonical_currency(match[1])
                    if code:
                        currency_sources.setdefault(code, (field_source, page, method))
            item_match = ITEM.fullmatch(source.split("|", 1)[-1].strip())
            if item_match:
                quantity, description, unit_price = item_match.groups()
                quantity, price = parse_amount(quantity), parse_amount(unit_price)
                if quantity is not None and price is not None:
                    items.append(dict(description=description, quantity=quantity, unit_price=price,
                                      page_number=page, source_text=source))
                    code = canonical_currency(unit_price)
                    if code:
                        currency_sources.setdefault(code, (source, page, method))

        if set(gst_components) in ({"CGST", "SGST"}, {"CGST", "UTGST"}, {"IGST"}) and all(
            len(values) == 1 for values in gst_components.values()
        ):
            entries = sorted(values[0] for values in gst_components.values())
            total = sum(amount for _, amount in entries)
            if abs(total) < Decimal("1e16"):
                source = "\n".join(lines[entries[0][0]:entries[-1][0] + 1]).strip()
                capture("tax", total, source, page, method)

    if "vendor" not in fields:
        for candidate in vendor_headers:
            capture("vendor", *candidate)

    if len(currency_sources) == 1:
        code, location = next(iter(currency_sources.items()))
        capture("currency", code, *location)
    elif len(currency_sources) > 1:
        fields.pop("currency", None)
        evidence.pop("currency", None)
        conflicts.add("currency")

    if assist is not None:
        status, accepted = assist(kind, page_rows, fields, conflicts)
        fields["assistance_status"] = status
        for field, value, source in accepted:
            fields[field] = value
            evidence[field] = source

    warnings = []
    if conflicts:
        labels = ", ".join(name.replace("_", " ") for name in sorted(conflicts))
        warnings.append(f"Conflicting values found for {labels}.")
    if {"subtotal", "discount", "tax", "shipping"} <= fields.keys():
        calculated = fields["subtotal"] - fields["discount"] + fields["tax"] + fields["shipping"]
        if abs(calculated) < Decimal("1e16"):
            fields["calculated_total"] = calculated
            if "printed_total" in fields and fields["printed_total"] != calculated:
                warnings.append("Printed total differs from the total calculated using the labeled amounts.")
                evidence["printed_total"]["validation_outcome"] = "mismatch"
    if warnings:
        fields["validation_warning"] = " ".join(warnings)
    return fields, list(evidence.values()), items


def save_extraction(db, version_id, kind, page_rows, *, assist=None):
    fields, evidence, items = extract(kind, page_rows, assist=assist)
    # Reset omitted fields on reprocessing so a value cannot outlive its evidence.
    values = {column.name: fields.get(column.name) for column in extractions.c if column.name != "version_id"}
    db.execute(insert(extractions).values(version_id=version_id, **values).on_conflict_do_update(
        index_elements=[extractions.c.version_id], set_=values,
    ))
    for table, rows in ((field_evidence, evidence), (line_items, items)):
        db.execute(table.delete().where(table.c.version_id == version_id))
        if table is field_evidence:
            rows = [dict(provider=None, model=None) | row for row in rows]
        if table is line_items:
            columns = [column.name for column in line_items.c if column.name not in {"version_id", "position"}]
            rows = [dict({name: row.get(name) for name in columns}, position=index)
                    for index, row in enumerate(rows, 1)]
        if rows:
            db.execute(table.insert(), [dict(row, version_id=version_id) for row in rows])


def read_extraction(db, version_id):
    header = db.execute(extractions.select().where(extractions.c.version_id == version_id)).mappings().first()
    if header is None:
        return None
    evidence = db.execute(field_evidence.select().where(field_evidence.c.version_id == version_id)).mappings()
    items = db.execute(select(line_items).where(line_items.c.version_id == version_id)
                       .order_by(line_items.c.position)).mappings()

    def serialize(row):
        return {
            key: (format(value, "f") if isinstance(value, Decimal) else value.isoformat() if isinstance(value, date)
                  else value)
            for key, value in row.items() if key != "version_id"
        }

    fields = serialize(header)
    status = fields.pop("assistance_status")
    sources = {
        entry["field"]: {key: value for key, value in serialize(entry).items()
                         if key not in {"provider", "model"} or value is not None}
        for entry in evidence
    }
    result = dict(fields=fields, evidence=sources, items=[serialize(entry) for entry in items])
    if status is not None:
        result["assistance_status"] = status
    return result
