"""Let a visitor upload their own reserve study and watch it go through the pipeline.

The same three steps as the built-in studies, run live:
read with Claude -> check every number against the PDF with code -> load into PostgreSQL.

Each upload is a row in upload_job. The work runs in a background thread of the web process.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from datetime import UTC, datetime

import anthropic
import pypdfium2 as pdfium
from sqlalchemy import func, select, update

from app.db import new_session
from app.load import UPLOADS, insert_record
from app.models import UploadJob
from pipeline.extract import TASK, read_pdf
from pipeline.verify import PDFIUM_LOCK, verify_study

MAX_BYTES = 25 * 1024 * 1024
MAX_PAGES = 150
DAILY_LIMIT = int(os.environ.get("TRY_DAILY_LIMIT", "10"))  # each upload costs about $0.25 to $1 to read

UPLOAD_TASK = (
    TASK + " If this document is not a reserve study for a homeowner or condominium association, "
    "return an empty components list and begin notes with NOT_A_RESERVE_STUDY."
)
UNFINISHED = ("waiting", "reading", "checking", "loading")

_one_at_a_time = threading.Semaphore(2)


class UploadRejected(Exception):
    """The upload cannot be processed; the message is shown to the visitor."""


def enabled() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def now() -> datetime:
    return datetime.now(UTC)


def uploads_today() -> int:
    """Uploads started since midnight UTC."""
    midnight = now().replace(hour=0, minute=0, second=0, microsecond=0)
    with new_session() as session:
        return session.scalar(select(func.count()).select_from(UploadJob).where(UploadJob.started_at >= midnight))


def start(pdf_bytes: bytes, filename: str) -> str:
    if not enabled():
        raise UploadRejected("Uploads are switched off on this server.")
    if len(pdf_bytes) > MAX_BYTES:
        raise UploadRejected("That file is over 25 MB.")
    if not pdf_bytes.startswith(b"%PDF"):
        raise UploadRejected("That file is not a PDF.")
    if uploads_today() >= DAILY_LIMIT:
        raise UploadRejected(f"Today's limit of {DAILY_LIMIT} uploads is used up. Try again tomorrow.")

    job_id = "u-" + secrets.token_hex(6)
    UPLOADS.mkdir(parents=True, exist_ok=True)
    pdf_path = UPLOADS / f"{job_id}.pdf"
    pdf_path.write_bytes(pdf_bytes)
    try:
        with PDFIUM_LOCK:
            pdf = pdfium.PdfDocument(pdf_path)
            pages = len(pdf)
            pdf.close()
    except Exception:
        pdf_path.unlink(missing_ok=True)
        raise UploadRejected("That PDF could not be opened.") from None
    if pages > MAX_PAGES:
        pdf_path.unlink(missing_ok=True)
        raise UploadRejected(f"That PDF has {pages} pages. The limit is {MAX_PAGES}.")

    with new_session() as session:
        session.add(UploadJob(id=job_id, filename=filename, pages=pages, step="waiting", components=0,
                              started_at=now()))
        session.commit()
    threading.Thread(target=_run, args=(job_id, pdf_bytes), daemon=True).start()
    return job_id


def status(job_id: str) -> dict | None:
    """What the progress page shows, in the shape try.html reads."""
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
        result = session.execute(
            update(UploadJob).where(UploadJob.step.in_(UNFINISHED)).values(
                step="failed", error="The server restarted while reading this file. Please try again.",
                finished_at=now(),
            )
        )
        session.commit()
        return result.rowcount


def _save(job_id: str, **values) -> None:
    with new_session() as session:
        session.execute(update(UploadJob).where(UploadJob.id == job_id).values(**values))
        session.commit()


def _run(job_id: str, pdf_bytes: bytes) -> None:
    pdf_path = UPLOADS / f"{job_id}.pdf"
    error = None
    try:
        with _one_at_a_time:
            started = time.time()
            _save(job_id, step="reading", started_at=now())
            components_seen = 0

            def progress(count: int) -> None:
                nonlocal components_seen
                if count != components_seen:   # only write when the count moves
                    components_seen = count
                    _save(job_id, components=count)

            record = read_pdf(anthropic.Anthropic(), pdf_bytes, task=UPLOAD_TASK, on_progress=progress)
            study = record["study"]
            if study["notes"].startswith("NOT_A_RESERVE_STUDY") or not study["components"]:
                raise UploadRejected("This does not look like a reserve study, so nothing was loaded.")
            _save(job_id, step="checking", components=len(study["components"]))

            record["source"] = {"slug": job_id, "name": study["community_name"], "file": pdf_path.name, "url": ""}
            record["read_seconds"] = round(time.time() - started)
            record["uploaded_at"] = datetime.now().isoformat(timespec="seconds")
            record = verify_study(record, pdf_path)
            numbers = record["checks"]["numbers"]
            _save(job_id, step="loading", numbers_found=numbers["found"], numbers_moved=numbers["moved"],
                  numbers_not_found=numbers["not_found"])

            # The file backs the "What the AI returned" link; the database is the study's record.
            (UPLOADS / f"{job_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
            with new_session() as session:
                insert_record(session, record, uploaded=True)
                session.commit()
            _save(job_id, step="done", finished_at=now())
    except UploadRejected as rejected:
        error = str(rejected)
    except anthropic.RateLimitError:
        error = "The AI service is busy. Please try again in a minute."
    except anthropic.APIStatusError as api_error:
        error = f"The AI service returned an error ({api_error.status_code})."
    except anthropic.APIConnectionError:
        error = "Could not reach the AI service."
    except Exception as unexpected:  # shown to the visitor instead of a page that spins forever
        error = f"Something went wrong while processing the file: {type(unexpected).__name__}."
    if error:
        (UPLOADS / f"{job_id}.json").unlink(missing_ok=True)
        _save(job_id, step="failed", error=error, finished_at=now())
