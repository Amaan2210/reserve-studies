"""Checks that need no API key and no database."""

from pathlib import Path

import pytest

from pipeline.models import Study, strict_schema
from pipeline.partial import PartialJson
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


def test_a_document_still_being_written_gives_its_complete_part():
    reading = PartialJson()
    assert reading.value() == {}
    assert reading.feed('{"city": "Vail", "components": [{"name": "Roof, flat", "cost": 2324')
    # The cost may have more digits to come, so it is not shown yet. A comma inside a name is not a break.
    assert reading.value() == {"city": "Vail", "components": [{"name": "Roof, flat"}]}
    assert not reading.feed("00")
    assert reading.feed(', "source_page": 41}')
    assert reading.value() == {"city": "Vail", "components": [{"name": "Roof, flat", "cost": 232400}]}


def test_a_document_fed_one_character_at_a_time_ends_up_whole():
    import json

    whole = {"name": 'He said "no", {twice} [loudly] \\', "units": None, "rate": 2.5,
             "components": [{"name": "Roof", "scheduled": [{"year": 2024, "amount": 5.0}, {"year": 2026, "amount": 7}]},
                            {"name": "Fence", "scheduled": []}], "notes": ""}
    reading, seen = PartialJson(), []
    for char in json.dumps(whole):
        if reading.feed(char):
            seen.append(reading.value())
    assert seen[-1] == whole
    assert all(isinstance(value, dict) and value for value in seen)        # never a broken document on the way
    assert [len(value.get("components", [])) for value in seen] == sorted(len(v.get("components", [])) for v in seen)


def test_text_that_is_not_json_gives_nothing():
    reading = PartialJson()
    reading.feed("Sorry, I cannot read this file, and here is why")
    assert reading.value() == {}
