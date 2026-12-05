FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /bin/uv
WORKDIR /srv

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-default-groups --no-install-project

COPY alembic.ini ./
COPY migrations ./migrations
COPY pipeline ./pipeline
COPY app ./app
COPY data/sources.json ./data/sources.json
COPY data/raw ./data/raw
COPY data/verified ./data/verified
COPY data/samples ./data/samples

ENV PATH="/srv/.venv/bin:$PATH"
EXPOSE 8000
# Bring the database to the latest migration and load the checked studies, then serve.
CMD ["sh", "-c", "alembic upgrade head && python -m app.load && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips '*'"]
