# ingest — Kafka -> PostgreSQL consumer (phase 2)

The collector publishes snapshots to Kafka topics (`ttc.arrivals`, `ttc.positions`)
*alongside* the JSONL. This consumer reads them and writes to Postgres (append-only),
using the same unrolling logic from `services/processing/db.py` as the batch loader.

```
collector ──┬─▶ JSONL (durable raw log)
            └─▶ Kafka topic ──▶ ingest consumer ──▶ PostgreSQL
```

## Design choices
- **JSONL stays the durable source**; Kafka is only a streaming transport. The database can
  be rebuilt from the JSONL at any time (the batch `load_to_db.py`).
- **At-least-once**: the DB batch is written first, then the offset is committed. On a crash
  the last batch repeats — acceptable for an append-only analytical table.
- **Opt-in**: the collector writes to Kafka only when `KAFKA_BOOTSTRAP` is set. The systemd
  collector on atlas runs without that variable, so it stays JSONL-only, exactly as before.
- **Batch/time flush**: `INGEST_BATCH` (default 500) or `INGEST_FLUSH_SECONDS` (default 5).

## Running

```bash
# with compose (recommended) — kafka + collector + ingest + postgres together:
docker compose up --build

# or on its own, from the host (Kafka in compose, reachable at localhost:29092):
python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
KAFKA_BOOTSTRAP=localhost:29092 POSTGRES_HOST=localhost python consumer.py
```

env: `KAFKA_BOOTSTRAP`, `KAFKA_TOPIC_ARRIVALS`, `KAFKA_TOPIC_POSITIONS`, `KAFKA_GROUP`,
`POSTGRES_*` / `DATABASE_URL`, `INGEST_BATCH`, `INGEST_FLUSH_SECONDS`.
