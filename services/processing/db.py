"""PostgreSQL/PostGIS helper layer — phase 2 ETL.

One place for: the connection, schema init, JSONL->Postgres loading and reading back.
detect_arrivals.py and build_features.py use `iter_db_arrivals` so they receive the same
normalised records they would from JSONL (one code path for both sources).

Connection from env: DATABASE_URL, or the individual POSTGRES_* vars (defaults match compose).
"""
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

import psycopg2
from psycopg2.extras import execute_values

from jsonl_io import iter_records

SCHEMA_FILE = Path(__file__).resolve().parent / "schema.sql"
BATCH = 5000  # execute_values batch — a RAM/speed balance on an 8GB node.


def dsn() -> str:
    """Connection string — DATABASE_URL if set, else built from the POSTGRES_* vars."""
    url = os.getenv("DATABASE_URL")
    if url:
        return url
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    db = os.getenv("POSTGRES_DB", "ttc")
    user = os.getenv("POSTGRES_USER", "ttc")
    pw = os.getenv("POSTGRES_PASSWORD", "ttc")
    return f"host={host} port={port} dbname={db} user={user} password={pw}"


def connect():
    return psycopg2.connect(dsn())


def init_schema(conn) -> None:
    """Run schema.sql (idempotent — IF NOT EXISTS)."""
    with conn.cursor() as cur:
        cur.execute(SCHEMA_FILE.read_text(encoding="utf-8"))
    conn.commit()


# ---------- loading (JSONL -> Postgres) ----------

def upsert_stops(conn, stops: List[Dict[str, Any]]) -> int:
    """Stops from tracked_stops.json -> the stop table (with geom). Idempotent (ON CONFLICT)."""
    rows = [(s["id"], s.get("name"), s.get("lat"), s.get("lon"), s.get("routes", []),
             s.get("lon"), s.get("lat")) for s in stops]
    with conn.cursor() as cur:
        execute_values(cur, """
            INSERT INTO stop (id, name, lat, lon, routes, geom)
            VALUES %s
            ON CONFLICT (id) DO UPDATE SET
              name = EXCLUDED.name, lat = EXCLUDED.lat, lon = EXCLUDED.lon,
              routes = EXCLUDED.routes, geom = EXCLUDED.geom
        """, rows, template="(%s,%s,%s,%s,%s, ST_SetSRID(ST_MakePoint(%s,%s),4326)::geography)")
    conn.commit()
    return len(rows)


def _src_date(path: Path) -> str:
    return path.stem  # the file is YYYY-MM-DD.jsonl


# One collector record (a JSONL line or a Kafka message) -> a list of table rows.
# src_date comes from ts (ts[:10]); the collector also splits files by UTC day, so they match.
# These functions are used by both the batch loader (below) and the Kafka consumer (services/ingest).

def arrival_rows_from_record(rec: Dict[str, Any]) -> List[Tuple]:
    ts, stop_id = rec["ts"], rec["stop_id"]
    src = ts[:10]
    return [(
        ts, src, stop_id, a["shortName"], a.get("headsign"),
        a.get("patternSuffix") or "", a.get("vehicleMode"),
        bool(a.get("realtime")), a.get("realtimeArrivalMinutes"),
        a.get("scheduledArrivalMinutes"),
    ) for a in rec["payload"]]


def position_rows_from_record(rec: Dict[str, Any]) -> List[Tuple]:
    ts, route_id, forward = rec["ts"], rec["route_id"], rec.get("forward")
    src = ts[:10]
    out = []
    for v in rec["payload"]:
        lon, lat = v.get("lon"), v.get("lat")
        out.append((ts, src, route_id, forward, v.get("vehicleId"),
                    lat, lon, v.get("heading"), v.get("nextStopId"), lon, lat))
    return out


def load_arrivals_jsonl(conn, path: Path) -> int:
    """One arrival-times JSONL file -> arrival_snapshot. Idempotent for that day."""
    src = _src_date(path)
    rows: List[Tuple] = []
    inserted = 0
    with conn.cursor() as cur:
        cur.execute("DELETE FROM arrival_snapshot WHERE src_date = %s", (src,))
        for rec in iter_records([path], label="arrival-times"):
            rows.extend(arrival_rows_from_record(rec))
            if len(rows) >= BATCH:
                inserted += _flush_arrivals(cur, rows); rows.clear()
        if rows:
            inserted += _flush_arrivals(cur, rows)
    conn.commit()
    return inserted


def _flush_arrivals(cur, rows) -> int:
    execute_values(cur, """
        INSERT INTO arrival_snapshot
          (ts, src_date, stop_id, route, headsign, pattern, vehicle_mode, realtime, rt_min, sched_min)
        VALUES %s
    """, rows)
    return len(rows)


def load_positions_jsonl(conn, path: Path) -> int:
    """One positions JSONL file -> vehicle_position (with geom). Idempotent for that day."""
    src = _src_date(path)
    rows: List[Tuple] = []
    inserted = 0
    with conn.cursor() as cur:
        cur.execute("DELETE FROM vehicle_position WHERE src_date = %s", (src,))
        for rec in iter_records([path], label="positions"):
            rows.extend(position_rows_from_record(rec))
            if len(rows) >= BATCH:
                inserted += _flush_positions(cur, rows); rows.clear()
        if rows:
            inserted += _flush_positions(cur, rows)
    conn.commit()
    return inserted


def insert_arrival_rows(conn, rows: List[Tuple]) -> int:
    """Append-only insert (for the streaming consumer — no per-day delete)."""
    if not rows:
        return 0
    with conn.cursor() as cur:
        _flush_arrivals(cur, rows)
    conn.commit()
    return len(rows)


def insert_position_rows(conn, rows: List[Tuple]) -> int:
    if not rows:
        return 0
    with conn.cursor() as cur:
        _flush_positions(cur, rows)
    conn.commit()
    return len(rows)


def _flush_positions(cur, rows) -> int:
    execute_values(cur, """
        INSERT INTO vehicle_position
          (ts, src_date, route_id, forward, vehicle_id, lat, lon, heading, next_stop_id, geom)
        VALUES %s
    """, rows, template="(%s,%s,%s,%s,%s,%s,%s,%s,%s, ST_SetSRID(ST_MakePoint(%s,%s),4326)::geography)")
    return len(rows)


# ---------- reading (Postgres -> normalised records) ----------

def iter_db_arrivals(conn, only_realtime: bool = True) -> Iterator[Dict[str, Any]]:
    """Read arrival_snapshot as normalised records — the same shape the JSONL reader in
    detect_arrivals.py produces. A server-side cursor, so a million rows do not eat RAM.
    """
    sql = ("SELECT ts, stop_id, route, pattern, headsign, rt_min, sched_min "
           "FROM arrival_snapshot")
    if only_realtime:
        sql += " WHERE realtime = true"
    with conn.cursor(name="snap_stream") as cur:  # named = server-side, streamed
        cur.itersize = 50_000
        cur.execute(sql)
        for ts, stop_id, route, pattern, headsign, rt_min, sched_min in cur:
            yield {
                "ts": ts, "stop_id": stop_id, "route": route,
                "pattern": pattern or "", "headsign": headsign or "",
                "rt_min": rt_min, "sched_min": sched_min,
            }


# ---------- writing (the output of detect_arrivals) ----------

def write_arrival_events(conn, events: Iterable[Dict[str, Any]], replace: bool = True) -> int:
    rows = [(e["stop_id"], e["route"], e["pattern"], e.get("headsign"),
             e["arrival_ts"], e.get("delay_min"), e.get("n_readings"),
             e.get("min_remaining_min"), e.get("first_seen_min"), e.get("first_seen_ts"))
            for e in events]
    with conn.cursor() as cur:
        if replace:
            cur.execute("TRUNCATE arrival_event")
        for i in range(0, len(rows), BATCH):
            execute_values(cur, """
                INSERT INTO arrival_event
                  (stop_id, route, pattern, headsign, arrival_ts, delay_min,
                   n_readings, min_remaining_min, first_seen_min, first_seen_ts)
                VALUES %s
            """, rows[i:i + BATCH])
    conn.commit()
    return len(rows)
