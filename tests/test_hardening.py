"""The upload holes, the database role, security headers and error pages.

Needs PostgreSQL running (docker compose up -d db). Skipped otherwise.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import threading
from pathlib import Path

import psycopg
import pypdfium2 as pdfium
import pytest
from PIL import Image
from sqlalchemy import delete

import app.main
import app.tryit as tryit
from app import proof
from app.guards import UploadSizeLimit
from app.load import RAW, import_uploads
from app.models import Study, UploadJob
from app.settings import get_settings

FIXTURES = Path(__file__).parent / "fixtures"
TEMPLATES = Path(app.main.__file__).parent / "templates"
SAMPLE = (RAW / "pinnacle-ute-creek.pdf").read_bytes()


@pytest.fixture
def clean(db):
    yield
    db.rollback()
    db.execute(delete(Study).where(Study.uploaded))
    db.execute(delete(UploadJob))
    db.commit()
    for path in tryit.uploads_dir().glob("*"):
        path.unlink()


@pytest.fixture
def held_threads(monkeypatch):
    """Background work is kept here, to be run by the test, instead of starting a thread."""
    held = []
    monkeypatch.setattr(tryit, "in_background", lambda work, *args: held.append(lambda: work(*args)))
    return held


def stand_in_ai(monkeypatch, notes="", error: Exception | None = None):
    """Replace the AI call; it costs money and is not what these tests are about."""
    def read_pdf(client, pdf_bytes, task, on_progress):
        if error:
            raise error
        study = json.loads((FIXTURES / "made-up.json").read_text(encoding="utf-8"))["study"]
        if notes:
            study["notes"], study["components"] = notes, []
        return {"model": "stand-in", "extracted_at": "2026-12-05T00:00:00+00:00", "study": study}

    monkeypatch.setattr(tryit, "read_pdf", read_pdf)


def upload(client) -> str:
    response = client.post("/try", files={"file": ("mine.pdf", SAMPLE, "application/pdf")}, follow_redirects=False)
    assert response.status_code == 303, response.headers.get("location")
    return response.headers["location"].rsplit("/", 1)[1]


# ---------------------------------------------------------------- A1: a refused upload leaves nothing behind

def test_a_refused_upload_is_deleted_and_its_links_stop_working(client, clean, uploads_on, held_threads,
                                                                  monkeypatch):
    stand_in_ai(monkeypatch, notes="NOT_A_RESERVE_STUDY: a menu")
    job_id = upload(client)
    assert client.get(f"/source/{job_id}.pdf").status_code == 404    # not served while it is being read
    held_threads[0]()

    assert client.get(f"/try/{job_id}/status").json()["step"] == "failed"
    assert not (tryit.uploads_dir() / f"{job_id}.pdf").exists()
    for link in (f"/source/{job_id}.pdf", f"/proof/{job_id}/1.png", f"/proof/{job_id}/1.json?amount=1",
                 f"/study/{job_id}.json"):
        assert client.get(link).status_code == 404, link


def test_upload_files_are_served_only_once_their_study_is_loaded(client, db, clean):
    folder = tryit.uploads_dir()
    record = json.loads((FIXTURES / "made-up.json").read_text(encoding="utf-8"))
    (folder / "u-0123456789ab.pdf").write_bytes(SAMPLE)
    (folder / "u-0123456789ab.json").write_text(json.dumps(record), encoding="utf-8")
    assert client.get("/source/u-0123456789ab.pdf").status_code == 404
    assert client.get("/study/u-0123456789ab.json").status_code == 404

    import_uploads(db)
    assert client.get("/source/u-0123456789ab.pdf").status_code == 200
    assert client.get("/study/u-0123456789ab.json").status_code == 200
    assert client.get("/proof/u-0123456789ab/5.png").status_code == 200


def test_on_start_pdfs_of_no_loaded_study_are_removed(client, clean):
    folder = tryit.uploads_dir()
    (folder / "u-orphan000000.pdf").write_bytes(SAMPLE)                 # a failed upload from before
    (folder / "u-notimported0.pdf").write_bytes(SAMPLE)                 # an upload waiting to be imported
    (folder / "u-notimported0.json").write_text("{}", encoding="utf-8")
    assert tryit.remove_unloaded_pdfs() == 1
    assert not (folder / "u-orphan000000.pdf").exists()
    assert (folder / "u-notimported0.pdf").exists()


# ---------------------------------------------------------------- A2: the size limit holds before the file is saved

def run_asgi(app_, scope, chunks):
    """Send a request body in chunks; return the response status, headers and how many chunks were read."""
    pulled, sent = [0], []

    async def receive():
        if pulled[0] < len(chunks):
            pulled[0] += 1
            return {"type": "http.request", "body": chunks[pulled[0] - 1], "more_body": pulled[0] < len(chunks)}
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(app_(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    return start["status"], dict(start["headers"]), pulled[0]


def upload_scope(headers):
    return {"type": "http", "method": "POST", "path": "/try", "headers": headers, "query_string": b"",
            "http_version": "1.1", "scheme": "http", "server": ("test", 80), "client": ("test", 1),
            "root_path": ""}


MEGABYTE = b"x" * (1024 * 1024)


def test_an_oversized_upload_is_refused_from_its_length_before_any_of_it_is_read(client):
    limit = UploadSizeLimit(app.main.app, "/try", app.main.UPLOAD_BODY_LIMIT, "/studies?error=too-big")
    headers = [(b"content-type", b"multipart/form-data; boundary=b"), (b"content-length", b"125829120")]
    status, response_headers, read = run_asgi(limit, upload_scope(headers), [MEGABYTE] * 120)
    assert status == 303 and response_headers[b"location"] == b"/studies?error=too-big"
    assert read == 0


def test_an_oversized_upload_without_a_length_stops_being_read_at_the_limit(client):
    limit = UploadSizeLimit(app.main.app, "/try", app.main.UPLOAD_BODY_LIMIT, "/studies?error=too-big")
    head = b'--b\r\nContent-Disposition: form-data; name="file"; filename="big.pdf"\r\n' \
           b"Content-Type: application/pdf\r\n\r\n%PDF"
    chunks = [head] + [MEGABYTE] * 120
    scope = upload_scope([(b"content-type", b"multipart/form-data; boundary=b")])
    status, response_headers, read = run_asgi(limit, scope, chunks)
    assert status == 303 and response_headers[b"location"] == b"/studies?error=too-big"
    assert read <= 28            # about 26 MB read of 120 MB, then it stops


def test_the_upload_box_says_the_file_is_too_big(client, uploads_on):
    assert "That file is over 25 MB." in client.get("/studies?error=too-big").text


def test_the_caddyfile_also_caps_the_request_body():
    caddyfile = (Path(app.main.__file__).parent.parent / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    # 27 MiB: above the app's own limit, so a file the app accepts is never cut off by Caddy first.
    match = re.search(r"request_body\s*\{\s*max_size\s+(\d+)MiB\s*\}", caddyfile)
    assert match and int(match.group(1)) * 1024 * 1024 > app.main.UPLOAD_BODY_LIMIT


# ---------------------------------------------------------------- A3: a page picture has a size limit

def test_a_very_tall_page_is_drawn_under_the_pixel_limit(tmp_path):
    pdf = pdfium.PdfDocument.new()
    pdf.new_page(72, 1440)
    path = tmp_path / "tall.pdf"
    pdf.save(path)
    pdf.close()
    width, height = Image.open(io.BytesIO(proof.page_image(str(path), 1))).size
    assert width * height <= proof.MAX_PIXELS


@pytest.mark.parametrize("pdf, page, size", [
    ("pinnacle-ute-creek", 5, (1700, 2200)),        # letter, upright
    ("lafayette-village", 13, (1700, 1100)),        # a landscape table, 1224 x 792 points
    ("champlain-towers", 99, (1700, 2406)),         # A4
])
def test_normal_pages_are_drawn_as_before(pdf, page, size):
    image = Image.open(io.BytesIO(proof.page_image(str(RAW / f"{pdf}.pdf"), page)))
    assert image.size == size


def test_a_page_that_does_not_exist_is_not_found(client):
    assert client.get("/proof/pinnacle-ute-creek/0.png").status_code == 404
    assert client.get("/proof/pinnacle-ute-creek/999.png").status_code == 404


# ---------------------------------------------------------------- A4: the daily limit holds

def test_two_uploads_at_once_cannot_both_slip_under_the_limit(client, clean, uploads_on, held_threads,
                                                              monkeypatch):
    monkeypatch.setattr(get_settings(), "try_daily_limit", 1)
    results, gate = [], threading.Barrier(6)

    def try_one():
        gate.wait()
        try:
            results.append(tryit.start(SAMPLE, "same-time.pdf"))
        except tryit.UploadRejected as refused:
            results.append(refused.code)

    threads = [threading.Thread(target=try_one) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(r.startswith("u-") for r in results) == 1
    assert results.count("daily-limit") == 5
    assert len(list(tryit.uploads_dir().glob("*.pdf"))) == 1          # refused ones leave no file


def test_a_failed_upload_still_counts_toward_the_limit(client, clean, uploads_on, held_threads, monkeypatch):
    stand_in_ai(monkeypatch, error=RuntimeError("stand-in failure"))
    upload(client)
    held_threads[0]()
    assert tryit.uploads_today() == 1


def test_fifteen_uploads_a_day_unless_the_server_says_otherwise():
    from app.settings import Settings

    assert Settings.model_fields["try_daily_limit"].default == 15


def test_upload_links_are_hard_to_guess(client, clean, uploads_on, held_threads):
    assert re.fullmatch(r"u-[0-9a-f]{32}", upload(client))


# ---------------------------------------------------------------- B2: the app's database role can change nothing

@pytest.mark.parametrize("statement", [
    "create table intruder (id int)",
    "drop table study",
    "alter table study add column intruder int",
    "truncate study",
    "update alembic_version set version_num = 'x'",
    "create role intruder",
])
def test_the_app_role_cannot_change_the_schema(database, statement):
    with psycopg.connect(database) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(statement)


def test_the_app_role_reads_and_writes_rows_and_is_not_a_superuser(database):
    with psycopg.connect(database) as conn:
        assert conn.execute("select rolsuper, rolcreatedb, rolcreaterole from pg_roles where rolname = current_user"
                            ).fetchone() == (False, False, False)
        assert conn.execute("select count(*) from study").fetchone()[0] >= 0
        conn.execute("insert into upload_job (id, filename, pages, step, components, started_at) "
                      "values ('u-roletest00000', 'a.pdf', 1, 'failed', 0, now())")
        conn.execute("delete from upload_job where id = 'u-roletest00000'")
        assert conn.execute("show statement_timeout").fetchone()[0] == "15s"
        assert conn.execute("select count(*) from pg_tables where tableowner = current_user").fetchone()[0] == 0


# ---------------------------------------------------------------- B4, B5: headers and the API description

def test_pages_carry_security_headers_and_a_strict_script_policy(client):
    headers = client.get("/").headers
    policy = headers["content-security-policy"]
    assert "script-src 'self'" in policy and "unsafe-inline" not in policy and "frame-ancestors 'none'" in policy
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["strict-transport-security"].startswith("max-age=")
    assert headers["referrer-policy"]


def test_pdfs_get_no_policy_that_would_break_the_browser_viewer(client):
    headers = client.get("/source/pinnacle-ute-creek.pdf").headers
    assert "content-security-policy" not in headers and headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("template", sorted(TEMPLATES.glob("*.html")), ids=lambda p: p.name)
def test_templates_have_no_inline_script_or_style(template):
    html = template.read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert " style=" not in html and "<style" not in html and " on" + "click=" not in html


def test_the_api_description_is_not_public(client):
    assert client.get("/openapi.json").status_code == 404


# ---------------------------------------------------------------- B6, B7: what a link can make the site say

def test_an_error_link_shows_only_sentences_the_site_wrote(client, uploads_on):
    assert "Anyone can write this" not in client.get("/studies", params={"error": "Anyone can write this"}).text
    assert "Today&#39;s limit of 10 uploads is used up" in client.get("/studies?error=daily-limit").text


def test_a_slug_with_a_trailing_newline_is_refused():
    assert app.main.SLUG.fullmatch("pinnacle-ute-creek")
    assert not app.main.SLUG.fullmatch("pinnacle-ute-creek\n")


# ---------------------------------------------------------------- D1, D8: logging and error pages

def test_a_failed_upload_is_logged_with_its_traceback(client, clean, uploads_on, held_threads, monkeypatch, caplog):
    stand_in_ai(monkeypatch, error=RuntimeError("stand-in failure"))
    job_id = upload(client)
    with caplog.at_level(logging.ERROR, logger="reserves.upload"):
        held_threads[0]()
    record = next(r for r in caplog.records if job_id in r.getMessage())
    assert record.exc_info and "stand-in failure" in str(record.exc_info[1])


def test_a_wrong_link_shows_a_page_not_found_page(client):
    response = client.get("/no-such-page")
    assert response.status_code == 404 and "text/html" in response.headers["content-type"]
    assert "<h1>Page not found</h1>" in response.text and 'href="/"' in response.text


@pytest.mark.parametrize("path, json_answer", [("/studies", False), ("/study/south-bay.json", True)])
def test_a_server_error_shows_a_plain_page(client, monkeypatch, path, json_answer):
    from fastapi.testclient import TestClient

    def broken(*args, **kwargs):
        raise RuntimeError("stand-in failure")

    monkeypatch.setattr(app.main, "fetch_studies", broken)
    monkeypatch.setattr(app.main, "upload_file", broken)
    monkeypatch.setattr(app.main.get_settings(), "data_dir", Path("/nowhere"))
    response = TestClient(app.main.app, raise_server_exceptions=False).get(path)
    assert response.status_code == 500
    if json_answer:
        assert response.json() == {"detail": "Server error"}
    else:
        assert "<h1>Something went wrong</h1>" in response.text and 'href="/"' in response.text


def test_json_links_still_answer_in_json(client):
    response = client.get("/study/no-such-study.json")
    assert response.status_code == 404 and response.json() == {"detail": "Not Found"}


def test_a_missing_setting_stops_the_app_with_a_clear_message(monkeypatch):
    from app.settings import SettingsError

    monkeypatch.delenv("DATABASE_URL")
    get_settings.cache_clear()
    try:
        with pytest.raises(SettingsError, match="DATABASE_URL: missing"):
            get_settings()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert get_settings().database_url
