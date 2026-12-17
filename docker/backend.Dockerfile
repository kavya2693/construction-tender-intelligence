FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy
RUN pip install --no-cache-dir uv==0.12.13
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/ ./
COPY datagen/ /app/datagen/
RUN uv sync --frozen --no-dev && useradd --create-home --uid 10001 app && mkdir -p /app/var /app/data && chown -R app /app/var /app/data
USER app
ENV PATH=/opt/venv/bin:$PATH \
    STORAGE_DIR=/app/var/storage \
    LEDGER_FLOOR_PATH=/app/var/llm_ledger_floor.jsonl
EXPOSE 8101
CMD ["sh", "-c", "tender-intel migrate && uvicorn tender_intelligence.api:app --host 0.0.0.0 --port 8101"]
