FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    GEOGRID_DB_PATH=/app/var/geogrid_hub.sqlite3 \
    GEOGRID_LEDGER_PATH=/app/var/rewrite_ledger.json

COPY pyproject.toml requirements.txt ./
COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY tests ./tests

RUN mkdir -p /app/var

EXPOSE 8000

CMD ["python3", "-m", "geotextile_spec_query.cli", "serve", "--host", "0.0.0.0", "--port", "8000"]
