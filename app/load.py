"""Step 3: load the checked JSON into PostgreSQL.

    uv run python -m app.load                     # the checked studies in data/verified
    uv run python -m app.load --import-uploads    # once: uploads saved as files before the database kept them

Safe to run any number of times. A checked study is matched by its slug and
replaced only when its file has changed. Uploaded studies are never touched:
an upload is inserted once, when it is read, and the database is its record.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import ColumnElement, delete, func, literal, select, update
from sqlalchemy.orm import Session

from app.db import new_session
from app.models import AnnualTotal, BuildingPart, Component, PartRule, ScheduledExpense, Study

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
VERIFIED = Path(os.environ.get("DATA_DIR", ROOT / "data" / "verified"))
UPLOADS = Path(os.environ.get("UPLOAD_DIR", ROOT / "data" / "uploads"))

# The study fields stored as they are in the JSON.
STUDY_FIELDS = [
    "community_name", "city", "state", "units", "property_type", "firm", "study_type",
    "starting_reserve_balance", "starting_reserve_balance_page", "starting_reserve_balance_check",
    "fully_funded_balance", "fully_funded_balance_page", "fully_funded_balance_check",
    "percent_funded", "percent_funded_page",
    "current_annual_contribution", "current_annual_contribution_page", "current_annual_contribution_check",
    "recommended_annual_contribution", "recommended_annual_contribution_page",
    "recommended_annual_contribution_check",
    "recommended_special_assessment", "recommended_special_assessment_page", "recommended_special_assessment_check",
    "inflation_rate_pct", "interest_rate_pct", "notes",
]
COMPONENT_FIELDS = [
    "category", "name", "quantity", "useful_life_years", "remaining_life_years", "life_as_printed",
    "first_event_year", "cost", "cost_low", "cost_high", "source_page", "cost_check",
]


def insert_record(session: Session, record: dict, uploaded: bool = False, sha256: str | None = None) -> Study:
    """Add one checked study with its components, schedule and yearly totals. The caller commits."""
    study, source, checks = record["study"], record["source"], record.get("checks", {})
    numbers = checks.get("numbers", {})
    fiscal_year_start = date.fromisoformat(study["fiscal_year_start"])
    row = Study(
        **{key: study.get(key) for key in STUDY_FIELDS},
        slug=source["slug"],
        source_sha256=sha256,
        display_name=source.get("name") or study["community_name"],
        report_date=date.fromisoformat(study["report_date"]) if study.get("report_date") else None,
        fiscal_year_start=fiscal_year_start,
        start_year=fiscal_year_start.year,
        source_url=source.get("url") or "",
        pdf_file=source["file"],
        pdf_pages=checks.get("pdf_pages"),
        uploaded=uploaded,
        numbers_checked=sum(numbers.values()) if numbers else None,
        numbers_confirmed=numbers.get("found", 0) + numbers.get("moved", 0) if numbers else None,
        model=record.get("model"),
        extracted_at=datetime.fromisoformat(record["extracted_at"]) if record.get("extracted_at") else None,
        read_seconds=record.get("read_seconds"),
    )
    session.add(row)
    session.flush()

    for item in study["components"]:
        component = Component(study_id=row.id, **{key: item.get(key) for key in COMPONENT_FIELDS})
        session.add(component)
        session.flush()
        session.add_all(
            ScheduledExpense(study_id=row.id, component_id=component.id, year=expense["year"],
                             amount=expense["amount"], source_page=expense["source_page"],
                             page_check=expense.get("check"))
            for expense in item["scheduled"]
        )

    sums = {y["year"]: y for y in checks.get("years", [])}
    seen_years = set()
    for total in study["annual_totals"]:
        if total["year"] in seen_years:   # a study that prints a year twice keeps the first
            continue
        seen_years.add(total["year"])
        year_check = sums.get(total["year"], {})
        session.add(AnnualTotal(
            study_id=row.id, year=total["year"], amount=total["amount"], source_page=total["source_page"],
            page_check=total.get("check"), components_sum=year_check.get("components_sum"),
            matches=year_check.get("matches"),
        ))
    session.flush()
    assign_building_parts(session, row.id)
    return row


def building_part_for(text: ColumnElement[str]) -> ColumnElement[int]:
    """The building part for a component's "category name": the first rule in part_rule that matches.

    Matched in PostgreSQL, because its regular expressions ("\\y" for a word boundary) are not Python's.
    """
    first_rule = (
        select(PartRule.part_id)
        .where(text.regexp_match(PartRule.pattern, flags="i"))
        .order_by(PartRule.position)
        .limit(1)
        .scalar_subquery()
    )
    other = select(BuildingPart.id).where(BuildingPart.name == "Other").scalar_subquery()
    return func.coalesce(first_rule, other)


def assign_building_parts(session: Session, study_id: int) -> None:
    """Put each component of one study under one building part."""
    text = func.coalesce(Component.category, "") + literal(" ") + Component.name
    session.execute(update(Component).where(Component.study_id == study_id).values(part_id=building_part_for(text)))


def load_checked(session: Session, data_dir: Path = VERIFIED) -> dict[str, int]:
    """Make the checked studies in the database match the files in data_dir, by slug. Commits."""
    files = {}
    for path in sorted(data_dir.glob("*.json")):
        content = path.read_bytes()
        record = json.loads(content)
        files[record["source"]["slug"]] = (record, hashlib.sha256(content).hexdigest())
    stored = {row.slug: row for row in session.scalars(select(Study).where(Study.uploaded.is_(False)))}
    counts = {"added": 0, "replaced": 0, "unchanged": 0, "removed": 0}

    for slug in stored.keys() - files.keys():
        session.execute(delete(Study).where(Study.id == stored[slug].id))
        counts["removed"] += 1
    for slug, (record, sha256) in files.items():
        existing = stored.get(slug)
        if existing is not None and existing.source_sha256 == sha256:
            counts["unchanged"] += 1
            continue
        if existing is not None:
            session.execute(delete(Study).where(Study.id == existing.id))
            session.flush()
        insert_record(session, record, sha256=sha256)
        counts["replaced" if existing is not None else "added"] += 1
    session.commit()
    return counts


def import_uploads(session: Session, uploads_dir: Path = UPLOADS) -> int:
    """Add uploads that were saved only as files, before the database kept them. Commits."""
    if not uploads_dir.exists():
        return 0
    known = set(session.scalars(select(Study.slug)))
    count = 0
    for path in sorted(uploads_dir.glob("u-*.json")):
        if path.stem in known:
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        record["source"]["slug"] = path.stem
        insert_record(session, record, uploaded=True)
        count += 1
    session.commit()
    return count


def main(argv: list[str]) -> int:
    with new_session() as session:
        if "--import-uploads" in argv:
            print(f"Imported {import_uploads(session)} uploaded studies.")
        else:
            counts = load_checked(session)
            print("Checked studies: " + ", ".join(f"{n} {what}" for what, n in counts.items()) + ".")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
