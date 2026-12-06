"""Regenerate the synthetic PDF fixtures with PyMuPDF."""
from pathlib import Path

import pymupdf

directory = Path(__file__).resolve().parent
with pymupdf.open() as invoice:
    page = invoice.new_page()
    page.insert_text((65, 85), "INVOICE INV-1001\nNorthfield Office Supplies\nPurchase order PO-9001", fontsize=19)
    page = invoice.new_page()
    page.insert_text((65, 85), "INV-1001 | 12 keyboards at INR 1000 each\nTax: INR 0\nShipping: INR 0\nTotal: INR 12000", fontsize=19)
    invoice.save(directory / "INV-1001-digital.pdf")

with pymupdf.open() as source, pymupdf.open() as scanned:
    page = source.new_page()
    page.insert_text((65, 85), "PURCHASE ORDER PO-9001\nNorthfield Office Supplies\n10 keyboards at INR 1000 each\nTotal: INR 10000", fontsize=22)
    raster = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csGRAY)
    target = scanned.new_page()
    target.insert_image(target.rect, pixmap=raster)
    scanned.save(directory / "PO-9001-scanned.pdf", deflate=True)

with pymupdf.open() as invoice:
    page = invoice.new_page()
    page.insert_text((65, 85), "Invoice INV-OLLAMA-1\nService provider: Example Services\nTotal: EUR 120", fontsize=18)
    invoice.save(directory / "INV-OLLAMA-alternate-label.pdf")
