"""The website. Everything shown is read from PostgreSQL at request time."""

from __future__ import annotations

import json
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import psycopg
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app import proof, tryit
from app.load import RAW, ROOT, UPLOADS, VERIFIED, database_url, load

HERE = Path(__file__).resolve().parent

UNDERFUNDED_BELOW = 70  # percent funded; the reserve study industry's line for "strong"
WEAK_BELOW = 30
SLUG = re.compile(r"^[a-z0-9-]{1,60}$")

SAMPLE_PDF = ROOT / "data" / "samples" / "sample-reserve-study.pdf"
REPO_URL = os.environ.get("REPO_URL", "")
HOSTED_ON = os.environ.get("HOSTED_ON", "").lower()   # set in the server's .env
SEARCH_LIMIT = 60
YEAR_ITEMS_SHOWN = 3              # per year on a community page; the rest are on its Components tab

pool: ConnectionPool | None = None


def wait_for_database(url: str, attempts: int = 30) -> None:
    for attempt in range(attempts):
        try:
            with psycopg.connect(url, connect_timeout=3):
                return
        except psycopg.OperationalError:
            if attempt == attempts - 1:
                raise
            time.sleep(1)


@asynccontextmanager
async def lifespan(_: FastAPI):
    global pool
    url = database_url()
    wait_for_database(url)
    with psycopg.connect(url) as conn:
        load(conn)
    pool = ConnectionPool(url, min_size=1, max_size=4, open=True, kwargs={"row_factory": dict_row})
    yield
    pool.close()


app = FastAPI(title="Reserve studies", lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["money"] = lambda value: "–" if value is None else f"${value:,.0f}"
templates.env.filters["short_money"] = lambda value: (
    "–" if value is None
    else f"${value / 1_000_000:.1f}M" if abs(value) >= 1_000_000
    else f"${value / 1_000:.0f}K" if abs(value) >= 1_000
    else f"${value:,.0f}"
)


# ---------------------------------------------------------------- reading the database

def status_of(percent: float | None) -> str:
    if percent is None:
        return "unknown"
    if percent < WEAK_BELOW:
        return "weak"
    if percent < UNDERFUNDED_BELOW:
        return "fair"
    return "strong"


def heat_of(amount) -> int:
    """How dark a cell in the five-year grid is: 0 for nothing, 5 for over $1M."""
    if not amount:
        return 0
    return 1 + sum(amount >= step for step in (10_000, 50_000, 250_000, 1_000_000))


def fetch_studies(where: str, params: tuple = ()) -> list[dict]:
    """Studies matching the filter, each with its five-year schedule attached."""
    with pool.connection() as conn:
        studies = conn.execute(
            f"select * from study_summary where {where} order by percent_funded_shown asc nulls last", params
        ).fetchall()
        ids = [s["id"] for s in studies]
        expenses = conn.execute(
            """
            select e.study_id, e.year, e.amount, e.source_page, e.page_check, c.name
            from scheduled_expense e
            join component c on c.id = e.component_id
            where e.study_id = any(%s)
            order by e.study_id, e.year, e.amount desc
            """,
            (ids,),
        ).fetchall()
        totals = conn.execute(
            "select * from annual_total where study_id = any(%s) order by study_id, year", (ids,)
        ).fetchall()

    for study in studies:
        study["status"] = status_of(study["percent_funded_shown"])
        study["years"] = [
            {"year": study["start_year"] + offset, "items": [], "total": 0, "study_total": None, "matches": None}
            for offset in range(5)
        ]
    by_id = {study["id"]: study for study in studies}
    for expense in expenses:
        study = by_id[expense["study_id"]]
        offset = expense["year"] - study["start_year"]
        if 0 <= offset < 5:
            study["years"][offset]["items"].append(expense)
            study["years"][offset]["total"] += expense["amount"]
    for total in totals:
        study = by_id[total["study_id"]]
        offset = total["year"] - study["start_year"]
        if 0 <= offset < 5:
            year = study["years"][offset]
            year["study_total"], year["study_total_page"], year["matches"] = (
                total["amount"], total["source_page"], total["matches"],
            )
    for study in studies:
        for year in study["years"]:
            year["shown"] = year["total"] if year["study_total"] is None else year["study_total"]
            year["heat"] = heat_of(year["shown"])
    return studies


def fetch_checks(where: str, params: tuple = ()) -> dict:
    with pool.connection() as conn:
        return conn.execute(
            f"""
            with chosen as (select * from study_summary where {where})
            select
                (select coalesce(sum(numbers_checked), 0) from chosen) as numbers,
                (select coalesce(sum(numbers_confirmed), 0) from chosen) as confirmed,
                (select count(*) from annual_total where study_id in (select id from chosen)) as years,
                (select count(*) from annual_total where matches and study_id in (select id from chosen)) as years_matching,
                (select coalesce(sum(component_count), 0) from chosen) as components,
                (select count(*) from chosen where fully_funded_balance is not null) as reported,
                (select count(*) from chosen where fully_funded_balance is not null
                    and abs(fully_funded_balance - fully_funded_calc) <= 1) as formula_matches
            """,
            params,
        ).fetchone()


def fetch_parts() -> list[dict]:
    """Every building part across the portfolio: what it would cost to replace, and what is due."""
    with pool.connection() as conn:
        return conn.execute(
            """
            select building_part as name,
                   count(*) as components,
                   count(distinct slug) as communities,
                   sum(cost) as cost,
                   sum(due_five_years) as due
            from component_summary
            where not uploaded
            group by building_part
            order by sum(cost) desc
            """
        ).fetchall()


def search_components(q: str = "", part: str = "", slug: str = "", limit: int = SEARCH_LIMIT) -> dict:
    """Components matching a word and/or a building part. What the visitor typed is only ever a parameter."""
    q, part = q.strip()[:60], part.strip()[:60]
    where, params = [], []
    if slug:
        where.append("slug = %s"); params.append(slug)
    else:
        where.append("not uploaded")
    if part:
        where.append("building_part = %s"); params.append(part)
    if q:
        where.append("component ilike %s"); params.append(f"%{q}%")
    columns = ("community, component, building_part, cost, source_page, "
               "useful_life_years, remaining_life_years, next_due_year, due_five_years")
    order = "order by due_five_years desc, cost desc"
    with pool.connection() as conn:
        rows = conn.execute(
            f"select slug, cost_check, {columns} from component_summary where {' and '.join(where)} {order} limit %s",
            (*params, limit),
        ).fetchall()
        total = conn.execute(
            f"select count(*) as n, coalesce(sum(cost), 0) as cost from component_summary where {' and '.join(where)}",
            params,
        ).fetchone()
    return {"rows": rows, "count": total["n"], "cost": total["cost"], "q": q, "part": part}


def pdf_path(slug: str) -> Path:
    if not SLUG.match(slug):
        raise HTTPException(404)
    for folder in (RAW, UPLOADS):
        path = folder / f"{slug}.pdf"
        if path.exists():
            return path
    raise HTTPException(404)


def common() -> dict:
    return {
        "underfunded_below": UNDERFUNDED_BELOW, "weak_below": WEAK_BELOW,
        "uploads_on": tryit.enabled(), "repo_url": REPO_URL, "hosted_on": HOSTED_ON,
    }


# ---------------------------------------------------------------- pages

@app.get("/", response_class=HTMLResponse)
def portfolio(request: Request):
    """The one page across all communities: who is underfunded, and what comes due."""
    studies = fetch_studies("not uploaded")
    rated = [s for s in studies if s["percent_funded_shown"] is not None]
    held = sum(s["starting_reserve_balance"] for s in studies)
    full = sum(s["fully_funded_shown"] or 0 for s in studies)
    return templates.TemplateResponse(request, "portfolio.html", {
        **common(),
        "studies": studies,
        "homes": sum(s["units"] or 0 for s in studies),
        "states": len({s["state"] for s in studies}),
        "underfunded": sum(1 for s in rated if s["percent_funded_shown"] < UNDERFUNDED_BELOW),
        "held": held,
        "full": full,
        "held_pct": round(100 * held / full) if full else None,
        "total_due": sum(s["due_five_years"] for s in studies),
        "most_due": max(studies, key=lambda s: s["due_five_years"], default=None),
    })


@app.get("/components", response_class=HTMLResponse)
def components_page(request: Request, q: str = "", part: str = ""):
    """Every component in the portfolio, under one catalog of building parts."""
    return templates.TemplateResponse(request, "components.html", {
        **common(), "parts": fetch_parts(), "found": search_components(q, part),
        "all": fetch_checks("not uploaded")["components"],
    })


@app.get("/studies", response_class=HTMLResponse)
def studies_page(request: Request, error: str | None = None):
    """The reserve studies behind the portfolio, and the box to add one."""
    studies = sorted(fetch_studies("not uploaded"), key=lambda s: s["display_name"])
    return templates.TemplateResponse(request, "studies.html", {
        **common(), "studies": studies,
        "checks": fetch_checks("not uploaded"),
        "pdf_pages": sum(s["pdf_pages"] or 0 for s in studies),
        "sample_on": SAMPLE_PDF.exists(), "error": error,
    })


@app.get("/how", response_class=HTMLResponse)
def how_page(request: Request):
    studies = fetch_studies("not uploaded")
    with pool.connection() as conn:
        rules = conn.execute("select count(*) as n from part_rule").fetchone()["n"]
    return templates.TemplateResponse(request, "how.html", {
        **common(), "checks": fetch_checks("not uploaded"), "studies": studies,
        "pdf_pages": sum(s["pdf_pages"] or 0 for s in studies),
        "parts": len(fetch_parts()), "rules": rules,
    })


@app.get("/study/{slug}.json")
def study_json(slug: str):
    """Exactly what the model returned for one study, plus the code's check marks."""
    if not SLUG.match(slug):
        raise HTTPException(404)
    for folder in (VERIFIED, UPLOADS):
        path = folder / f"{slug}.json"
        if path.exists():
            return JSONResponse(json.loads(path.read_text(encoding="utf-8")))
    raise HTTPException(404)


@app.get("/study/{slug}", response_class=HTMLResponse)
def study_page(request: Request, slug: str):
    studies = fetch_studies("slug = %s", (slug,))
    if not studies:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "study.html", {
        **common(), "s": studies[0], "checks": fetch_checks("slug = %s", (slug,)),
        "found": search_components(slug=slug, limit=500), "items_shown": YEAR_ITEMS_SHOWN,
    })


# ---------------------------------------------------------------- proof: the number on its page

@app.get("/source/{slug}.pdf")
def source_pdf(slug: str):
    return FileResponse(pdf_path(slug), media_type="application/pdf")


@app.get("/proof/{slug}/{page}.png")
def proof_image(slug: str, page: int):
    path = pdf_path(slug)
    try:
        image = proof.page_image(str(path), page)
    except Exception:
        raise HTTPException(404)
    return Response(image, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/proof/{slug}/{page}.json")
def proof_location(slug: str, page: int, amount: float, monthly: bool = False):
    path = pdf_path(slug)
    try:
        boxes = proof.locate(path, page, amount, monthly)
    except Exception:
        boxes = []
    return {"boxes": boxes}


# ---------------------------------------------------------------- try it: upload your own study

@app.post("/try")
async def try_upload(file: UploadFile = File(...)):
    data = await file.read(tryit.MAX_BYTES + 1)
    try:
        job_id = tryit.start(data, file.filename or "upload.pdf")
    except tryit.UploadRejected as error:
        return RedirectResponse(f"/studies?error={quote(str(error))}", status_code=303)
    return RedirectResponse(f"/try/{job_id}", status_code=303)


@app.post("/try/sample")
def try_sample():
    """Run the pipeline, live, on a sample study that is not one of the eight."""
    if not SAMPLE_PDF.exists():
        raise HTTPException(404)
    try:
        job_id = tryit.start(SAMPLE_PDF.read_bytes(), SAMPLE_PDF.name)
    except tryit.UploadRejected as error:
        return RedirectResponse(f"/studies?error={quote(str(error))}", status_code=303)
    return RedirectResponse(f"/try/{job_id}", status_code=303)


@app.get("/try/{job_id}/status")
def try_status(job_id: str):
    job = tryit.status(job_id)
    if job is None:
        raise HTTPException(404)
    return job


@app.get("/try/{job_id}", response_class=HTMLResponse)
def try_page(request: Request, job_id: str):
    job = tryit.status(job_id)
    if job is None:
        if SLUG.match(job_id) and (UPLOADS / f"{job_id}.json").exists():
            return RedirectResponse(f"/study/{job_id}", status_code=303)
        raise HTTPException(404)
    return templates.TemplateResponse(request, "try.html", {**common(), "job": job})


@app.get("/healthz")
def healthz():
    with pool.connection() as conn:
        count = conn.execute("select count(*) as n from study where not uploaded").fetchone()["n"]
    return {"ok": True, "studies": count}
