import os
import subprocess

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


def native_text(page):
    text = page.get_text(sort=True).strip()
    return text, sum(character.isalnum() for character in text) >= 12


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
