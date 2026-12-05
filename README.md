# Reserve studies, one view

Eight public HOA and condo reserve studies, read from PDF into PostgreSQL and shown the way
an operator who manages several communities would see them. The Portfolio page answers two
questions: who is underfunded, and what comes due in the next five years. Every number links
to the page of the study it came from.

**Live:** https://fixai.amaankhan.site/?ref=github

**Video (under 90 seconds):** https://www.loom.com/share/73b7724d05924a90ae3aa79574d2e18f

## Check it yourself, on the live link

1. **Click any underlined number.** The page of the study opens beside it with that number highlighted.
2. **Add your own reserve study PDF** under Reserve studies, or run the sample one. It is read, checked and loaded while you watch.
3. **Search the components** across all eight communities.

## The pages

| Page | What it shows |
|---|---|
| Portfolio `/` | Who is underfunded, and what comes due in the next five years |
| One community `/study/<name>` | Its funding, its five-year schedule and every component |
| Components `/components` | All 204 components under one catalog of building parts |
| Reserve studies `/studies` | The 8 studies and the box to add one |
| How it was built `/how` | What was promised, and where it is |

## Result

| Check, done by code with no AI | Result |
|---|---|
| Dollar figures found printed on the page they link to | 361 of 361 |
| Yearly totals that add up to the study's own total | 40 of 40 |
| Printed fully funded balances reproduced to the dollar from the components | 6 of 6 |

204 components across 8 communities and 3 report layouts. Reading all 8 PDFs cost about $5.50.

## How it works

1. **Read** (`pipeline/extract.py`). Claude reads each PDF's pages directly and returns the
   components, costs, lives, reserve balance and five-year schedule, each with its page number.
   The pages are read as images because the tables lose their columns as plain text.
2. **Check** (`pipeline/verify.py`). Code opens the PDF and confirms each figure is printed on
   the page the model cited. It corrects a citation that is a page off, and flags anything it
   cannot find. It also adds up each year's components against the study's own total.
3. **Load** (`app/load.py`, `app/models.py`). The checked JSON goes into PostgreSQL through
   SQLAlchemy. Alembic migrations (`migrations/`) create the tables. One view works out the
   funding position. A table of 15 rules puts every component under one of 15 building parts,
   so "Bay Club Shingle Roof" and "Roofs, Asphalt Shingles" compare. Loading is safe to repeat:
   a study is replaced only when its checked file changes, and uploaded studies are kept.
4. **Show** (`app/main.py`). FastAPI renders every page from the database.

## Run it

```bash
cp .env.example .env               # then set POSTGRES_PASSWORD and APP_DB_PASSWORD
docker compose up --build          # http://localhost:8000
```

Before the web app starts, a one-off `migrate` service runs `python -m app.migrate`: the
migrations, then the app's own database role, then the loader. The web app logs in as that
role, which can read and write rows but cannot create, change or drop anything.

To redo the extraction (needs `ANTHROPIC_API_KEY` in `.env`):

```bash
uv sync
uv run python -m pipeline.extract --force
uv run python -m pipeline.verify
uv run --env-file .env pytest      # database tests need: docker compose up -d db
```

The tests build their own database, `spend_test`, through the migrations, and never touch
the one the app uses.

To change the database: edit `app/models.py`, then

```bash
uv run alembic revision --autogenerate -m "what changed"   # review the new file in migrations/versions/
uv run alembic upgrade head
```

To add a study: put the PDF in `data/raw/`, add a line to `data/sources.json`, run the two
pipeline steps.

## Where things are

| Path | What |
|---|---|
| `data/sources.json` | The 8 studies and where each PDF came from |
| `data/raw/` | The PDFs |
| `data/extracted/` | What the model returned, untouched |
| `data/verified/` | The same, with each figure marked found, moved or not found |
| `pipeline/models.py` | The fields pulled from each study |
| `pipeline/partial.py` | Reads the model's answer while it is still being written, for the upload progress page |
| `app/models.py` | The tables and the two views |
| `migrations/` | Alembic migrations: tables, the building-part rules and the two views |
| `app/settings.py` | Every setting, read from environment variables and checked on start |
| `app/migrate.py` | Readies the database: migrations, the app's role, the checked studies |
| `app/guards.py` | Security headers and the upload size limit |
| `app/proof.py` | Finds a number on its PDF page for the highlight |
| `app/tryit.py` | Runs the pipeline on a visitor's upload |
| `deploy/README.md` | How it is hosted: one Oracle Cloud server, Docker, automatic HTTPS |

## Limits

- Each study is a snapshot at its own date (2018 to 2025). "Next five years" is counted from
  each study's first year.
- Two studies use a cash-flow method and print no percent funded. Theirs is calculated from
  their own component list with the standard formula (cost × years used ÷ useful life) and
  marked "calculated" on the page. Where a useful life is printed as a range, the midpoint is used.
- "Underfunded" is below 70% funded, the reserve study industry's usual line. Under 30% is
  shown as Weak, 30 to 70% as Fair, 70% or more as Strong.
- Percent funded compares the reserve balance with the wear on everything the community
  owns, not with the next five years. A community can be Weak and still have enough cash for
  the repairs due soon.
- There is no login. A real operator view would sit behind one.
- Building parts are assigned by keyword rules, not by a person. One component of 204 falls
  under "Other".
- Uploads are capped at 15 a day, 25 MB, 150 pages and 10 minutes. Each costs about $0.25 to $1 to read.
- Uploads are read in a background thread of the web process. A product would use a job queue.
