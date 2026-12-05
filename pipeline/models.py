"""The shape of one reserve study after extraction.

Every dollar figure carries the PDF page it was read from, so the website can
link each number back to its source page.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

# How many years of upcoming spending we pull from each study, counted from
# the study's own first year.
OUTLOOK_YEARS = 5


class ScheduledExpense(BaseModel):
    year: int = Field(description="Fiscal year the study schedules this spend in.")
    amount: float = Field(description="Dollar amount as printed for that year (the study's inflated figure).")
    source_page: int = Field(description="PDF page the amount is printed on.")


class Component(BaseModel):
    category: str = Field(description="Section heading the component sits under, e.g. 'Building Exteriors'.")
    name: str = Field(description="Component name as printed, without the study's own item number.")
    quantity: str | None = Field(description="Quantity as printed, e.g. '22,740 square yards'. Null if not given.")
    useful_life_years: float | None = Field(description="Useful life in years. Null if the study gives none.")
    remaining_life_years: float | None = Field(description="Remaining useful life in years. Null if not given.")
    life_as_printed: str | None = Field(
        description="Only when the study prints a range or phrase instead of single numbers, "
        "e.g. 'UL 15 to 20, RUL 4'. Otherwise null."
    )  # the numeric fields then hold the midpoint of the range
    first_event_year: int | None = Field(
        description="First year the study expects to spend on this component, if printed."
    )
    cost: float = Field(description="Current-dollar cost to replace or repair the whole component once.")
    cost_low: float | None = Field(description="Low end of the cost range, if the study prints a range.")
    cost_high: float | None = Field(description="High end of the cost range, if the study prints a range.")
    source_page: int = Field(description="PDF page where this component's life and cost figures are printed.")
    scheduled: list[ScheduledExpense] = Field(
        description="Spending the study schedules for this component in its first five fiscal years. Empty if none."
    )


class AnnualTotal(BaseModel):
    year: int
    amount: float = Field(description="The study's own total reserve spending for this year, across all components.")
    source_page: int


class Study(BaseModel):
    community_name: str
    city: str
    state: str = Field(description="Two-letter US state code.")
    units: int | None = Field(
        description="Number of homes or units. If only counts by home type are printed, add them. Null if not stated."
    )
    property_type: Literal["condo", "townhome", "single-family", "mixed"]
    firm: str = Field(description="Company that prepared the study.")
    study_type: str = Field(description="Level of service as printed, e.g. 'Full' or 'Update With-Site-Visit'.")
    report_date: date = Field(description="Date the report was prepared.")
    fiscal_year_start: date = Field(description="First day of the fiscal year the study covers.")

    starting_reserve_balance: float = Field(description="Reserve cash at the start of the study period.")
    starting_reserve_balance_page: int

    fully_funded_balance: float | None = Field(
        description="The study's 'fully funded' or 'ideal' reserve balance. Null if the study does not report one."
    )
    fully_funded_balance_page: int | None

    percent_funded: float | None = Field(description="Percent funded as printed, e.g. 39.6. Null if not reported.")
    percent_funded_page: int | None

    current_annual_contribution: float | None = Field(
        description="What the community currently pays into reserves per year. Convert monthly figures to yearly."
    )
    current_annual_contribution_page: int | None
    recommended_annual_contribution: float | None = Field(
        description="What the study recommends paying in per year for the first year. Convert monthly to yearly."
    )
    recommended_annual_contribution_page: int | None

    recommended_special_assessment: float | None = Field(
        description="Special assessment the study recommends, if any. Null if it recommends none."
    )
    recommended_special_assessment_page: int | None
    inflation_rate_pct: float | None
    interest_rate_pct: float | None

    components: list[Component]
    annual_totals: list[AnnualTotal] = Field(
        description="The study's own total spending per year for its first five fiscal years."
    )
    notes: str = Field(
        description="One or two sentences on anything unclear or unusual in this study. Empty if nothing."
    )


def strict_schema(model: type[BaseModel]) -> dict:
    """Turn a pydantic model into the JSON schema the API's structured output accepts.

    Every object must list all its properties as required and forbid extras.
    """
    schema = model.model_json_schema()

    def walk(node):
        if isinstance(node, dict):
            node.pop("title", None)
            node.pop("default", None)
            if node.get("type") == "object":
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(schema)
    return schema
