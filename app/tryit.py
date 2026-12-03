"""Let a visitor upload their own reserve study and watch it go through the pipeline.

The same three steps as the built-in studies, run live:
read with Claude -> check every number against the PDF with code -> load into PostgreSQL.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from datetime import date, datetime

import anthropic
import psycopg
import pypdfium2 as pdfium

from app.load import UPLOADS, database_url, insert_record
from pipeline.extract import TASK, read_pdf
from pipeline.verify import PDFIUM_LOCK, verify_study

MAX_BYTES = 25 * 1024 * 1024
MAX_PAGES = 150
DAILY_LIMIT = int(os.environ.get("TRY_DAILY_LIMIT", "10"))  # each upload costs about $0.25 to $1 to read

UPLOAD_TASK = (
    TASK + " If this document is not a reserve study for a homeowner or condominium association, "
    "return an empty components list and begin notes with NOT_A_RESERVE_STUDY."
)

JOBS: dict[str, dict] = {}
_jobs_lock = threading.Lock()
_one_at_a_time = threading.Semaphore(2)


class UploadRejected(Exception):
    """The upload cannot be processed; the message is shown to the visitor."""


def enabled() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def uploads_today() -> int:
    if not UPLOADS.exists():
        return 0
    today = date.today()
    return sum(1 for p in UPLOADS.glob("*.pdf") if date.fromtimestamp(p.stat().st_mtime) == today)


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
        raise UploadRejected("That PDF could not be opened.")
    if pages > MAX_PAGES:
        pdf_path.unlink(missing_ok=True)
        raise UploadRejected(f"That PDF has {pages} pages. The limit is {MAX_PAGES}.")

    with _jobs_lock:
        JOBS[job_id] = {
            "id": job_id, "filename": filename, "pages": pages, "step": "waiting",
            "components": 0, "numbers": None, "error": None, "started": time.time(), "finished": None,
        }
    threading.Thread(target=_run, args=(job_id, pdf_bytes), daemon=True).start()
    return job_id


def status(job_id: str) -> dict | None:
    job = JOBS.get(job_id)
    if job is None:
        return None
    return {**job, "seconds": int((job["finished"] or time.time()) - job["started"])}


def _run(job_id: str, pdf_bytes: bytes) -> None:
    job = JOBS[job_id]
    pdf_path = UPLOADS / f"{job_id}.pdf"
    try:
        with _one_at_a_time:
            job["step"] = "reading"
            job["started"] = time.time()
            client = anthropic.Anthropic()
            record = read_pdf(
                client, pdf_bytes, task=UPLOAD_TASK,
                on_progress=lambda count: job.__setitem__("components", count),
            )
            study = record["study"]
            if study["notes"].startswith("NOT_A_RESERVE_STUDY") or not study["components"]:
                raise UploadRejected("This does not look like a reserve study, so nothing was loaded.")
            job["components"] = len(study["components"])

            job["step"] = "checking"
            record["source"] = {"slug": job_id, "name": study["community_name"], "file": pdf_path.name, "url": ""}
            record["read_seconds"] = round(time.time() - job["started"])
            record["uploaded_at"] = datetime.now().isoformat(timespec="seconds")
            record = verify_study(record, pdf_path)
            job["numbers"] = record["checks"]["numbers"]

            job["step"] = "loading"
            (UPLOADS / f"{job_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
            with psycopg.connect(database_url()) as conn:
                insert_record(conn, record, uploaded=True)
            job["step"] = "done"
    except UploadRejected as error:
        job["error"] = str(error)
    except anthropic.RateLimitError:
        job["error"] = "The AI service is busy. Please try again in a minute."
    except anthropic.APIStatusError as error:
        job["error"] = f"The AI service returned an error ({error.status_code})."
    except anthropic.APIConnectionError:
        job["error"] = "Could not reach the AI service."
    except Exception as error:  # shown to the visitor instead of a page that spins forever
        job["error"] = f"Something went wrong while processing the file: {type(error).__name__}."
    finally:
        job["finished"] = time.time()
        if job["error"]:
            job["step"] = "failed"
            (UPLOADS / f"{job_id}.json").unlink(missing_ok=True)
