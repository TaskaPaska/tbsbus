"""Training-data preparation — phase 2 (feature engineering).

Turns raw snapshots into ML training rows. It reuses the same lane/approach logic as
detect_arrivals.py: for each approach we know the true arrival time (arrival_ts), so every
reading in that approach becomes one training row:

    features = (realtimeArrivalMinutes, scheduledArrivalMinutes, hour, day of week, route, stop)
    label    = true minutes remaining until arrival = arrival_ts - reading_ts

Both baselines are also kept as plain columns: `rt_min` (the operator's own prediction) and
`sched_min` (the timetable). The model must beat both on MAE (target < 3 min).

Usage:
    python build_features.py data/raw/arrival-times/*.jsonl -o data/processed/training.csv
"""
import argparse
import csv
import sys
from datetime import timedelta
from pathlib import Path

from detect_arrivals import read_lanes, iter_approaches, lanes_from_arrivals
from positions_features import load_positions_index, load_route_map, load_stop_coords, vehicle_features

# Georgia is permanently UTC+4 (no DST); hour/day-of-week features want local time.
TBILISI_UTC_OFFSET_H = 4
# Readings further out than this are dropped — a distant prediction is noise and teaches little.
MAX_LABEL_MIN = 60
# rt_min is whole minutes while polling is every 30s, so the difference between neighbouring
# readings is almost always 0 (quantisation noise). For the trend we compare across a ~2 min
# window instead, to catch real acceleration/slowdown/congestion rather than API rounding.
TREND_WINDOW_S = 120


def build_from_lanes(lanes, positions_idx=None, stop_coords=None, route_map=None):
    """positions_idx/stop_coords are optional (phase-1 zero setup). With neither passed, the
    veh_* columns come out empty (NaN) and the model simply handles them by imputation or
    native NaN support. route_map (route_id -> shortName) is more optional still: without it,
    candidates are not filtered by route (see the note in positions_features.py).
    """
    rows = []
    for (stop_id, route, pattern), lane in lanes.items():
        stop_coord = stop_coords.get(stop_id) if stop_coords else None
        for approach, arrival_ts in iter_approaches(lane["readings"]):
            # The trend is computed over the full countdown sequence regardless of whether the
            # final reading passes the filter — otherwise the trend "jumps" across dropped points.
            prev_ts, prev_rt = None, None
            history = []          # [(ts, rt_min), ...] for this approach up to this moment
            last_change_ts = None  # when rt_min last changed
            for ts, rt_min, sched_min in approach:
                dt_since_prev_s = None
                rt_delta_min = None
                if prev_ts is not None:
                    dt_since_prev_s = (ts - prev_ts).total_seconds()
                    rt_delta_min = rt_min - prev_rt
                    if rt_min != prev_rt:
                        last_change_ts = ts
                if last_change_ts is None:
                    last_change_ts = ts
                stall_s = (ts - last_change_ts).total_seconds()

                # The closest reading from ~2 min ago (a windowed rate reflects real
                # acceleration/congestion instead of quantisation noise between 30s steps).
                rt_rate = None
                ref = None
                for h_ts, h_rt in history:
                    if (ts - h_ts).total_seconds() >= TREND_WINDOW_S:
                        ref = (h_ts, h_rt)
                    else:
                        break
                if ref is not None:
                    ref_ts, ref_rt = ref
                    span_s = (ts - ref_ts).total_seconds()
                    if span_s > 0:
                        # >1 = countdown falling faster than real time (speeding up), <1 = slow/stalled (congestion).
                        rt_rate = (ref_rt - rt_min) / (span_s / 60.0)
                history.append((ts, rt_min))
                prev_ts, prev_rt = ts, rt_min

                label_min = (arrival_ts - ts).total_seconds() / 60.0
                if label_min < 0 or label_min > MAX_LABEL_MIN:
                    continue  # a reading after arrival, or too far out
                local = ts + timedelta(hours=TBILISI_UTC_OFFSET_H)
                veh_dist_m = veh_pos_age_s = None
                veh_candidates = 0
                if positions_idx is not None:
                    veh_dist_m, veh_pos_age_s, veh_candidates = vehicle_features(
                        positions_idx, stop_coord, stop_id, ts, route, route_map)
                rows.append({
                    "stop_id": stop_id,
                    "route": route,
                    "pattern": pattern,
                    "ts": ts.isoformat(),       # for splitting train/test by time
                    "hour": local.hour,
                    "dow": local.weekday(),     # 0 = Monday
                    "rt_min": rt_min,           # baseline 1: the operator's prediction
                    "sched_min": sched_min,     # baseline 2: the timetable
                    "dt_since_prev_s": dt_since_prev_s,
                    "rt_delta_min": rt_delta_min,
                    "rt_rate": rt_rate,
                    "stall_s": stall_s,
                    "veh_dist_m": veh_dist_m,
                    "veh_pos_age_s": veh_pos_age_s,
                    "veh_candidates": veh_candidates,
                    "label_min": round(label_min, 2),
                })
    rows.sort(key=lambda r: r["ts"])
    return rows


def build(paths, positions_idx=None, stop_coords=None, route_map=None):
    """Training rows from JSONL (backward-compatible wrapper)."""
    return build_from_lanes(read_lanes(paths), positions_idx, stop_coords, route_map)


def main():
    ap = argparse.ArgumentParser(description="Build ML training rows from raw arrival-times snapshots.")
    ap.add_argument("inputs", nargs="*", type=Path, help="raw arrival-times .jsonl file(s) (--source jsonl)")
    ap.add_argument("--source", choices=["jsonl", "db"], default="jsonl",
                    help="where to read snapshots from (default: jsonl)")
    ap.add_argument("-o", "--output", type=Path, required=True, help="training CSV output path")
    ap.add_argument("--positions", nargs="*", type=Path, default=[],
                    help="raw/positions/*.jsonl — when given, adds veh_dist_m/veh_pos_age_s/"
                         "veh_candidates (requires --stops too)")
    ap.add_argument("--stops", type=Path,
                    help="tracked_stops.json (or all_stops.json) — stop lat/lon for the --positions join")
    ap.add_argument("--route-map", type=Path,
                    help="route_map.json (from fetch_route_map.py) — route_id -> shortName, to filter "
                         "position candidates by route (optional)")
    args = ap.parse_args()

    if bool(args.positions) != bool(args.stops):
        ap.error("--positions and --stops are used together (both or neither)")
    positions_idx = load_positions_index(args.positions) if args.positions else None
    stop_coords = load_stop_coords(args.stops) if args.stops else None
    route_map = load_route_map(args.route_map) if args.route_map else None

    if args.source == "db":
        import db
        rows = build_from_lanes(lanes_from_arrivals(db.iter_db_arrivals(db.connect())),
                                 positions_idx, stop_coords, route_map)
    else:
        if not args.inputs:
            ap.error("--source jsonl requires at least one input file")
        rows = build(args.inputs, positions_idx, stop_coords, route_map)
    if not rows:
        sys.exit("No training rows produced.")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    # A short summary plus the baseline MAEs, so the benchmark is visible immediately.
    n = len(rows)
    mae_rt = sum(abs(r["rt_min"] - r["label_min"]) for r in rows) / n
    sched = [r for r in rows if r["sched_min"] is not None]
    mae_sched = sum(abs(r["sched_min"] - r["label_min"]) for r in sched) / len(sched) if sched else None
    print(f"Wrote {n} training rows -> {args.output}", file=sys.stderr)
    print(f"Baseline MAE (operator realtime): {mae_rt:.2f} min", file=sys.stderr)
    if mae_sched is not None:
        print(f"Baseline MAE (schedule):          {mae_sched:.2f} min", file=sys.stderr)


if __name__ == "__main__":
    main()
