-- PostgreSQL + PostGIS schema — the target store for phase 2 ETL.
--
-- Design: JSONL stays the raw, re-runnable log; this database is the *queryable* store that
-- load_to_db.py unrolls those payloads into, as typed columns. detect_arrivals and
-- build_features read from here (or straight from the JSONL).
--
-- src_date on each row = the day of the source file, which makes loading idempotent (see
-- load_to_db.py: a reload deletes that day's rows first, then writes them again).

CREATE EXTENSION IF NOT EXISTS postgis;

-- 1) The stop dimension. Source: collector/tracked_stops.json.
--    geom — a PostGIS point (geography, WGS84) — for distance and map queries.
CREATE TABLE IF NOT EXISTS stop (
    id           text PRIMARY KEY,
    name         text,
    lat          double precision,
    lon          double precision,
    routes       text[],
    geom         geography(Point, 4326)
);

-- 2) Arrival-time snapshots — one element of the payload (one upcoming bus in one poll).
--    This is the raw source of the ML training data.
CREATE TABLE IF NOT EXISTS arrival_snapshot (
    id           bigserial PRIMARY KEY,
    ts           timestamptz NOT NULL,
    src_date     date        NOT NULL,
    stop_id      text        NOT NULL,
    route        text        NOT NULL,   -- shortName
    headsign     text,
    pattern      text        NOT NULL,   -- patternSuffix (direction), "" when absent
    vehicle_mode text,
    realtime     boolean     NOT NULL,
    rt_min       integer,                -- realtimeArrivalMinutes (the operator's prediction)
    sched_min    integer                 -- scheduledArrivalMinutes (the timetable)
);
-- Lane scan (stop, route, pattern ordered by time) — the main query behind arrival detection.
CREATE INDEX IF NOT EXISTS ix_snap_lane ON arrival_snapshot (stop_id, route, pattern, ts);
CREATE INDEX IF NOT EXISTS ix_snap_date ON arrival_snapshot (src_date);

-- 3) Vehicle positions — the locations endpoint payload, unrolled. geom is a PostGIS point.
CREATE TABLE IF NOT EXISTS vehicle_position (
    id           bigserial PRIMARY KEY,
    ts           timestamptz NOT NULL,
    src_date     date        NOT NULL,
    route_id     text        NOT NULL,
    forward      boolean,
    vehicle_id   text,
    lat          double precision,
    lon          double precision,
    heading      double precision,
    next_stop_id text,
    geom         geography(Point, 4326)
);
CREATE INDEX IF NOT EXISTS ix_pos_route ON vehicle_position (route_id, ts);

-- 4) Detected arrivals — the output of detect_arrivals.py (source/audit trail for ML labels).
CREATE TABLE IF NOT EXISTS arrival_event (
    id               bigserial PRIMARY KEY,
    stop_id          text NOT NULL,
    route            text NOT NULL,
    pattern          text NOT NULL,
    headsign         text,
    arrival_ts       timestamptz NOT NULL,
    delay_min        integer,
    n_readings       integer,
    min_remaining_min integer,
    first_seen_min   integer,
    first_seen_ts    timestamptz
);
CREATE INDEX IF NOT EXISTS ix_event_lane ON arrival_event (stop_id, route, pattern, arrival_ts);
