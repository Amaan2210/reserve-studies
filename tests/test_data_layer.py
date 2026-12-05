"""The data layer: migrations, a loader that is safe to rerun, and upload jobs kept in the database.

Needs PostgreSQL running (docker compose up -d db). Skipped otherwise.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import delete, func, inspect, select

import app.tryit as tryit
from app.db import engine
from app.load import RAW, UPLOADS, import_uploads, load_checked
from app.models import BuildingPart, PartRule, Study, UploadJob

FIXTURES = Path(__file__).parent / "fixtures"
MADE_UP = json.loads((FIXTURES / "made-up.json").read_text(encoding="utf-8"))


def upload_record(slug: str) -> dict:
    record = json.loads(json.dumps(MADE_UP))
    record["source"] = {"slug": slug, "name": "Uploaded Test Community", "file": f"{slug}.pdf", "url": ""}
    return record


@pytest.fixture
def clean(db):
    """Remove uploads and jobs a test added, so other tests see only the made-up study."""
    yield
    db.rollback()
    db.execute(delete(Study).where(Study.uploaded))
    db.execute(delete(UploadJob))
    db.commit()
    for path in UPLOADS.glob("*"):
        path.unlink()


def test_migrations_build_tables_views_and_rules(database):
    inspector = inspect(engine())
    assert {"study", "component", "scheduled_expense", "annual_total", "building_part", "part_rule",
            "upload_job", "alembic_version"} <= set(inspector.get_table_names())
    assert {"study_summary", "component_summary"} <= set(inspector.get_view_names())
    checks = {c["name"] for c in inspector.get_check_constraints("study")}
    assert "ck_study_property_type" in checks and "ck_study_starting_reserve_balance_check" in checks


def test_building_parts_and_rules_come_with_the_migration(db):
    assert db.scalar(select(func.count()).select_from(BuildingPart)) == 15
    assert db.scalar(select(func.count()).select_from(PartRule)) == 15


def test_loading_again_changes_nothing(client, db):
    before = db.execute(select(Study.id, Study.slug)).all()
    assert load_checked(db) == {"added": 0, "replaced": 0, "unchanged": 1, "removed": 0}
    assert db.execute(select(Study.id, Study.slug)).all() == before


def test_a_changed_file_replaces_its_study(client, db, tmp_path):
    folder = tmp_path / "verified"
    folder.mkdir()
    record = json.loads(json.dumps(MADE_UP))
    record["study"]["city"] = "Somewhere Else"
    (folder / "pinnacle-ute-creek.json").write_text(json.dumps(record), encoding="utf-8")
    try:
        assert load_checked(db, folder)["replaced"] == 1
        assert db.scalar(select(Study.city).where(Study.slug == "pinnacle-ute-creek")) == "Somewhere Else"
    finally:
        load_checked(db)
    assert db.scalar(select(Study.city).where(Study.slug == "pinnacle-ute-creek")) == "Nowhere"


def test_loading_never_touches_uploaded_studies(client, db, clean, tmp_path):
    UPLOADS.mkdir(parents=True, exist_ok=True)
    (UPLOADS / "u-0123456789ab.json").write_text(json.dumps(upload_record("u-0123456789ab")), encoding="utf-8")
    assert import_uploads(db) == 1
    upload_id = db.scalar(select(Study.id).where(Study.slug == "u-0123456789ab"))

    empty = tmp_path / "none"
    empty.mkdir()
    load_checked(db, empty)            # every checked study is gone from the folder...
    load_checked(db)                   # ...and back again
    assert db.scalar(select(Study.id).where(Study.slug == "u-0123456789ab")) == upload_id


def test_old_upload_files_are_imported_once(client, db, clean):
    UPLOADS.mkdir(parents=True, exist_ok=True)
    (UPLOADS / "u-aaaaaaaaaaaa.json").write_text(json.dumps(upload_record("u-aaaaaaaaaaaa")), encoding="utf-8")
    assert import_uploads(db) == 1
    assert import_uploads(db) == 0
    study = db.scalar(select(Study).where(Study.slug == "u-aaaaaaaaaaaa"))
    assert study.uploaded and study.display_name == "Uploaded Test Community"
    # A study from before jobs were kept has no job; its progress link still leads to it.
    response = client.get("/try/u-aaaaaaaaaaaa", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/study/u-aaaaaaaaaaaa"


def test_an_upload_is_read_checked_and_loaded_as_a_job(client, db, clean, monkeypatch):
    """The whole upload path, with a stand-in for the AI call."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")

    def read_pdf(client, pdf_bytes, task, on_progress):
        on_progress(1)
        on_progress(2)
        return {"model": "stand-in", "extracted_at": "2026-12-05T00:00:00+00:00",
                "study": json.loads(json.dumps(MADE_UP["study"]))}

    monkeypatch.setattr(tryit, "read_pdf", read_pdf)
    started = []

    class HeldThread:
        """Holds the background work so the test can check the waiting state, then run it."""

        def __init__(self, target, args, daemon):
            self.run = lambda: target(*args)

        def start(self):
            started.append(self)

    monkeypatch.setattr(tryit.threading, "Thread", HeldThread)

    response = client.post("/try", files={"file": ("mine.pdf", (RAW / "pinnacle-ute-creek.pdf").read_bytes(),
                                                   "application/pdf")}, follow_redirects=False)
    job_id = response.headers["location"].rsplit("/", 1)[1]
    assert client.get(f"/try/{job_id}/status").json()["step"] == "waiting"
    started[0].run()                   # the background work, here, to the end

    job = client.get(f"/try/{job_id}/status").json()
    assert job["step"] == "done" and job["components"] == 2 and job["error"] is None
    assert set(job) >= {"step", "components", "numbers", "error", "seconds"}
    assert sum(job["numbers"].values()) > 0
    study = db.scalar(select(Study).where(Study.slug == job_id))
    assert study.uploaded and (UPLOADS / f"{job_id}.json").exists()
    assert client.get(f"/study/{job_id}").status_code == 200


def test_a_job_left_half_way_is_failed_on_start(client, db, clean):
    db.add(UploadJob(id="u-halfway00000", filename="a.pdf", pages=3, step="reading", components=4,
                     started_at=datetime.now(UTC)))
    db.add(UploadJob(id="u-finished0000", filename="b.pdf", pages=3, step="done", components=4,
                     started_at=datetime.now(UTC), finished_at=datetime.now(UTC)))
    db.commit()
    assert tryit.fail_unfinished() == 1
    db.expire_all()
    assert db.get(UploadJob, "u-halfway00000").step == "failed"
    assert "restarted" in db.get(UploadJob, "u-halfway00000").error
    assert db.get(UploadJob, "u-finished0000").step == "done"


def test_jobs_are_counted_from_the_database(client, db, clean):
    assert tryit.uploads_today() == 0
    db.add(UploadJob(id="u-countme00000", filename="a.pdf", pages=3, step="failed", components=0,
                     started_at=datetime.now(UTC)))
    db.commit()
    assert tryit.uploads_today() == 1



def test_models_match_the_migrations(database):
    from alembic import command
    from alembic.config import Config

    command.check(Config(str(Path(__file__).parent.parent / "alembic.ini")))   # raises if they differ
