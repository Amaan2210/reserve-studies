"""Show a number on the page it was read from.

Renders a PDF page as an image and finds where a given dollar figure is printed
on it, so the website can draw a highlight over the exact spot.
"""

from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path

import pypdfium2 as pdfium

from pipeline.verify import PDFIUM_LOCK

IMAGE_WIDTH = 1700  # pixels; wide enough to read the small print in landscape tables


@lru_cache(maxsize=128)
def page_image(pdf_path: str, page_number: int) -> bytes:
    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(pdf_path)
        try:
            page = pdf[page_number - 1]
            width, _ = page.get_size()
            image = page.render(scale=IMAGE_WIDTH / width).to_pil().convert("RGB")
        finally:
            pdf.close()
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def printed_forms(amount: float) -> list[str]:
    whole = int(round(amount))
    forms = [f"{whole:,}", str(whole)]
    if abs(amount - whole) > 0.004:
        forms = [f"{amount:,.2f}", f"{amount:.2f}", *forms]
    return list(dict.fromkeys(forms))


@lru_cache(maxsize=2048)
def find_on_page(pdf_path: str, page_number: int, amount: float) -> list[list[float]]:
    """Where the amount is printed, as boxes [left, top, width, height] in fractions of the page."""
    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(pdf_path)
        try:
            page = pdf[page_number - 1]
            if page.get_rotation() != 0:
                return []  # rotated pages are shown without a highlight
            width, height = page.get_size()
            text_page = page.get_textpage()
            total_chars = text_page.count_chars()

            standalone, inside_longer_number = [], []
            for form in printed_forms(amount):
                searcher = text_page.search(form)
                while (match := searcher.get_next()) is not None:
                    index, count = match
                    before = text_page.get_text_range(index - 1, 1) if index > 0 else " "
                    after = text_page.get_text_range(index + count, 1) if index + count < total_chars else " "
                    boxes = [text_page.get_charbox(i) for i in range(index, index + count)]
                    left = min(b[0] for b in boxes)
                    bottom = min(b[1] for b in boxes)
                    right = max(b[2] for b in boxes)
                    top = max(b[3] for b in boxes)
                    box = [left / width, 1 - top / height, (right - left) / width, (top - bottom) / height]
                    glued = before.isdigit() or before in ",." or after.isdigit()
                    (inside_longer_number if glued else standalone).append(box)
                if standalone:
                    break
            return standalone or inside_longer_number
        finally:
            pdf.close()


def locate(pdf_path: Path, page_number: int, amount: float, monthly: bool = False) -> list[list[float]]:
    boxes = find_on_page(str(pdf_path), page_number, amount)
    if not boxes and monthly:  # a yearly contribution the study prints per month
        boxes = find_on_page(str(pdf_path), page_number, amount / 12)
    return boxes
