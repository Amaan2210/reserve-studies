"""Step 2: check the model's work against the PDFs, with no AI involved.

    uv run python -m pipeline.verify

For every dollar figure the model recorded, look at the text of the page it
cited and confirm the figure is printed there. Each figure ends up marked:

    found      printed on the cited page
    moved      not on the cited page, but found with the component's name on a
               nearby page; the page link is corrected
    not_found  could not be confirmed (shown with a warning mark on the site)

It also checks that each study's per-component schedule adds up to the study's
own yearly totals. Results are written to data/verified/.
"""

from __future__ import annotations

import json
import re
import sys
import threading
from pathlib import Path

import pypdfium2 as pdfium

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
EXTRACTED = ROOT / "data" / "extracted"
VERIFIED = ROOT / "data" / "verified"

PDFIUM_LOCK = threading.Lock()  # the PDF library must not be used from two threads at once

NEARBY_PAGES = 3  # how far from the cited page to look for a misnumbered citation
SUM_TOLERANCE = 0.01  # a year's components may differ from the study's total by 1% (rounding)


def page_texts(pdf_path: Path) -> list[str]:
    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(pdf_path)
        try:
            return [page.get_textpage().get_text_range() for page in pdf]
        finally:
            pdf.close()


def digits_only(text: str) -> str:
    """Page text with thousands separators removed, so 232,400 and 232400 both match."""
    return re.sub(r"(?<=\d)[,  ](?=\d{3}\b)", "", text)


def number_on_page(amount: float, page_text: str, glued: bool = False) -> bool:
    """Is this amount printed on the page?

    Normally the number must stand alone. With glued=True it may sit inside a
    longer run of digits: some PDFs store a table row with no gaps between
    columns, so a unit price, a per-phase cost and a total read as one string.
    That looser match is only used for numbers of five digits or more.
    """
    whole = str(int(round(amount)))
    candidates = {whole}
    if abs(amount - round(amount)) > 0.004:
        candidates.add(f"{amount:.2f}")
    if glued:
        return len(whole) >= 5 and whole in page_text
    return any(re.search(rf"(?<![\d.]){re.escape(c)}(?!\d)", page_text) for c in candidates)


def name_on_page(name: str, page_text: str) -> bool:
    words = [w for w in re.findall(r"[a-z]{4,}", name.lower())]
    if not words:
        return True
    lowered = page_text.lower()
    hits = sum(1 for w in words if w in lowered)
    return hits >= max(1, len(words) // 2)


def check(
    amount: float | None,
    page: int | None,
    pages: list[str],
    name: str | None = None,
    also_accept: tuple[float, ...] = (),
) -> tuple[str, int | None]:
    """Return (status, page). Page may be corrected when status is 'moved'.

    also_accept lists other printed forms of the same figure, e.g. the monthly
    amount behind a yearly contribution.
    """
    if amount is None or page is None:
        return "not_found", page
    amounts = (amount, *also_accept)
    in_range = 1 <= page <= len(pages)
    if in_range and any(number_on_page(a, pages[page - 1]) for a in amounts):
        return "found", page
    for distance in range(1, NEARBY_PAGES + 1):
        for candidate in (page - distance, page + distance):
            if (
                1 <= candidate <= len(pages)
                and any(number_on_page(a, pages[candidate - 1]) for a in amounts)
                and (name is None or name_on_page(name, pages[candidate - 1]))
            ):
                return "moved", candidate
    if in_range and number_on_page(amount, pages[page - 1], glued=True):
        return "found", page
    return "not_found", page


def verify_study(record: dict, pdf_path: Path | None = None) -> dict:
    study = record["study"]
    pages = [digits_only(text) for text in page_texts(pdf_path or RAW / record["source"]["file"])]
    tally = {"found": 0, "moved": 0, "not_found": 0}

    def mark(holder: dict, value_key: str, page_key: str, check_key: str, name: str | None = None,
             also_accept: tuple[float, ...] = ()):
        if not holder.get(value_key):  # nothing to look for when the figure is absent or zero
            holder[check_key] = None
            return
        status, page = check(holder[value_key], holder.get(page_key), pages, name, also_accept)
        holder[check_key], holder[page_key] = status, page
        tally[status] += 1

    mark(study, "starting_reserve_balance", "starting_reserve_balance_page", "starting_reserve_balance_check")
    mark(study, "fully_funded_balance", "fully_funded_balance_page", "fully_funded_balance_check")
    for key in ("current_annual_contribution", "recommended_annual_contribution"):
        monthly = (study[key] / 12,) if study.get(key) else ()
        mark(study, key, f"{key}_page", f"{key}_check", also_accept=monthly)
    mark(study, "recommended_special_assessment", "recommended_special_assessment_page",
         "recommended_special_assessment_check")

    for component in study["components"]:
        mark(component, "cost", "source_page", "cost_check", component["name"])
        for expense in component["scheduled"]:
            mark(expense, "amount", "source_page", "check", component["name"])
    for total in study["annual_totals"]:
        mark(total, "amount", "source_page", "check")

    # Do the per-component amounts add up to the study's own total for each year?
    by_year: dict[int, float] = {}
    for component in study["components"]:
        for expense in component["scheduled"]:
            by_year[expense["year"]] = by_year.get(expense["year"], 0) + expense["amount"]
    year_checks = []
    for total in study["annual_totals"]:
        ours = by_year.get(total["year"], 0.0)
        theirs = total["amount"]
        gap = abs(ours - theirs)
        matches = gap <= max(SUM_TOLERANCE * max(theirs, ours), 5)
        year_checks.append({"year": total["year"], "components_sum": ours, "study_total": theirs, "matches": matches})

    record["checks"] = {
        "pdf_pages": len(pages),
        "numbers": tally,
        "years": year_checks,
    }
    return record


def main() -> int:
    VERIFIED.mkdir(parents=True, exist_ok=True)
    files = sorted(EXTRACTED.glob("*.json"))
    if not files:
        print("Nothing in data/extracted yet. Run pipeline.extract first.")
        return 1
    sources = {s["slug"]: s for s in json.loads((ROOT / "data" / "sources.json").read_text(encoding="utf-8"))}
    for path in files:
        record = json.loads(path.read_text(encoding="utf-8"))
        record["source"] = sources[path.stem]  # the source list is the one place names and links are kept
        record = verify_study(record)
        (VERIFIED / path.name).write_text(json.dumps(record, indent=2), encoding="utf-8")
        numbers = record["checks"]["numbers"]
        years = record["checks"]["years"]
        total = sum(numbers.values())
        print(
            f"{path.stem:20s} numbers on cited page {numbers['found']}/{total}"
            f"  page corrected {numbers['moved']}  not found {numbers['not_found']}"
            f"  yearly totals match {sum(y['matches'] for y in years)}/{len(years)}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
