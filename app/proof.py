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
MAX_PIXELS = 6_000_000  # a letter page at IMAGE_WIDTH is 3.7 million; a very tall page is drawn smaller


def render_scale(width: float, height: float) -> float:
    """IMAGE_WIDTH pixels wide, unless that would make the picture bigger than MAX_PIXELS."""
    # 0.995: the renderer rounds each side up to a whole pixel, which must not push it over.
    return min(IMAGE_WIDTH / width, 0.995 * (MAX_PIXELS / (width * height)) ** 0.5)


def open_page(pdf: pdfium.PdfDocument, page_number: int) -> pdfium.PdfPage:
    if not 1 <= page_number <= len(pdf):
        raise IndexError(f"no page {page_number}")
    return pdf[page_number - 1]


@lru_cache(maxsize=128)
def page_image(pdf_path: str, page_number: int) -> bytes:
    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(pdf_path)
        try:
            page = open_page(pdf, page_number)
            image = page.render(scale=render_scale(*page.get_size())).to_pil().convert("RGB")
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
            page = open_page(pdf, page_number)
            if page.get_rotation() != 0:
                return []  # rotated pages are shown without a highlight
            width, height = page.get_size()
            text_page = page.get_textpage()
            total_chars = text_page.count_chars()

            standalone: list[list[float]] = []
            inside_longer_number: list[list[float]] = []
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
