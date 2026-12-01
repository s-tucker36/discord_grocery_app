# One image for both services (SPEC.md §7):
#   bot: python -m grocery_sync.bot
#   api: uvicorn grocery_sync.api:app --host 0.0.0.0 --port 8000
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app \
    DATABASE_PATH=/data/grocery.db

WORKDIR /app

# Install the pinned runtime dependencies from pyproject.toml (the one place
# they're listed). The package itself runs from /app rather than being
# pip-installed, because the API serves web/ from next to grocery_sync/.
COPY pyproject.toml ./
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" \
        > /tmp/requirements.txt \
    && pip install -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# Non-root user. /data is created and owned by it, so a fresh named volume
# mounted there inherits that ownership.
RUN useradd --system --uid 10001 --create-home --home-dir /home/app app \
    && mkdir -p /data \
    && chown app:app /data

COPY grocery_sync/ ./grocery_sync/
COPY web/ ./web/

USER app
VOLUME ["/data"]
EXPOSE 8000

CMD ["uvicorn", "grocery_sync.api:app", "--host", "0.0.0.0", "--port", "8000"]
