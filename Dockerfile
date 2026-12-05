FROM python:3.15-slim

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

# The app opens strangers' PDFs, so it runs as a user that owns nothing but the uploads folder.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && mkdir -p data/uploads && chown app:app data/uploads
USER app

ENV PATH="/srv/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8000
# The database is made ready first, by the migrate service (python -m app.migrate).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
