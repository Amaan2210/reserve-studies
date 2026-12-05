"""Step 1: read each reserve study PDF with Claude and save what it finds as JSON.

    uv run python -m pipeline.extract              # every study not yet extracted
    uv run python -m pipeline.extract south-bay    # one study
    uv run python -m pipeline.extract --force      # redo all

The model reads the PDF pages themselves (not scraped text), because the tables
in these reports lose their columns when converted to text.
"""

from __future__ import annotations

import base64
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import anthropic
from dotenv import load_dotenv

from pipeline.models import OUTLOOK_YEARS, Study, strict_schema
from pipeline.partial import PartialJson

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "extracted"

MODEL = "claude-opus-5-5"

SYSTEM = f"""You read reserve studies for homeowner and condominium associations and record \
what they say as structured data. A reserve study lists the shared parts of a property the \
association must repair or replace (roofs, paving, elevators), what each costs, how long each \
has left, and how much money the association holds to pay for them.

People will use your output to decide which communities are short of money, and every number \
you record will be shown next to a link to the page you say it came from. So accuracy matters \
more than coverage: record what is printed, and use null when the study does not state something. \
Never estimate, calculate or fill in a figure the study does not print.

Page numbers
- Every *_page and source_page value is the position of the page in the PDF file: the first \
page of the file is 1, the next is 2, and so on. This is usually different from the page number \
printed in the page footer. Count the file's pages, do not copy the printed number.
- Cite the page where the figure itself is printed. If a figure appears on several pages, prefer \
the main component table over a narrative mention.

Components
- Record every component the study funds, one entry per line of its component table. Do not \
merge lines and do not skip small ones. Leave out lines the study marks as unfunded or excluded.
- cost is the current-dollar cost for the whole component, done once. Where a study prints a \
low and a high estimate and an average, use the average and also fill cost_low and cost_high. \
Where a study splits a component into phases, cost is the total across all phases.
- If useful or remaining life is printed as a range, put what is printed in life_as_printed and \
use the midpoint of the range for the numeric field ("15 to 20" is 17.5). "to 35" means 35 and \
"30+" means 30. A one-time project with no repeat cycle has a useful life of 0.

Upcoming spending
- The study's first fiscal year is the year its fiscal_year_start falls in. The outlook is that \
year and the {OUTLOOK_YEARS - 1} years after it.
- For each component, scheduled holds the amounts the study's own year-by-year expense table \
shows for those {OUTLOOK_YEARS} years. Use the amounts as printed in that table (they are \
normally inflated), one entry per year that has spending. If the study has no year-by-year \
table per component, leave scheduled empty.
- annual_totals holds the study's own total line for each of those {OUTLOOK_YEARS} years, \
including years where the total is zero.
- Where a fiscal year spans two calendar years, label it by the calendar year it starts in.

Money in the bank
- starting_reserve_balance is the reserve cash the study starts its projection from.
- fully_funded_balance and percent_funded are only what the study prints. Many studies that use \
a cash-flow method print neither: use null for those.
- current_annual_contribution is what the association pays into reserves now (the most recent \
budgeted rate). recommended_annual_contribution is what the study recommends for its first full \
year. Where the study prints monthly figures, multiply by 12. Cite the page each one is printed on.
- units is the number of homes. If the study only gives counts by home type, add them up."""

TASK = (
    "Record this reserve study. Work through the component tables line by line, then the "
    "year-by-year expense table, then the summary figures."
)


def read_pdf(client: anthropic.Anthropic, pdf_bytes: bytes, task: str = TASK, on_progress=None) -> dict:
    """Send one PDF to Claude and return what it found.

    on_progress, if given, is called with the study as far as the model has written it
    (the same keys as Study, some still missing), so a web page can show the work as it happens.
    """
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=64000,
        # If a safety classifier declines the request, the API reruns it on a
        # fallback model in the same call instead of returning nothing.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={
            "effort": "high",
            "format": {"type": "json_schema", "schema": strict_schema(Study)},
        },
        system=SYSTEM,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": base64.standard_b64encode(pdf_bytes).decode(),
                        },
                    },
                    {"type": "text", "text": task},
                ],
            }
        ],
    ) as stream:
        if on_progress:
            so_far = PartialJson()
            for chunk in stream.text_stream:
                if so_far.feed(chunk):
                    on_progress(so_far.value())
        message = stream.get_final_message()

    if message.stop_reason == "refusal":
        raise RuntimeError("the model declined to read this file")
    if message.stop_reason == "max_tokens":
        raise RuntimeError("the output was cut off before the study was complete")

    text = next(block.text for block in message.content if block.type == "text")
    study = Study.model_validate_json(text)

    return {
        "model": message.model,
        "extracted_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "usage": {
            "input_tokens": message.usage.input_tokens,
            "output_tokens": message.usage.output_tokens,
        },
        "study": study.model_dump(mode="json"),
    }


def extract_one(client: anthropic.Anthropic, source: dict) -> dict:
    return {"source": source, **read_pdf(client, (RAW / source["file"]).read_bytes())}


def run(source: dict, client: anthropic.Anthropic) -> str:
    slug = source["slug"]
    try:
        result = extract_one(client, source)
    except anthropic.AuthenticationError:
        return f"{slug}: FAILED - the API key was rejected"
    except anthropic.RateLimitError:
        return f"{slug}: FAILED - rate limited, run it again in a minute"
    except anthropic.BadRequestError as error:
        return f"{slug}: FAILED - request rejected: {error.message}"
    except anthropic.APIStatusError as error:
        return f"{slug}: FAILED - API error {error.status_code}: {error.message}"
    except anthropic.APIConnectionError:
        return f"{slug}: FAILED - could not reach the API"
    except (RuntimeError, ValueError) as error:
        return f"{slug}: FAILED - {error}"

    (OUT / f"{slug}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    study = result["study"]
    usage = result["usage"]
    return (
        f"{slug}: {len(study['components'])} components, "
        f"{usage['input_tokens']:,} tokens in, {usage['output_tokens']:,} out"
    )


def main(argv: list[str]) -> int:
    load_dotenv(ROOT / ".env")
    force = "--force" in argv
    wanted = [arg for arg in argv if not arg.startswith("--")]

    sources = json.loads((ROOT / "data" / "sources.json").read_text(encoding="utf-8"))
    if wanted:
        sources = [s for s in sources if s["slug"] in wanted]
    elif not force:
        sources = [s for s in sources if not (OUT / f"{s['slug']}.json").exists()]
    if not sources:
        print("Nothing to extract. Use --force to redo.")
        return 0

    OUT.mkdir(parents=True, exist_ok=True)
    # One study takes a few minutes to read; a call stuck for longer than this is given up.
    client = anthropic.Anthropic(timeout=anthropic.Timeout(900, connect=10))
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda s: run(s, client), sources))
    for line in results:
        print(line)
    return 1 if any("FAILED" in line for line in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
