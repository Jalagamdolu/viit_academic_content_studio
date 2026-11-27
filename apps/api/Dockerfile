# syntax=docker/dockerfile:1
# Build context: repository root (see docker-compose.yml).
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
COPY packages ./packages
COPY apps/api ./apps/api
COPY apps/worker ./apps/worker
RUN uv sync --frozen --no-dev --package viit-api

ENV PATH="/app/.venv/bin:$PATH"
RUN useradd --system --uid 10001 app
USER app
EXPOSE 8000
CMD ["uvicorn", "viit_api.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
