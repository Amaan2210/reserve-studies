"""The website. Everything shown is read from PostgreSQL at request time."""

from __future__ import annotations

import json
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from app import proof, tryit
from app.db import engine, get_session
from app.load import RAW, ROOT, UPLOADS, VERIFIED
from app.models import AnnualTotal, Component, PartRule, ScheduledExpense, Study, component_summary, study_summary

HERE = Path(__file__).resolve().parent

UNDERFUNDED_BELOW = 70  # percent funded; the reserve study industry's line for "strong"
WEAK_BELOW = 30
SLUG = re.compile(r"^[a-z0-9-]{1,60}$")

SAMPLE_PDF = ROOT / "data" / "samples" / "sample-reserve-study.pdf"
REPO_URL = os.environ.get("REPO_URL", "")
HOSTED_ON = os.environ.get("HOSTED_ON", "").lower()   # set in the server's .env
SEARCH_LIMIT = 60
YEAR_ITEMS_SHOWN = 3              # per year on a community page; the rest are on its Components tab

DB = Annotated[Session, Depends(get_session)]


@asynccontextmanager
async def lifespan(_: FastAPI):
    # The tables are made by the migrations and filled by app.load before the server starts.
    tryit.fail_unfinished()
    yield
    engine().dispose()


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

S, C = study_summary.c, component_summary.c
IN_PORTFOLIO = S.uploaded.is_(False)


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


def fetch_studies(db: Session, where: ColumnElement[bool]) -> list[dict]:
    """Studies matching the filter, each with its five-year schedule attached."""
    studies = [
        dict(row) for row in db.execute(
            select(study_summary).where(where).order_by(S.percent_funded_shown.asc().nulls_last())
        ).mappings()
    ]
    ids = [s["id"] for s in studies]
    expenses = db.execute(
        select(ScheduledExpense.study_id, ScheduledExpense.year, ScheduledExpense.amount,
               ScheduledExpense.source_page, ScheduledExpense.page_check, Component.name)
        .join(Component, Component.id == ScheduledExpense.component_id)
        .where(ScheduledExpense.study_id.in_(ids))
        .order_by(ScheduledExpense.study_id, ScheduledExpense.year, ScheduledExpense.amount.desc())
    ).mappings().all()
    totals = db.execute(
        select(AnnualTotal.study_id, AnnualTotal.year, AnnualTotal.amount, AnnualTotal.source_page,
               AnnualTotal.matches)
        .where(AnnualTotal.study_id.in_(ids))
        .order_by(AnnualTotal.study_id, AnnualTotal.year)
    ).mappings().all()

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


def fetch_checks(db: Session, where: ColumnElement[bool]) -> dict:
    """The checks done by code, added up over the chosen studies."""
    chosen = select(study_summary).where(where).subquery()
    chosen_ids = select(chosen.c.id)
    years = select(func.count()).select_from(AnnualTotal).where(AnnualTotal.study_id.in_(chosen_ids))
    return dict(db.execute(select(
        select(func.coalesce(func.sum(chosen.c.numbers_checked), 0)).scalar_subquery().label("numbers"),
        select(func.coalesce(func.sum(chosen.c.numbers_confirmed), 0)).scalar_subquery().label("confirmed"),
        years.scalar_subquery().label("years"),
        years.where(AnnualTotal.matches).scalar_subquery().label("years_matching"),
        select(func.coalesce(func.sum(chosen.c.component_count), 0)).scalar_subquery().label("components"),
        select(func.count()).where(chosen.c.fully_funded_balance.is_not(None))
        .scalar_subquery().label("reported"),
        select(func.count()).where(
            chosen.c.fully_funded_balance.is_not(None),
            func.abs(chosen.c.fully_funded_balance - chosen.c.fully_funded_calc) <= 1,
        ).scalar_subquery().label("formula_matches"),
    )).mappings().one())


def fetch_parts(db: Session) -> list[dict]:
    """Every building part across the portfolio: what it would cost to replace, and what is due."""
    return [dict(row) for row in db.execute(
        select(
            C.building_part.label("name"),
            func.count().label("components"),
            func.count(C.slug.distinct()).label("communities"),
            func.sum(C.cost).label("cost"),
            func.sum(C.due_five_years).label("due"),
        )
        .where(C.uploaded.is_(False))
        .group_by(C.building_part)
        .order_by(func.sum(C.cost).desc())
    ).mappings()]


def like_pattern(text: str) -> str:
    """What a visitor typed, matched as plain text anywhere in a name."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search_components(db: Session, q: str = "", part: str = "", slug: str = "", limit: int = SEARCH_LIMIT) -> dict:
    """Components matching a word and/or a building part. What the visitor typed is only ever a parameter."""
    q, part = q.strip()[:60], part.strip()[:60]
    where = [C.slug == slug] if slug else [C.uploaded.is_(False)]
    if part:
        where.append(C.building_part == part)
    if q:
        where.append(C.component.ilike(like_pattern(q), escape="\\"))
    rows = db.execute(
        select(C.slug, C.cost_check, C.community, C.component, C.building_part, C.cost, C.source_page,
               C.useful_life_years, C.remaining_life_years, C.next_due_year, C.due_five_years)
        .where(*where)
        .order_by(C.due_five_years.desc(), C.cost.desc())
        .limit(limit)
    ).mappings().all()
    total = db.execute(
        select(func.count().label("n"), func.coalesce(func.sum(C.cost), 0).label("cost")).where(*where)
    ).mappings().one()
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
def portfolio(request: Request, db: DB):
    """The one page across all communities: who is underfunded, and what comes due."""
    studies = fetch_studies(db, IN_PORTFOLIO)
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
def components_page(request: Request, db: DB, q: str = "", part: str = ""):
    """Every component in the portfolio, under one catalog of building parts."""
    return templates.TemplateResponse(request, "components.html", {
        **common(), "parts": fetch_parts(db), "found": search_components(db, q, part),
        "all": fetch_checks(db, IN_PORTFOLIO)["components"],
    })


@app.get("/studies", response_class=HTMLResponse)
def studies_page(request: Request, db: DB, error: str | None = None):
    """The reserve studies behind the portfolio, and the box to add one."""
    studies = sorted(fetch_studies(db, IN_PORTFOLIO), key=lambda s: s["display_name"])
    return templates.TemplateResponse(request, "studies.html", {
        **common(), "studies": studies,
        "checks": fetch_checks(db, IN_PORTFOLIO),
        "pdf_pages": sum(s["pdf_pages"] or 0 for s in studies),
        "sample_on": SAMPLE_PDF.exists(), "error": error,
    })


@app.get("/how", response_class=HTMLResponse)
def how_page(request: Request, db: DB):
    studies = fetch_studies(db, IN_PORTFOLIO)
    rules = db.scalar(select(func.count()).select_from(PartRule))
    return templates.TemplateResponse(request, "how.html", {
        **common(), "checks": fetch_checks(db, IN_PORTFOLIO), "studies": studies,
        "pdf_pages": sum(s["pdf_pages"] or 0 for s in studies),
        "parts": len(fetch_parts(db)), "rules": rules,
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
def study_page(request: Request, slug: str, db: DB):
    studies = fetch_studies(db, S.slug == slug)
    if not studies:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "study.html", {
        **common(), "s": studies[0], "checks": fetch_checks(db, S.slug == slug),
        "found": search_components(db, slug=slug, limit=500), "items_shown": YEAR_ITEMS_SHOWN,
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
def try_page(request: Request, job_id: str, db: DB):
    job = tryit.status(job_id)
    if job is None or job["step"] == "done":
        # Uploads from before jobs were kept in the database have a study but no job.
        if SLUG.match(job_id) and db.scalar(select(Study.id).where(Study.slug == job_id, Study.uploaded)):
            return RedirectResponse(f"/study/{job_id}", status_code=303)
        raise HTTPException(404)
    return templates.TemplateResponse(request, "try.html", {**common(), "job": job})


@app.get("/healthz")
def healthz(db: DB):
    count = db.scalar(select(func.count()).select_from(Study).where(Study.uploaded.is_(False)))
    return {"ok": True, "studies": count}
