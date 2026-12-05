"""The database: tables, the two read-only views, and the checks on fixed-choice fields.

The tables are created by the migrations in migrations/versions/, not from these classes.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

PROPERTY_TYPES = ("condo", "townhome", "single-family", "mixed")
CHECK_RESULTS = ("found", "moved", "not_found")   # set by pipeline/verify.py for each dollar figure
JOB_STEPS = ("waiting", "reading", "checking", "loading", "done", "failed")

Money = Numeric(14, 2)


def one_of(column: str, values: tuple[str, ...]) -> str:
    return f"{column} in ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    })


class BuildingPart(Base):
    """One catalog of building parts, so communities that name things differently can be compared."""

    __tablename__ = "building_part"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text, unique=True)
    position: Mapped[int]                      # display order


class PartRule(Base):
    """Tried in order against "category name", ignoring case. The first rule that matches wins."""

    __tablename__ = "part_rule"

    position: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    pattern: Mapped[str] = mapped_column(Text)  # PostgreSQL regular expression
    part_id: Mapped[int] = mapped_column(ForeignKey("building_part.id"))


class Study(Base):
    """One reserve study: the community, its money, and where each figure is printed."""

    __tablename__ = "study"
    __table_args__ = (
        CheckConstraint(one_of("property_type", PROPERTY_TYPES), name="property_type"),
        *(
            CheckConstraint(one_of(f"{field}_check", CHECK_RESULTS), name=f"{field}_check")
            for field in ("starting_reserve_balance", "fully_funded_balance", "current_annual_contribution",
                          "recommended_annual_contribution", "recommended_special_assessment")
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(Text, unique=True)
    source_sha256: Mapped[str | None] = mapped_column(String(64))  # of the checked JSON file it was loaded from
    community_name: Mapped[str] = mapped_column(Text)              # as printed in the study
    display_name: Mapped[str] = mapped_column(Text)
    city: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    units: Mapped[int | None]
    property_type: Mapped[str | None] = mapped_column(Text)
    firm: Mapped[str | None] = mapped_column(Text)
    study_type: Mapped[str | None] = mapped_column(Text)
    report_date: Mapped[date | None] = mapped_column(Date)
    fiscal_year_start: Mapped[date] = mapped_column(Date)
    start_year: Mapped[int]
    source_url: Mapped[str] = mapped_column(Text)
    pdf_file: Mapped[str] = mapped_column(Text)
    pdf_pages: Mapped[int | None]
    uploaded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # a visitor's upload

    starting_reserve_balance: Mapped[Decimal] = mapped_column(Money)
    starting_reserve_balance_page: Mapped[int | None]
    starting_reserve_balance_check: Mapped[str | None] = mapped_column(Text)

    fully_funded_balance: Mapped[Decimal | None] = mapped_column(Money)  # null when the study reports none
    fully_funded_balance_page: Mapped[int | None]
    fully_funded_balance_check: Mapped[str | None] = mapped_column(Text)

    percent_funded: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))  # as printed in the study
    percent_funded_page: Mapped[int | None]

    current_annual_contribution: Mapped[Decimal | None] = mapped_column(Money)
    current_annual_contribution_page: Mapped[int | None]
    current_annual_contribution_check: Mapped[str | None] = mapped_column(Text)
    recommended_annual_contribution: Mapped[Decimal | None] = mapped_column(Money)
    recommended_annual_contribution_page: Mapped[int | None]
    recommended_annual_contribution_check: Mapped[str | None] = mapped_column(Text)
    recommended_special_assessment: Mapped[Decimal | None] = mapped_column(Money)
    recommended_special_assessment_page: Mapped[int | None]
    recommended_special_assessment_check: Mapped[str | None] = mapped_column(Text)
    inflation_rate_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    interest_rate_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))

    numbers_checked: Mapped[int | None]       # dollar figures looked up in the PDF by pipeline/verify.py
    numbers_confirmed: Mapped[int | None]     # of those, how many were found on their page
    notes: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    read_seconds: Mapped[int | None]          # how long the model took, for uploads


class Component(Base):
    __tablename__ = "component"
    __table_args__ = (CheckConstraint(one_of("cost_check", CHECK_RESULTS), name="cost_check"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("study.id", ondelete="CASCADE"), index=True)
    category: Mapped[str | None] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    quantity: Mapped[str | None] = mapped_column(Text)
    useful_life_years: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    remaining_life_years: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    life_as_printed: Mapped[str | None] = mapped_column(Text)
    first_event_year: Mapped[int | None]
    cost: Mapped[Decimal] = mapped_column(Money)
    cost_low: Mapped[Decimal | None] = mapped_column(Money)
    cost_high: Mapped[Decimal | None] = mapped_column(Money)
    source_page: Mapped[int | None]
    cost_check: Mapped[str | None] = mapped_column(Text)
    part_id: Mapped[int | None] = mapped_column(ForeignKey("building_part.id"), index=True)  # set by part_rule


class ScheduledExpense(Base):
    """What the study itself schedules for each component in its first five years."""

    __tablename__ = "scheduled_expense"
    __table_args__ = (
        CheckConstraint(one_of("page_check", CHECK_RESULTS), name="page_check"),
        Index("ix_scheduled_expense_study_id_year", "study_id", "year"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("study.id", ondelete="CASCADE"))
    component_id: Mapped[int] = mapped_column(ForeignKey("component.id", ondelete="CASCADE"), index=True)
    year: Mapped[int]
    amount: Mapped[Decimal] = mapped_column(Money)
    source_page: Mapped[int | None]
    page_check: Mapped[str | None] = mapped_column(Text)


class AnnualTotal(Base):
    """The study's own total line per year, kept to check our component rows add up."""

    __tablename__ = "annual_total"
    __table_args__ = (CheckConstraint(one_of("page_check", CHECK_RESULTS), name="page_check"),)

    study_id: Mapped[int] = mapped_column(ForeignKey("study.id", ondelete="CASCADE"), primary_key=True)
    year: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    amount: Mapped[Decimal] = mapped_column(Money)
    source_page: Mapped[int | None]
    page_check: Mapped[str | None] = mapped_column(Text)
    components_sum: Mapped[Decimal | None] = mapped_column(Money)
    matches: Mapped[bool | None]


class UploadJob(Base):
    """A visitor's upload while it is read, checked and loaded, and afterwards as its record."""

    __tablename__ = "upload_job"
    __table_args__ = (CheckConstraint(one_of("step", JOB_STEPS), name="step"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)   # also the study's slug once it is loaded
    filename: Mapped[str] = mapped_column(Text)
    pages: Mapped[int]
    step: Mapped[str] = mapped_column(Text, default="waiting")
    components: Mapped[int] = mapped_column(default=0)
    numbers_found: Mapped[int | None]
    numbers_moved: Mapped[int | None]
    numbers_not_found: Mapped[int | None]
    error: Mapped[str | None] = mapped_column(Text)            # shown to the visitor
    expected_seconds: Mapped[int | None]                       # worked out at the start, from earlier uploads
    # What the progress page shows while the AI is still writing: tryit.shown().
    read_so_far: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ---------------------------------------------------------------- the two views, read-only
#
# Defined in the first migration. "Fully funded" and percent funded are worked out in
# study_summary, so the formula lives in one place; see that migration for it.

VIEWS = ("study_summary", "component_summary")

study_summary = Table(
    "study_summary", Base.metadata,
    *(Column(c.name, c.type, primary_key=c.primary_key) for c in Study.__table__.columns),
    Column("component_count", Integer),
    Column("replacement_cost", Money),
    Column("fully_funded_calc", Money),
    Column("due_five_years", Money),
    Column("fully_funded_shown", Money),
    Column("fully_funded_basis", Text),        # 'reported' or 'calculated'
    Column("percent_funded_shown", Numeric),
    info={"is_view": True},
)

component_summary = Table(
    "component_summary", Base.metadata,
    Column("id", Integer, primary_key=True),
    Column("slug", Text),
    Column("community", Text),
    Column("uploaded", Boolean),
    Column("building_part", Text),
    Column("study_category", Text),
    Column("component", Text),
    Column("cost", Money),
    Column("source_page", Integer),
    Column("cost_check", Text),
    Column("useful_life_years", Numeric(6, 2)),
    Column("remaining_life_years", Numeric(6, 2)),
    Column("next_due_year", Integer),
    Column("due_five_years", Money),
    info={"is_view": True},
)
