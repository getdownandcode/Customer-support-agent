FROM node:24-slim AS frontend
WORKDIR /build
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.11.23 AS uv
FROM python:3.12-slim

COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache
RUN useradd --create-home quickbite
COPY --chown=quickbite:quickbite alembic.ini ./
COPY --chown=quickbite:quickbite migrations ./migrations
COPY --chown=quickbite:quickbite app ./app
COPY --chown=quickbite:quickbite scripts ./scripts
COPY --chown=quickbite:quickbite docs ./docs
COPY --from=frontend --chown=quickbite:quickbite /build/dist ./web/dist
USER quickbite
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
