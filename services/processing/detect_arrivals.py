"""Arrival detection — phase 2 ETL.

The collector fetches arrival times for every stop every 30 seconds. Each snapshot reports
the *minimum* remaining minutes for each upcoming bus, so ``realtimeArrivalMinutes`` acts as
a countdown. When a bus reaches the stop the countdown runs down to 0 and the bus then
disappears from later snapshots.

    09:00  route 305  pat 0:01  rt=4
    09:01  route 305  pat 0:01  rt=3
    09:02  route 305  pat 0:01  rt=1
    09:03  route 305  pat 0:01  rt=0
    09:04  (gone)                        <- the bus arrived at roughly 09:03-09:04.

We watch each countdown, and when a bus reaches the stop — the figure having fallen to 0 —
we record an "arrival".
"""
import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from jsonl_io import iter_records

# If the countdown jumps up by 3+ minutes, this is a different bus and a new count.
RESET_JUMP_MIN = 3
# If 3+ minutes pass between readings on one route, the bus has left the stop and this is a new count.
MAX_GAP_SECONDS = 180
# If the bus has not arrived within 2 minutes, treat it as never having come and record no arrival.
ARRIVAL_MAX_REMAINING_MIN = 2
# If the countdown falls faster than elapsed time allows (physically impossible, e.g. 24->0 in
# one step), that is another bus or an API glitch — end the current approach.
MAX_DROP_TOLERANCE_MIN = 2
# A real arrival needs at least two readings; a lone 0 is usually an API glitch.
MIN_READINGS_FOR_ARRIVAL = 2

Reading = Tuple[datetime, int, Optional[int]]  # (timestamp, realtime_minutes, scheduled_minutes)


def parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def iter_jsonl_arrivals(paths: Iterable[Path]) -> Iterable[Dict[str, Any]]:
    """Stream raw JSONL as normalised realtime records.

    One record = one upcoming bus in one poll. Returns the same shape as db.iter_db_arrivals,
    so the lane-building logic stays identical for both sources.
    """
    for rec in iter_records(paths, label="arrival-times"):
        stop_id = rec["stop_id"]
        ts = parse_ts(rec["ts"])
        for a in rec["payload"]:
            if not a.get("realtime"):
                continue  # realtime arrivals only, not schedule-only entries
            yield {
                "ts": ts, "stop_id": stop_id, "route": a["shortName"],
                "pattern": a.get("patternSuffix") or "", "headsign": a.get("headsign", ""),
                "rt_min": a["realtimeArrivalMinutes"],
                "sched_min": a.get("scheduledArrivalMinutes"),
            }


def lanes_from_arrivals(records: Iterable[Dict[str, Any]]) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
    """Group normalised records into lanes, keyed by (stop_id, route, pattern).

    A lane is one stop + route + direction (patternSuffix): route x heading y at stop z is
    lane (z, x, y). Lanes are independent of each other. The source (JSONL or DB) no longer
    matters here — iter_approaches sorts by time itself.
    """
    lanes: Dict[Tuple[str, str, str], Dict[str, Any]] = defaultdict(
        lambda: {"headsign": "", "readings": []}
    )
    for r in records:
        key = (r["stop_id"], r["route"], r["pattern"])
        lane = lanes[key]
        if r["headsign"]:
            lane["headsign"] = r["headsign"]
        lane["readings"].append((r["ts"], r["rt_min"], r["sched_min"]))
    return lanes


def read_lanes(paths: Iterable[Path]) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
    """Build lanes from JSONL (backward-compatible wrapper)."""
    return lanes_from_arrivals(iter_jsonl_arrivals(paths))


def iter_approaches(readings: List[Reading]):
    """Cut each lane's countdowns into separate approaches and return only valid arrivals,
    as (approach_readings, arrival_ts) pairs. Shared by arrival detection and feature
    engineering, so both cut the data the same way.
    """
    readings.sort(key=lambda r: r[0])

    def arrival_of(approach: List[Reading]) -> Optional[datetime]:
        if len(approach) < MIN_READINGS_FOR_ARRIVAL:
            return None  # a single reading — most likely a glitch.
        if min(r[1] for r in approach) > ARRIVAL_MAX_REMAINING_MIN:
            return None  # never got close to 0 — not counted as an arrival.
        last_ts, last_min, _ = approach[-1]
        return last_ts + timedelta(minutes=last_min)

    approach: List[Reading] = []
    prev: Optional[Reading] = None
    for r in readings:
        if prev is not None:
            ts, minutes, _ = r
            pts, pmin, _ = prev
            gap = (ts - pts).total_seconds()
            # Physically impossible drop: the countdown fell by more than the time elapsed.
            impossible_drop = (pmin - minutes) > gap / 60.0 + MAX_DROP_TOLERANCE_MIN
            if gap > MAX_GAP_SECONDS or minutes > pmin + RESET_JUMP_MIN or impossible_drop:
                arr = arrival_of(approach)
                if arr is not None:
                    yield approach, arr
                approach = []
        approach.append(r)
        prev = r
    arr = arrival_of(approach)
    if arr is not None:
        yield approach, arr


def segment_arrivals(readings: List[Reading]) -> List[Dict[str, Any]]:
    """Walk each lane's run of countdowns and emit arrival records."""
    arrivals: List[Dict[str, Any]] = []
    for approach, arrival_ts in iter_approaches(readings):
        _, _, last_sched = approach[-1]
        arrivals.append({
            "arrival_ts": arrival_ts.isoformat(),
            "delay_min": last_sched,
            "n_readings": len(approach),
            "min_remaining_min": min(r[1] for r in approach),
            "first_seen_min": approach[0][1],
            "first_seen_ts": approach[0][0].isoformat(),
        })
    return arrivals


def detect_from_lanes(lanes: Dict[Tuple[str, str, str], Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for (stop_id, short_name, pattern), lane in lanes.items():
        for ev in segment_arrivals(lane["readings"]):
            out.append({
                "stop_id": stop_id,
                "route": short_name,
                "pattern": pattern,
                "headsign": lane["headsign"],
                **ev,
            })
    out.sort(key=lambda e: (e["arrival_ts"], e["stop_id"]))
    return out


def detect(paths: List[Path]) -> List[Dict[str, Any]]:
    """Detect arrivals from JSONL (backward-compatible wrapper)."""
    return detect_from_lanes(read_lanes(paths))


def main() -> None:
    ap = argparse.ArgumentParser(description="Detect bus arrivals from raw arrival-times snapshots.")
    ap.add_argument("inputs", nargs="*", type=Path, help="raw arrival-times .jsonl file(s) (--source jsonl)")
    ap.add_argument("--source", choices=["jsonl", "db"], default="jsonl",
                    help="where to read snapshots from (default: jsonl)")
    ap.add_argument("-o", "--output", type=Path, help="write arrivals JSONL here (default: stdout summary only)")
    ap.add_argument("--to-db", action="store_true", help="write the result to the arrival_event table")
    args = ap.parse_args()

    if args.source == "db":
        import db
        conn = db.connect()
        arrivals = detect_from_lanes(lanes_from_arrivals(db.iter_db_arrivals(conn)))
    else:
        if not args.inputs:
            ap.error("--source jsonl requires at least one input file")
        arrivals = detect(args.inputs)

    if args.to_db:
        import db
        conn = db.connect() if args.source == "jsonl" else conn
        n = db.write_arrival_events(conn, arrivals)
        print(f"Wrote {n} arrival_event rows -> Postgres", file=sys.stderr)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", encoding="utf-8") as fh:
            for ev in arrivals:
                fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        print(f"Wrote {len(arrivals)} arrivals -> {args.output}", file=sys.stderr)

    by_route: Dict[str, int] = defaultdict(int)
    late = on_time = 0
    for ev in arrivals:
        by_route[ev["route"]] += 1
        d = ev["delay_min"]
        if d is not None:
            if d < -2:
                late += 1
            else:
                on_time += 1
    print(f"\nTotal arrivals detected: {len(arrivals)}", file=sys.stderr)
    print(f"Distinct routes: {len(by_route)}", file=sys.stderr)
    print(f"Late (>2min behind schedule): {late}   On-time/early: {on_time}", file=sys.stderr)
    top = sorted(by_route.items(), key=lambda kv: -kv[1])[:10]
    print("Busiest routes:", ", ".join(f"{r}({n})" for r, n in top), file=sys.stderr)

    if not args.output:
        for ev in arrivals[:20]:
            print(json.dumps(ev, ensure_ascii=False))


if __name__ == "__main__":
    main()
