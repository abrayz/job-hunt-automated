FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Match default Ubuntu VM user UID/GID (1000) for clean ./data SQLite WAL permissions
RUN groupadd -g 1000 appuser && useradd -u 1000 -g 1000 -m -s /bin/sh appuser

COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir .

COPY config/ ./config/
COPY scripts/ ./scripts/

RUN mkdir -p /app/data && chown -R appuser:appuser /app

USER appuser

CMD ["python", "scripts/run_api_server.py", "--db", "data/job_hunt.db", "--host", "127.0.0.1", "--port", "8787"]
