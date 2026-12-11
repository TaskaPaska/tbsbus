# Kafka -> Postgres consumer. db.py comes from services/processing — both directories are
# copied together (context = repo root, as for api). A slim base, for RAM-limited nodes.
FROM python:3.12-slim

WORKDIR /app

COPY services/ingest/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# db.py + schema.sql from processing into /app (next to the consumer); the dev ../processing
# sys.path fallback is harmless in the container — `import db` still resolves from /app.
COPY services/processing/db.py services/processing/schema.sql /app/
COPY services/ingest/ /app/

CMD ["python", "consumer.py"]
