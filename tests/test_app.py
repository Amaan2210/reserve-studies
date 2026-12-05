"""Loads a made-up study into the test database and renders the pages.

Needs PostgreSQL running (docker compose up -d db). Skipped otherwise.
"""

import pytest
from sqlalchemy import func, literal, select

import app.main
from app.load import building_part_for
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


@pytest.mark.parametrize("amount, heat", [(0, 0), (None, 0), (9_999, 1), (10_000, 2), (249_999, 3), (250_000, 4), (1_000_000, 5)])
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


def test_upload_must_be_a_pdf(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    response = client.post("/try", files={"file": ("notes.txt", b"hello", "text/plain")}, follow_redirects=False)
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("/studies?error=") and "not a PDF" in location.replace("%20", " ")
    assert "not a PDF" in client.get(location).text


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
