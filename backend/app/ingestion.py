import os
import subprocess

import pymupdf

MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 50


def validate_pdf(data: bytes) -> int:
    if not data:
        raise ValueError("The file is empty.")
    if not data.startswith(b"%PDF-"):
        raise ValueError("Choose a PDF file.")
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if pdf.is_encrypted or pdf.needs_pass:
                raise ValueError("Password-protected PDFs are unsupported.")
            if not 1 <= len(pdf) <= MAX_PAGES:
                raise ValueError(f"A PDF must contain 1 to {MAX_PAGES} pages.")
            for page in pdf:
                page.get_displaylist()
            return len(pdf)
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise ValueError("The PDF could not be read.") from exc


def extract_page(page):
    text = page.get_text(sort=True).strip()
    if sum(character.isalnum() for character in text) >= 12:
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
