import os
import re
import subprocess
from pathlib import Path

import pymupdf

MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 50


INLINE_LIMIT_BYTES = 5 * 1024 * 1024
INLINE_LIMIT_PAGES = 10


def validate_pdf(data: bytes, *, max_pages=MAX_PAGES) -> int:
    if not data:
        raise ValueError("The file is empty.")
    if not data.startswith(b"%PDF-"):
        raise ValueError("Choose a PDF file.")
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if pdf.is_encrypted or pdf.needs_pass:
                raise ValueError("Password-protected PDFs are unsupported.")
            if not 1 <= len(pdf) <= max_pages:
                raise ValueError(f"A PDF must contain 1 to {max_pages} pages.")
            for page in pdf:
                page.get_displaylist()
            return len(pdf)
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise ValueError("The PDF could not be read.") from exc


def image_set_to_pdf(images: list[tuple[str, bytes]], *, max_pages=MAX_PAGES) -> bytes:
    if not 1 <= len(images) <= max_pages:
        raise ValueError(f"A document must contain 1 to {max_pages} pages.")

    with pymupdf.open() as combined:
        for filename, data in images:
            extension = Path(filename).suffix.lower()
            filetype = {".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png"}.get(extension)
            if filetype is None:
                raise ValueError("Choose JPEG or PNG images.")
            if not data:
                raise ValueError("An image file is empty.")
            try:
                with pymupdf.open(stream=data, filetype=filetype) as image:
                    if len(image) != 1:
                        raise ValueError("Each image must contain exactly one page.")
                    image_pdf = image.convert_to_pdf()
                with pymupdf.open(stream=image_pdf, filetype="pdf") as page:
                    combined.insert_pdf(page)
            except (pymupdf.FileDataError, RuntimeError) as exc:
                raise ValueError("A JPEG or PNG image could not be read.") from exc
        return combined.tobytes(garbage=4, deflate=True)


def layout_text(page):
    """Keep cells on the same visual row even if the PDF draws them in separate blocks."""
    words = sorted(page.get_text("words"), key=lambda word: ((word[1] + word[3]) / 2, word[0]))
    rows = []
    for word in words:
        center = (word[1] + word[3]) / 2
        if not rows or abs(center - rows[-1][0]) > 3:
            rows.append((center, []))
        rows[-1][1].append(word)

    lines = []
    for _, row in rows:
        line = []
        right = None
        for left, _, end, _, value, *_ in sorted(row, key=lambda word: word[0]):
            if right is not None:
                line.append("   " if left - right > 12 else " ")
            line.append(value)
            right = end
        lines.append("".join(line))
    return "\n".join(lines)


def native_text(page):
    text = page.get_text(sort=True).strip()
    usable = sum(character.isalnum() for character in text) >= 12
    if usable and re.search(r"\b(?:invoice|purchase order|description|qty|subtotal)\b", text, re.I):
        laid_out = layout_text(page)
        if any(
            re.search(r"\binvoice\s+(?:number|no\.?|id)\b", row, re.I) and "   " in row
            or all(re.search(pattern, row, re.I) for pattern in (
                r"\b(?:description|item|service|product)\b", r"\b(?:qty|quantity|hours)\b",
                r"\b(?:rate|price)\b",
            ))
            for row in laid_out.splitlines()
        ):
            text = laid_out
    return text, usable


def digital_pages(data):
    rows = []
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            for page in pdf:
                text, usable = native_text(page)
                if not usable:
                    raise ValueError(f"Page {page.number + 1} needs OCR. Upload a digital PDF with searchable text.")
                rows.append(dict(page_number=page.number + 1, text=text.replace("\x00", ""),
                                 method="native", warning=None))
    except RuntimeError as exc:
        raise ValueError("The PDF text could not be read.") from exc
    return rows


def extract_page(page):
    text, usable = native_text(page)
    if usable:
        return text, "native", None
    try:
        # Bound the raster dimensions even when the PDF declares an unusually large page.
        zoom = min(3, 2400 / max(page.rect.width, page.rect.height, 1))
        png = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom),
                              colorspace=pymupdf.csGRAY, alpha=False).tobytes("png")
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "eng"], input=png, capture_output=True,
            check=True, timeout=45, env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
        scanned = result.stdout.decode("utf-8", errors="replace").strip()
    except (OSError, subprocess.SubprocessError, RuntimeError):
        return text, "ocr", "OCR failed for this page."
    if not scanned:
        return text, "ocr", "OCR found no readable text."
    return scanned, "ocr", None


def ocr_pages(data):
    rows = []
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            for page in pdf:
                text, method, warning = extract_page(page)
                rows.append(dict(page_number=page.number + 1, text=text.replace("\x00", ""),
                                 method=method, warning=warning))
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise ValueError("The PDF could not be read.") from exc
    return rows
