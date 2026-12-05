"""Checks that need no API key and no database."""

from pathlib import Path

import pytest

from pipeline.models import Study, strict_schema
from pipeline.verify import check, digits_only, number_on_page, page_texts

RAW = Path(__file__).resolve().parent.parent / "data" / "raw"


def test_schema_is_strict_everywhere():
    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                yield node
            for value in node.values():
                yield from objects(value)
        elif isinstance(node, list):
            for item in node:
                yield from objects(item)

    found = list(objects(strict_schema(Study)))
    assert len(found) >= 4
    for obj in found:
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])


def test_number_matching():
    text = digits_only("Fiber Cement Siding - Replace  25  8  $232,400  $1,035")
    assert number_on_page(232400, text)
    assert number_on_page(1035, text)
    assert not number_on_page(32400, text)   # must not match inside a longer number
    assert not number_on_page(2324, text)


@pytest.fixture(scope="module")
def pinnacle_pages():
    return [digits_only(t) for t in page_texts(RAW / "pinnacle-ute-creek.pdf")]


def test_real_pdf_number_is_found_on_its_page(pinnacle_pages):
    # The executive summary table is the 5th page of the file (its footer says "4").
    assert check(232400, 5, pinnacle_pages, "Fiber Cement Siding - Replace") == ("found", 5)


def test_wrong_page_is_corrected(pinnacle_pages):
    status, page = check(232400, 4, pinnacle_pages, "Fiber Cement Siding - Replace")
    assert (status, page) == ("moved", 5)


def test_made_up_number_is_not_found(pinnacle_pages):
    assert check(987654, 5, pinnacle_pages, "Fiber Cement Siding - Replace")[0] == "not_found"


def test_number_glued_to_its_neighbours_is_still_found():
    # How one Reserve Advisors table row reads in the PDF text: 64.00 | 232,000 | 928,000
    row = ["Balconies, Wood, Replacement, Phased 2037 to 35 12 to 15 64.00232000928000 5.6%"]
    assert check(928000, 1, row, "Balconies, Wood, Replacement, Phased") == ("found", 1)
    assert check(928, 1, row)[0] == "not_found"      # too short to trust inside a longer number


def test_yearly_contribution_printed_as_monthly(pinnacle_pages):
    # The study prints $2,875 a month; we store $34,500 a year.
    assert check(34500, 4, pinnacle_pages, also_accept=(2875,))[0] == "found"


@pytest.mark.parametrize("path", sorted((RAW.parent / "verified").glob("*.json")), ids=lambda p: p.stem)
def test_stored_studies_fit_the_model(path):
    import json

    study = Study.model_validate(json.loads(path.read_text(encoding="utf-8"))["study"])
    assert study.fiscal_year_start.year >= 2018 and study.property_type
