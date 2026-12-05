"""Tables, building parts and their keyword rules, and the two views.

Revision ID: 0001
Revises:
Create Date: 2026-12-05
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

CHECK_RESULTS = "('found', 'moved', 'not_found')"
MONEY = sa.Numeric(14, 2)

BUILDING_PARTS = [
    ("Roofs", 1), ("Facade, siding and paint", 2), ("Structure and garages", 3),
    ("Balconies, decks and railings", 4), ("Windows and doors", 5), ("Roads and asphalt", 6),
    ("Sidewalks and concrete", 7), ("Drains and gutters", 8), ("Building systems", 9),
    ("Pool", 10), ("Grounds and landscaping", 11), ("Fences, gates and walls", 12),
    ("Lighting", 13), ("Interiors", 14), ("Other", 99),
]

# Every study names its components its own way ("Roofs, Asphalt Shingles, Phased",
# "Bay Club Shingle Roof - Replace"). These rules put them all under the same part so
# communities can be compared. Tried in order against "category name", ignoring case;
# the first that matches wins. PostgreSQL regular expressions: \y is a word boundary.
PART_RULES = [
    (10, r"roof|skylight|chimney", "Roofs"),
    (20, r"\ypool|\yspa\y|jacuzzi", "Pool"),
    (25, r"garage/entrance|structural|parking (deck|garage|structure)|foundation", "Structure and garages"),
    (30, r"facade|building ext(erior)?\y", "Facade, siding and paint"),
    (40, r"asphalt|pavement", "Roads and asphalt"),
    (50, r"\ylights?\y|light fixture|light pole", "Lighting"),
    (60, r"irrigation|landscap|\ytrees?\y|groundcover|\yponds?\y|playground|site furni|gazebo|bridge|mailbox|\ysign",
     "Grounds and landscaping"),
    (70, r"downspout|gutters? & spouts|catch basin|storm|drain|erosion|sump", "Drains and gutters"),
    (80, r"hvac|heat pump|heater|elec\.|electric|plumb|water|generator|elevator|\yfans?\y|sprinkler|fire|"
         r"surveillance|telephone|laundry|rfid|operator|mechanical", "Building systems"),
    (90, r"fenc|\ygates?\y|perimeter wall|retaining wall", "Fences, gates and walls"),
    (100, r"balcon|\ydecks?\y|rail|stairs", "Balconies, decks and railings"),
    (110, r"window|door|slider", "Windows and doors"),
    (120, r"concrete|conc\.|sidewalk|walkway|flatwork|curb|porch|traffic coat", "Sidewalks and concrete"),
    (130, r"interior|carpet|floor|lobby|room|remodel|refurbish|fitness|exercise|oven|refrigerator", "Interiors"),
    (140, r"siding|stucco|paint|cladding|exterior|sealant|caulk|\ywalls?\y", "Facade, siding and paint"),
]

# One row per community with the funding position.
#
# "Fully funded" is the standard reserve study measure: for each component,
# cost x (years used / useful life), added up. Work that is due now counts in
# full. Where a study prints its own figure we show that. Where it does not,
# we calculate it the same way from the study's component list and say so.
STUDY_SUMMARY = """
create view study_summary as
with calculated as (
    select
        study_id,
        count(*) as component_count,
        sum(cost) as replacement_cost,
        round(sum(case
            when remaining_life_years = 0 then cost
            when useful_life_years > 0 and remaining_life_years is not null then
                cost * least(greatest(useful_life_years - remaining_life_years, 0), useful_life_years)
                     / useful_life_years
        end), 2) as fully_funded_calc
    from component
    group by study_id
),
due as (
    select study_id, sum(amount) as due_five_years
    from scheduled_expense
    group by study_id
)
select
    s.*,
    c.component_count,
    c.replacement_cost,
    c.fully_funded_calc,
    coalesce(d.due_five_years, 0) as due_five_years,
    coalesce(s.fully_funded_balance, c.fully_funded_calc) as fully_funded_shown,
    case when s.fully_funded_balance is not null then 'reported' else 'calculated' end as fully_funded_basis,
    coalesce(
        s.percent_funded,
        100 * s.starting_reserve_balance / nullif(coalesce(s.fully_funded_balance, c.fully_funded_calc), 0)
    ) as percent_funded_shown
from study s
left join calculated c on c.study_id = s.id
left join due d on d.study_id = s.id
"""

# One row per component, ready to search: its community, its building part,
# and what the study schedules for it in its first five years.
COMPONENT_SUMMARY = """
create view component_summary as
select
    c.id,
    s.slug,
    s.display_name                              as community,
    s.uploaded,
    p.name                                      as building_part,
    c.category                                  as study_category,
    c.name                                      as component,
    c.cost,
    c.source_page,
    c.cost_check,
    c.useful_life_years,
    c.remaining_life_years,
    coalesce(c.first_event_year, s.start_year + ceil(c.remaining_life_years)::integer) as next_due_year,
    coalesce(e.due_five_years, 0)               as due_five_years
from component c
join study s on s.id = c.study_id
join building_part p on p.id = c.part_id
left join (
    select component_id, sum(amount) as due_five_years from scheduled_expense group by component_id
) e on e.component_id = c.id
"""


def checked(column: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(f"{column} in {CHECK_RESULTS}", name=column)


def upgrade() -> None:
    building_part = op.create_table(
        "building_part",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.Text, nullable=False, unique=True),
        sa.Column("position", sa.Integer, nullable=False),
    )
    part_rule = op.create_table(
        "part_rule",
        sa.Column("position", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("pattern", sa.Text, nullable=False),
        sa.Column("part_id", sa.Integer, sa.ForeignKey("building_part.id"), nullable=False),
    )

    money_checks = ("starting_reserve_balance", "fully_funded_balance", "current_annual_contribution",
                    "recommended_annual_contribution", "recommended_special_assessment")
    op.create_table(
        "study",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("slug", sa.Text, nullable=False, unique=True),
        sa.Column("source_sha256", sa.String(64)),
        sa.Column("community_name", sa.Text, nullable=False),
        sa.Column("display_name", sa.Text, nullable=False),
        sa.Column("city", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("units", sa.Integer),
        sa.Column("property_type", sa.Text),
        sa.Column("firm", sa.Text),
        sa.Column("study_type", sa.Text),
        sa.Column("report_date", sa.Date),
        sa.Column("fiscal_year_start", sa.Date, nullable=False),
        sa.Column("start_year", sa.Integer, nullable=False),
        sa.Column("source_url", sa.Text, nullable=False),
        sa.Column("pdf_file", sa.Text, nullable=False),
        sa.Column("pdf_pages", sa.Integer),
        sa.Column("uploaded", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("starting_reserve_balance", MONEY, nullable=False),
        sa.Column("starting_reserve_balance_page", sa.Integer),
        sa.Column("starting_reserve_balance_check", sa.Text),
        sa.Column("fully_funded_balance", MONEY),
        sa.Column("fully_funded_balance_page", sa.Integer),
        sa.Column("fully_funded_balance_check", sa.Text),
        sa.Column("percent_funded", sa.Numeric(6, 2)),
        sa.Column("percent_funded_page", sa.Integer),
        sa.Column("current_annual_contribution", MONEY),
        sa.Column("current_annual_contribution_page", sa.Integer),
        sa.Column("current_annual_contribution_check", sa.Text),
        sa.Column("recommended_annual_contribution", MONEY),
        sa.Column("recommended_annual_contribution_page", sa.Integer),
        sa.Column("recommended_annual_contribution_check", sa.Text),
        sa.Column("recommended_special_assessment", MONEY),
        sa.Column("recommended_special_assessment_page", sa.Integer),
        sa.Column("recommended_special_assessment_check", sa.Text),
        sa.Column("inflation_rate_pct", sa.Numeric(5, 2)),
        sa.Column("interest_rate_pct", sa.Numeric(5, 2)),
        sa.Column("numbers_checked", sa.Integer),
        sa.Column("numbers_confirmed", sa.Integer),
        sa.Column("notes", sa.Text),
        sa.Column("model", sa.Text),
        sa.Column("extracted_at", sa.DateTime(timezone=True)),
        sa.Column("read_seconds", sa.Integer),
        sa.CheckConstraint("property_type in ('condo', 'townhome', 'single-family', 'mixed')", name="property_type"),
        *(checked(f"{field}_check") for field in money_checks),
    )

    op.create_table(
        "component",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("study_id", sa.Integer, sa.ForeignKey("study.id", ondelete="CASCADE"), nullable=False),
        sa.Column("category", sa.Text),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("quantity", sa.Text),
        sa.Column("useful_life_years", sa.Numeric(6, 2)),
        sa.Column("remaining_life_years", sa.Numeric(6, 2)),
        sa.Column("life_as_printed", sa.Text),
        sa.Column("first_event_year", sa.Integer),
        sa.Column("cost", MONEY, nullable=False),
        sa.Column("cost_low", MONEY),
        sa.Column("cost_high", MONEY),
        sa.Column("source_page", sa.Integer),
        sa.Column("cost_check", sa.Text),
        sa.Column("part_id", sa.Integer, sa.ForeignKey("building_part.id")),
        checked("cost_check"),
    )
    op.create_index("ix_component_study_id", "component", ["study_id"])
    op.create_index("ix_component_part_id", "component", ["part_id"])

    op.create_table(
        "scheduled_expense",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("study_id", sa.Integer, sa.ForeignKey("study.id", ondelete="CASCADE"), nullable=False),
        sa.Column("component_id", sa.Integer, sa.ForeignKey("component.id", ondelete="CASCADE"), nullable=False),
        sa.Column("year", sa.Integer, nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("source_page", sa.Integer),
        sa.Column("page_check", sa.Text),
        checked("page_check"),
    )
    op.create_index("ix_scheduled_expense_study_id_year", "scheduled_expense", ["study_id", "year"])
    op.create_index("ix_scheduled_expense_component_id", "scheduled_expense", ["component_id"])

    op.create_table(
        "annual_total",
        sa.Column("study_id", sa.Integer, sa.ForeignKey("study.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("year", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("source_page", sa.Integer),
        sa.Column("page_check", sa.Text),
        sa.Column("components_sum", MONEY),
        sa.Column("matches", sa.Boolean),
        checked("page_check"),
    )

    op.create_table(
        "upload_job",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("filename", sa.Text, nullable=False),
        sa.Column("pages", sa.Integer, nullable=False),
        sa.Column("step", sa.Text, nullable=False),
        sa.Column("components", sa.Integer, nullable=False),
        sa.Column("numbers_found", sa.Integer),
        sa.Column("numbers_moved", sa.Integer),
        sa.Column("numbers_not_found", sa.Integer),
        sa.Column("error", sa.Text),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("step in ('waiting', 'reading', 'checking', 'loading', 'done', 'failed')", name="step"),
    )
    op.create_index("ix_upload_job_started_at", "upload_job", ["started_at"])

    op.execute(STUDY_SUMMARY)
    op.execute(COMPONENT_SUMMARY)

    op.bulk_insert(building_part, [{"name": name, "position": position} for name, position in BUILDING_PARTS])
    part_ids = dict(op.get_bind().execute(sa.select(building_part.c.name, building_part.c.id)).all())
    op.bulk_insert(part_rule, [
        {"position": position, "pattern": pattern, "part_id": part_ids[part]}
        for position, pattern, part in PART_RULES
    ])


def downgrade() -> None:
    op.execute("drop view component_summary")
    op.execute("drop view study_summary")
    for table in ("upload_job", "annual_total", "scheduled_expense", "component", "study", "part_rule",
                  "building_part"):
        op.drop_table(table)
