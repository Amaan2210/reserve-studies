"""Loads a made-up study into the test database and renders the pages.

Needs PostgreSQL running (docker compose up -d db). Skipped otherwise.
"""

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete, func, literal, select

import app.main
import app.tryit as tryit
from app.load import building_part_for, import_uploads
from app.models import BuildingPart, Study, component_summary, study_summary


def test_fully_funded_is_calculated_when_the_study_gives_none(client, db):
    row = db.execute(select(study_summary)).mappings().one()
    # Roof: 100,000 x 15/20 used = 75,000. Fence: 10,000 x 5/5 = 10,000.
    assert row["fully_funded_shown"] == 85000
    assert row["fully_funded_basis"] == "calculated"
    assert round(float(row["percent_funded_shown"]), 1) == round(100 * 50000 / 85000, 1)
    assert row["due_five_years"] == 10000


def test_portfolio_answers_both_questions_and_links_numbers_to_source_pages(client):
    html = client.get("/").text
    assert "Made-Up Test Community" in html
    assert "Who is underfunded" in html and "What comes due in the next five years" in html
    assert '/source/pinnacle-ute-creek.pdf#page=4' in html      # reserve balance
    assert '/source/pinnacle-ute-creek.pdf#page=20' in html     # what comes due in 2022
    assert '<div class="kpi-value">1 of 1</div><div class="kpi-sub">below 70% funded' in html
    assert '<span class="tag fair">Fair</span>' in html         # 50,000 of 85,000 is 59% funded


@pytest.mark.parametrize("amount, heat", [
    (0, 0), (None, 0), (9_999, 1), (10_000, 2), (249_999, 3), (250_000, 4), (1_000_000, 5),
])
def test_five_year_grid_shades(amount, heat):
    assert app.main.heat_of(amount) == heat


@pytest.mark.parametrize("path, text", [
    ("/components", "Roof - Replace"),
    ("/components?q=fence", "1 component</b>"),
    ("/components?part=Roofs", "Roof - Replace"),
    ("/studies", "In the portfolio"),
    ("/how", "What I said I would send"),
])
def test_every_page_opens(client, path, text):
    response = client.get(path)
    assert response.status_code == 200 and text in response.text


def test_source_pdf_is_served(client):
    response = client.get("/source/pinnacle-ute-creek.pdf")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"


def test_number_is_located_on_its_page(client):
    # $232,400 is printed in the executive summary table, the 5th page of this PDF.
    boxes = client.get("/proof/pinnacle-ute-creek/5.json", params={"amount": 232400}).json()["boxes"]
    assert len(boxes) >= 1
    left, top, width, height = boxes[0]
    assert 0 < left < 1 and 0 < top < 1 and 0 < width < 0.2 and 0 < height < 0.05
    assert client.get("/proof/pinnacle-ute-creek/5.json", params={"amount": 987654}).json()["boxes"] == []


def test_page_image_is_served(client):
    response = client.get("/proof/pinnacle-ute-creek/5.png")
    assert response.status_code == 200 and response.content[:4] == b"\x89PNG"


def test_upload_must_be_a_pdf(client, uploads_on):
    response = client.post("/try", files={"file": ("notes.txt", b"hello", "text/plain")}, follow_redirects=False)
    assert response.status_code == 303
    location = response.headers["location"]
    assert location == "/studies?error=not-pdf"
    assert "That file is not a PDF." in client.get(location).text


def test_components_are_grouped_into_building_parts(client, db):
    rows = dict(db.execute(select(component_summary.c.component, component_summary.c.building_part)).all())
    assert rows == {"Roof - Replace": "Roofs", "Fence - Paint": "Fences, gates and walls"}


@pytest.mark.parametrize("name, category, part", [
    ("Bay Club Shingle Roof - Replace", "Bay Club Exteriors", "Roofs"),
    ("Deck Rails - Replace", "Building Exteriors", "Balconies, decks and railings"),
    ("Structures and Deck, Total Replacement", "Pool Elements", "Pool"),
    ("Concrete Curbs and Gutters, Partial", "Property Site Elements", "Sidewalks and concrete"),
    ("Gutters & Downspouts- Replace", "Building Exteriors", "Drains and gutters"),
    ("West Garage Door Operator-Replace", "Systems & Equipment", "Building systems"),
    ("Facade Remediation Project (2020)", "Balconies/Concrete Rest.", "Facade, siding and paint"),
    ("Trash Chutes - Replace", "Capital Maintenance and Repair/Other", "Other"),
])
def test_building_part_rules(db, name, category, part):
    part_id = building_part_for(literal(category) + literal(" ") + literal(name))
    assert db.scalar(select(BuildingPart.name).where(BuildingPart.id == part_id)) == part


def test_component_search(client, db):
    found = app.main.search_components(db, "roof")
    assert found["count"] == 1
    assert found["rows"][0]["component"] == "Roof - Replace"
    assert found["rows"][0]["building_part"] == "Roofs"
    by_part = app.main.search_components(db, part="Fences, gates and walls")
    assert [row["component"] for row in by_part["rows"]] == ["Fence - Paint"]


@pytest.mark.parametrize("typed", ["%", "_", "Roof%Replace", "\\"])
def test_search_wildcards_are_matched_as_plain_text(client, db, typed):
    assert app.main.search_components(db, typed)["count"] == 0


@pytest.mark.parametrize("typed", ["it's", "'; drop table study; --", "%' or 1=1 --", '"'])
def test_what_a_visitor_types_is_never_run_as_sql(client, db, typed):
    response = client.get("/components", params={"q": typed, "part": typed})
    assert response.status_code == 200 and "No component matches that." in response.text
    assert db.scalar(select(func.count()).select_from(Study)) == 1


def test_study_page_lists_every_component(client):
    html = client.get("/study/pinnacle-ute-creek").text
    assert "2 components" in html and "Roof - Replace" in html and "Fence - Paint" in html
    assert "Next five years" in html and "Checked by code" in html


FIXTURES = Path(__file__).parent / "fixtures"
VERIFIED = Path(__file__).parent.parent / "data" / "verified"


def paying_text(current, recommended) -> str:
    """What the portfolio column and the Summary tab show for these two yearly numbers."""
    parts = app.main.templates.env.get_template("_parts.html").module
    return str(parts.paying(app.main.paying_percent(current, recommended)))


@pytest.mark.parametrize("slug, shown", [
    ("lafayette-village", "Yes, 100%"),
    ("waterway-pines", "No, 70%"),
    ("champlain-towers", "No, 51%"),
    ("siena-del-lago", "No, 48%"),
    ("south-bay", "No, 39%"),
    ("gateway-park", "No, 26%"),
    ("red-rock-valley", "No, 14%"),
    ("pinnacle-ute-creek", "No, 0%"),
])
def test_paying_what_the_study_recommends_for_the_eight_studies(slug, shown):
    study = json.loads((VERIFIED / f"{slug}.json").read_text(encoding="utf-8"))["study"]
    current, recommended = study["current_annual_contribution"], study["recommended_annual_contribution"]
    assert paying_text(Decimal(str(current)), Decimal(str(recommended))) == shown


@pytest.mark.parametrize("current, recommended, shown", [
    (99_500, 100_000, "Yes, 100%"),      # rounds up to 100
    (99_499, 100_000, "No, 99%"),
    (150_000, 100_000, "Yes, 150%"),
    (None, 100_000, "–"),
    (50_000, None, "–"),
    (50_000, 0, "–"),
])
def test_paying_what_the_study_recommends_edges(current, recommended, shown):
    assert paying_text(current, recommended) == shown


def test_portfolio_shows_whether_each_community_pays_what_its_study_recommends(client):
    html = client.get("/").text
    assert '<th class="r">Paying what the study recommends?</th>' in html
    cell = re.search(r'<td class="r">No, 60%(.*?)</td>', html, re.S).group(1)
    assert "pays " in cell and " a year</div>" in cell
    amounts = re.findall(r'href="/source/pinnacle-ute-creek\.pdf#page=4"[^>]*data-amount="([\d.]+)"', cell)
    assert [float(a) for a in amounts] == [12000, 20000]       # pays 12,000 of 20,000, each on its PDF page


def paid_in_card(html: str) -> str:
    return re.search(r'<div class="eyebrow">Paid in per year</div>(.*?)<div class="kpi">', html, re.S).group(1)


def test_summary_tab_shows_it_next_to_the_two_numbers_with_their_pdf_links(client):
    card = paid_in_card(client.get("/study/pinnacle-ute-creek").text)
    assert "Paying what the study recommends? <b>No, 60%</b>" in card
    links = re.findall(r'<a class="num" href="/source/pinnacle-ute-creek\.pdf#page=4"', card)
    assert len(links) == 2                                      # paid in, and recommended


def test_an_uploaded_study_shows_it_too(client, db):
    slug = "u-0000000000aa"
    record = json.loads((FIXTURES / "made-up.json").read_text(encoding="utf-8"))
    record["source"] = {"slug": slug, "name": "Uploaded Test Community", "file": f"{slug}.pdf", "url": ""}
    record["study"]["current_annual_contribution"] = 30000
    tryit.uploads_dir().mkdir(parents=True, exist_ok=True)
    (tryit.uploads_dir() / f"{slug}.json").write_text(json.dumps(record), encoding="utf-8")
    try:
        assert import_uploads(db) == 1
        card = paid_in_card(client.get(f"/study/{slug}").text)
        assert "Paying what the study recommends? <b>Yes, 150%</b>" in card
        assert len(re.findall(rf'<a class="num" href="/source/{slug}\.pdf#page=4"', card)) == 2
        assert "Uploaded Test Community" not in client.get("/").text    # uploads stay out of the portfolio
    finally:
        db.rollback()
        db.execute(delete(Study).where(Study.uploaded))
        db.commit()
        (tryit.uploads_dir() / f"{slug}.json").unlink(missing_ok=True)
