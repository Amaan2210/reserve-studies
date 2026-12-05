"""Let a visitor upload their own reserve study and watch it go through the pipeline.

The same three steps as the built-in studies, run live:
read with Claude -> check every number against the PDF with code -> load into PostgreSQL.

Each upload is a row in upload_job. The work runs in a background thread of the web process.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import anthropic
import pypdfium2 as pdfium
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db import new_session
from app.load import insert_record
from app.models import Study, UploadJob
from app.settings import get_settings
from pipeline.extract import TASK, read_pdf
from pipeline.verify import PDFIUM_LOCK, verify_study

log = logging.getLogger("reserves.upload")

MAX_BYTES = 25 * 1024 * 1024
MAX_PAGES = 150
DAILY_LIMIT_LOCK = 7_400_001   # PostgreSQL advisory lock id: one upload at a time checks and takes today's count

UPLOAD_TASK = (
    TASK + " If this document is not a reserve study for a homeowner or condominium association, "
    "return an empty components list and begin notes with NOT_A_RESERVE_STUDY."
)
UNFINISHED = ("waiting", "reading", "checking", "loading")

# Why an upload was turned away, shown on the Reserve studies page. Only the code travels in the link.
REFUSALS = {
    "off": "Uploads are switched off on this server.",
    "too-big": "That file is over 25 MB.",
    "not-pdf": "That file is not a PDF.",
    "unreadable": "That PDF could not be opened.",
    "too-many-pages": f"That PDF has more than {MAX_PAGES} pages.",
    "daily-limit": "Today's limit of {limit} uploads is used up. Try again tomorrow.",
}

_reading_slots = threading.Semaphore(2)   # at most two studies are read by the AI at once


class UploadRejected(Exception):
    """The upload cannot be processed. code is a key of REFUSALS."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def refusal(code: str | None) -> str | None:
    """The sentence for a code from a link; nothing for a code we did not make."""
    sentence = REFUSALS.get(code or "")
    return sentence and sentence.format(limit=get_settings().try_daily_limit)


def enabled() -> bool:
    return get_settings().anthropic_api_key is not None


def uploads_dir() -> Path:
    return get_settings().upload_dir


def now() -> datetime:
    return datetime.now(UTC)


def midnight() -> datetime:
    return now().replace(hour=0, minute=0, second=0, microsecond=0)


def count_today(session: Session) -> int:
    """Uploads started since midnight UTC, whether they finished or failed."""
    query = select(func.count()).select_from(UploadJob).where(UploadJob.started_at >= midnight())
    return session.scalar(query) or 0


def uploads_today() -> int:
    with new_session() as session:
        return count_today(session)


def start(pdf_bytes: bytes, filename: str) -> str:
    if not enabled():
        raise UploadRejected("off")
    if len(pdf_bytes) > MAX_BYTES:
        raise UploadRejected("too-big")
    if not pdf_bytes.startswith(b"%PDF"):
        raise UploadRejected("not-pdf")

    job_id = "u-" + secrets.token_hex(16)
    folder = uploads_dir()
    folder.mkdir(parents=True, exist_ok=True)
    pdf_path = folder / f"{job_id}.pdf"
    pdf_path.write_bytes(pdf_bytes)
    try:
        pages = count_pages(pdf_path)
        if pages > MAX_PAGES:
            raise UploadRejected("too-many-pages")
        take_todays_slot(job_id, filename, pages)
    except BaseException:
        pdf_path.unlink(missing_ok=True)
        raise
    in_background(_run, job_id, pdf_bytes)
    return job_id


def in_background(work, *args) -> None:
    """Uploads are read in a thread of the web process; a product would hand them to a job queue."""
    threading.Thread(target=work, args=args, daemon=True).start()


def count_pages(pdf_path: Path) -> int:
    try:
        with PDFIUM_LOCK:
            pdf = pdfium.PdfDocument(pdf_path)
            try:
                return len(pdf)
            finally:
                pdf.close()
    except pdfium.PdfiumError:
        raise UploadRejected("unreadable") from None


def take_todays_slot(job_id: str, filename: str, pages: int) -> None:
    """Count today's uploads and add this one in one step, so two at once cannot both slip under the limit."""
    with new_session() as session, session.begin():
        session.execute(select(func.pg_advisory_xact_lock(DAILY_LIMIT_LOCK)))
        if count_today(session) >= get_settings().try_daily_limit:
            raise UploadRejected("daily-limit")
        session.add(UploadJob(id=job_id, filename=filename[:200], pages=pages, step="waiting", components=0,
                              started_at=now()))


def status(job_id: str) -> dict | None:
    """What the progress page shows, in the shape try.js reads."""
    with new_session() as session:
        job = session.get(UploadJob, job_id)
    if job is None:
        return None
    numbers = None
    if job.numbers_found is not None:
        numbers = {"found": job.numbers_found, "moved": job.numbers_moved, "not_found": job.numbers_not_found}
    return {
        "id": job.id, "filename": job.filename, "pages": job.pages, "step": job.step,
        "components": job.components, "numbers": numbers, "error": job.error,
        "seconds": int(((job.finished_at or now()) - job.started_at).total_seconds()),
    }


def fail_unfinished() -> int:
    """On start: a job that was half-way when the server stopped will never finish."""
    with new_session() as session:
        unfinished = list(session.scalars(select(UploadJob.id).where(UploadJob.step.in_(UNFINISHED))))
        session.execute(
            update(UploadJob).where(UploadJob.id.in_(unfinished)).values(
                step="failed", error="The server restarted while reading this file. Please try again.",
                finished_at=now(),
            )
        )
        session.commit()
    for job_id in unfinished:
        log.warning("Upload %s was left half-way by a restart; marked failed", job_id)
    return len(unfinished)


def remove_unloaded_pdfs() -> int:
    """On start: delete uploaded PDFs that belong to no loaded study, such as those of failed uploads.

    A PDF that still has its JSON file is kept: it is an upload from before the database kept
    them, waiting for `python -m app.load --import-uploads`.
    """
    folder = uploads_dir()
    if not folder.exists():
        return 0
    with new_session() as session:
        loaded = set(session.scalars(select(Study.slug).where(Study.uploaded)))
    removed = 0
    for path in folder.glob("u-*.pdf"):
        if path.stem not in loaded and not path.with_suffix(".json").exists():
            path.unlink(missing_ok=True)
            removed += 1
    if removed:
        log.info("Removed %d uploaded PDFs that belong to no loaded study", removed)
    return removed


def _save(job_id: str, **values) -> None:
    with new_session() as session:
        session.execute(update(UploadJob).where(UploadJob.id == job_id).values(**values))
        session.commit()


def _client() -> anthropic.Anthropic:
    settings = get_settings()
    return anthropic.Anthropic(
        api_key=settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None,
        timeout=anthropic.Timeout(settings.anthropic_timeout_seconds, connect=10.0),
        max_retries=1,
    )


def _run(job_id: str, pdf_bytes: bytes) -> None:
    folder = uploads_dir()
    pdf_path = folder / f"{job_id}.pdf"
    error = None
    try:
        with _reading_slots:
            started = time.time()
            _save(job_id, step="reading")
            components_seen = 0

            def progress(count: int) -> None:
                nonlocal components_seen
                if count != components_seen:   # only write when the count moves
                    components_seen = count
                    _save(job_id, components=count)

            record = read_pdf(_client(), pdf_bytes, task=UPLOAD_TASK, on_progress=progress)
            study = record["study"]
            if study["notes"].startswith("NOT_A_RESERVE_STUDY") or not study["components"]:
                raise UploadRejected("not-a-reserve-study")
            _save(job_id, step="checking", components=len(study["components"]))

            record["source"] = {"slug": job_id, "name": study["community_name"], "file": pdf_path.name, "url": ""}
            record["read_seconds"] = round(time.time() - started)
            record["uploaded_at"] = datetime.now().isoformat(timespec="seconds")
            record = verify_study(record, pdf_path)
            numbers = record["checks"]["numbers"]
            _save(job_id, step="loading", numbers_found=numbers["found"], numbers_moved=numbers["moved"],
                  numbers_not_found=numbers["not_found"])

            # The file backs the "What the AI returned" link; the database is the study's record.
            (folder / f"{job_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
            with new_session() as session:
                insert_record(session, record, uploaded=True)
                session.commit()
            _save(job_id, step="done", finished_at=now())
            log.info("Upload %s loaded: %d components", job_id, len(study["components"]))
    except UploadRejected:
        error = "This does not look like a reserve study, so nothing was loaded."
        log.info("Upload %s refused: not a reserve study", job_id)
    except anthropic.RateLimitError:
        error = "The AI service is busy. Please try again in a minute."
        log.warning("Upload %s: the AI service is rate limiting", job_id)
    except anthropic.APIStatusError as api_error:
        error = f"The AI service returned an error ({api_error.status_code})."
        log.error("Upload %s: AI service error %s (request %s)", job_id, api_error.status_code,
                  api_error.request_id)
    except anthropic.APIConnectionError:
        error = "Could not reach the AI service."
        log.exception("Upload %s: could not reach the AI service", job_id)
    except Exception as unexpected:  # shown to the visitor instead of a page that spins forever
        error = f"Something went wrong while processing the file: {type(unexpected).__name__}."
        log.exception("Upload %s failed", job_id)
    if error:
        # Nothing of a failed upload stays on the server, so its links stop working.
        (folder / f"{job_id}.json").unlink(missing_ok=True)
        pdf_path.unlink(missing_ok=True)
        _save(job_id, step="failed", error=error, finished_at=now())
