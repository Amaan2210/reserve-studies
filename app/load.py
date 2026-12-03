"""Step 3: load the checked JSON into PostgreSQL.

    uv run python -m app.load

The app also runs this on startup, so the database always matches the files:
the eight studies in data/verified, plus any study a visitor uploaded.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
VERIFIED = Path(os.environ.get("DATA_DIR", ROOT / "data" / "verified"))
UPLOADS = Path(os.environ.get("UPLOAD_DIR", ROOT / "data" / "uploads"))
SCHEMA = Path(__file__).with_name("schema.sql")

# Filled in by pipeline/verify.py; absent if a file was loaded without being checked.
CHECK_COLUMNS = [
    "starting_reserve_balance_check",
    "fully_funded_balance_check",
    "current_annual_contribution_check",
    "recommended_annual_contribution_check",
    "recommended_special_assessment_check",
]

DEFAULT_URL = "postgresql://spend:spend@127.0.0.1:5432/spend"


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_URL)


def insert_record(conn: psycopg.Connection, record: dict, uploaded: bool = False) -> int:
    """Insert one checked study with its components, schedule and yearly totals."""
    study, source, checks = record["study"], record["source"], record.get("checks", {})
    numbers = checks.get("numbers", {})
    study_id = conn.execute(
        """
        insert into study (
            slug, community_name, display_name, city, state, units, property_type, firm, study_type,
            report_date, fiscal_year_start, start_year, source_url, pdf_file, pdf_pages, uploaded,
            starting_reserve_balance, starting_reserve_balance_page, starting_reserve_balance_check,
            fully_funded_balance, fully_funded_balance_page, fully_funded_balance_check,
            percent_funded, percent_funded_page,
            current_annual_contribution, current_annual_contribution_page,
            current_annual_contribution_check,
            recommended_annual_contribution, recommended_annual_contribution_page,
            recommended_annual_contribution_check,
            recommended_special_assessment, recommended_special_assessment_page,
            recommended_special_assessment_check,
            inflation_rate_pct, interest_rate_pct,
            numbers_checked, numbers_confirmed, notes, model, extracted_at, read_seconds
        ) values (
            %(slug)s, %(community_name)s, %(display_name)s, %(city)s, %(state)s, %(units)s, %(property_type)s,
            %(firm)s, %(study_type)s, %(report_date)s, %(fiscal_year_start)s, %(start_year)s,
            %(source_url)s, %(pdf_file)s, %(pdf_pages)s, %(uploaded)s,
            %(starting_reserve_balance)s, %(starting_reserve_balance_page)s, %(starting_reserve_balance_check)s,
            %(fully_funded_balance)s, %(fully_funded_balance_page)s, %(fully_funded_balance_check)s,
            %(percent_funded)s, %(percent_funded_page)s,
            %(current_annual_contribution)s, %(current_annual_contribution_page)s,
            %(current_annual_contribution_check)s,
            %(recommended_annual_contribution)s, %(recommended_annual_contribution_page)s,
            %(recommended_annual_contribution_check)s,
            %(recommended_special_assessment)s, %(recommended_special_assessment_page)s,
            %(recommended_special_assessment_check)s,
            %(inflation_rate_pct)s, %(interest_rate_pct)s,
            %(numbers_checked)s, %(numbers_confirmed)s, %(notes)s, %(model)s, %(extracted_at)s, %(read_seconds)s
        ) returning id
        """,
        {
            **{key: study.get(key) for key in CHECK_COLUMNS},
            **study,
            "slug": source["slug"],
            "display_name": source.get("name") or study["community_name"],
            "uploaded": uploaded,
            "numbers_checked": sum(numbers.values()) if numbers else None,
            "numbers_confirmed": numbers.get("found", 0) + numbers.get("moved", 0) if numbers else None,
            "start_year": int(study["fiscal_year_start"][:4]),
            "source_url": source.get("url") or "",
            "pdf_file": source["file"],
            "pdf_pages": checks.get("pdf_pages"),
            "model": record.get("model"),
            "extracted_at": record.get("extracted_at"),
            "read_seconds": record.get("read_seconds"),
        },
    ).fetchone()[0]

    for component in study["components"]:
        component_id = conn.execute(
            """
            insert into component (
                study_id, category, name, quantity, useful_life_years, remaining_life_years,
                life_as_printed, first_event_year, cost, cost_low, cost_high, source_page, cost_check
            ) values (
                %(study_id)s, %(category)s, %(name)s, %(quantity)s, %(useful_life_years)s,
                %(remaining_life_years)s, %(life_as_printed)s, %(first_event_year)s, %(cost)s,
                %(cost_low)s, %(cost_high)s, %(source_page)s, %(cost_check)s
            ) returning id
            """,
            {**component, "cost_check": component.get("cost_check"), "study_id": study_id},
        ).fetchone()[0]
        for expense in component["scheduled"]:
            conn.execute(
                """
                insert into scheduled_expense (study_id, component_id, year, amount, source_page, page_check)
                values (%s, %s, %s, %s, %s, %s)
                """,
                (study_id, component_id, expense["year"], expense["amount"],
                 expense["source_page"], expense.get("check")),
            )

    assign_building_parts(conn, study_id)

    sums = {y["year"]: y for y in checks.get("years", [])}
    for total in study["annual_totals"]:
        year_check = sums.get(total["year"], {})
        conn.execute(
            """
            insert into annual_total (study_id, year, amount, source_page, page_check, components_sum, matches)
            values (%s, %s, %s, %s, %s, %s, %s)
            on conflict do nothing
            """,
            (study_id, total["year"], total["amount"], total["source_page"], total.get("check"),
             year_check.get("components_sum"), year_check.get("matches")),
        )
    return study_id


def assign_building_parts(conn: psycopg.Connection, study_id: int) -> None:
    """Put each component under one building part: the first rule in part_rule that matches."""
    conn.execute(
        """
        update component c
        set part_id = coalesce(
            (select r.part_id from part_rule r
             where (coalesce(c.category, '') || ' ' || c.name) ~* r.pattern
             order by r.position limit 1),
            (select id from building_part where name = 'Other')
        )
        where c.study_id = %s
        """,
        (study_id,),
    )


def load(conn: psycopg.Connection, data_dir: Path = VERIFIED, uploads_dir: Path = UPLOADS) -> int:
    """Rebuild every table from the JSON files. Returns the number of studies loaded."""
    with conn.transaction():
        conn.execute(SCHEMA.read_text(encoding="utf-8"))
        count = 0
        for path in sorted(data_dir.glob("*.json")):
            insert_record(conn, json.loads(path.read_text(encoding="utf-8")))
            count += 1
        if uploads_dir.exists():
            for path in sorted(uploads_dir.glob("*.json")):
                insert_record(conn, json.loads(path.read_text(encoding="utf-8")), uploaded=True)
                count += 1
    return count


def main() -> int:
    with psycopg.connect(database_url()) as conn:
        count = load(conn)
    print(f"Loaded {count} studies into PostgreSQL.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
