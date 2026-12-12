"""Daily snapshot of each route's *official* shape -> data/raw/route-shape/YYYY-MM-DD.jsonl.

Why: when a road closes (roadworks, an accident) and a bus is rerouted, the timetable bolted
to the stop stays as it was and no app anywhere says the route changed. Catching that needs
*history*: today's official shape cannot tell us whether it changed; two days compared can.

This script only *collects* that history. Change detection lives in its own module later.
The cost is negligible: 277 BUS routes x 2 directions x 2 endpoints is ~1100 requests once a
day, around 1-2 MB/day: against the ~345 MB/day the collector already writes.

The script is also the *experiment* itself: we do not yet know whether TTC updates
polyline/stops at all when a route changes. If it does, diffing snapshots is a cheap and
direct signal. If it does not, this route is a dead end and only GPS deviation is left.
`--diff` is what answers that question.

Usage:
    python snapshot_routes.py            # take a snapshot (run daily from a timer)
    python snapshot_routes.py --diff     # compare the two most recent snapshots
"""
import argparse
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import config
from select_stops import bare_id
from ttc_client import TTCClient

SHAPE_DIR = Path(config.DATA_DIR) / "route-shape"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(value: Any) -> Optional[str]:
    """Short fingerprint of a shape: diffing compares these, not whole payloads."""
    if value is None:
        return None
    blob = json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha1(blob).hexdigest()[:16]


def _try(fn, *args, **kwargs) -> Tuple[Any, Optional[str]]:
    """(result, error). A 500 is normal here: many routes have no reverse direction."""
    try:
        return fn(*args, **kwargs), None
    except Exception as e:  # noqa: BLE001 (any failure belongs in the record, not in a traceback)
        return None, str(e)[:200]


def snapshot_route(client: TTCClient, route: Dict[str, Any], forward: bool) -> Dict[str, Any]:
    """One (route, direction): the ordered stop sequence plus the path geometry."""
    rid = bare_id(route.get("id"))

    stops_payload, stops_err = _try(client.route_stops, rid, forward=forward)
    stop_ids = [bare_id(s.get("id")) for s in stops_payload] if stops_payload else None

    poly_payload, poly_err = _try(client.bus_polyline, rid, forward=forward)
    encoded = poly_payload.get("encodedValue") if isinstance(poly_payload, dict) else None

    return {
        "ts": utc_now_iso(),
        "endpoint": "route-shape",
        "route_id": rid,
        "short_name": route.get("shortName"),
        "long_name": route.get("longName"),
        "forward": forward,
        # Stop order only; names are not stored (all_stops.json has them) to keep the file small.
        "stop_ids": stop_ids,
        "stop_count": len(stop_ids) if stop_ids is not None else None,
        "stops_sha": _sha(stop_ids),
        "stops_error": stops_err,
        # The polyline is kept encoded. Decoding is for measuring distances later, not here.
        "polyline": encoded,
        "polyline_len": len(encoded) if encoded else None,
        "polyline_sha": _sha(encoded),
        "polyline_error": poly_err,
    }


def take_snapshot(client: TTCClient) -> Path:
    routes = client.routes(modes="BUS")
    SHAPE_DIR.mkdir(parents=True, exist_ok=True)
    out = SHAPE_DIR / f"{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.jsonl"

    ok_stops = ok_poly = 0
    # Append rather than overwrite: running twice in a day is not an error, just more history.
    with out.open("a", encoding="utf-8") as fh:
        for route in routes:
            for forward in (True, False):
                rec = snapshot_route(client, route, forward)
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                ok_stops += rec["stop_ids"] is not None
                ok_poly += rec["polyline"] is not None
                time.sleep(config.INTER_REQUEST_DELAY)
        fh.flush()

    pairs = len(routes) * 2
    print(f"{len(routes)} BUS routes, {pairs} (route, direction) pairs -> {out}")
    print(f"  stop sequences: {ok_stops}/{pairs}   polylines: {ok_poly}/{pairs}")
    return out


# --- comparing the two most recent snapshots -------------------------------------------

def _load(path: Path) -> Dict[Tuple[str, bool], Dict[str, Any]]:
    """The *last* record per (route, forward) in a file, so a twice-in-a-day run still works."""
    by_key: Dict[Tuple[str, bool], Dict[str, Any]] = {}
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue  # a torn line (power cut, say) must not take the whole comparison down
            by_key[(rec["route_id"], rec["forward"])] = rec
    return by_key


def _stop_delta(old: List[str], new: List[str], names: Dict[str, str]) -> str:
    """What changed in the stop set; a pure reordering is called out separately."""
    gone, added = set(old) - set(new), set(new) - set(old)
    parts = []
    if gone:
        parts.append("-" + ", ".join(names.get(s, s) for s in sorted(gone)))
    if added:
        parts.append("+" + ", ".join(names.get(s, s) for s in sorted(added)))
    if not parts:
        parts.append(f"same {len(new)} stops, reordered")
    return "; ".join(parts)


def diff_latest() -> int:
    files = sorted(SHAPE_DIR.glob("*.jsonl"))
    if len(files) < 2:
        have = ", ".join(f.stem for f in files) or "none"
        print(f"Need two snapshots to compare; have: {have}.")
        print("The experiment answers itself once a second day exists, wait for the timer.")
        return 0

    prev_path, curr_path = files[-2], files[-1]
    prev, curr = _load(prev_path), _load(curr_path)

    names: Dict[str, str] = {}
    if config.ALL_STOPS_FILE.exists():
        raw = json.loads(config.ALL_STOPS_FILE.read_text(encoding="utf-8")).get("stops", [])
        names = {s["id"]: s["name"] for s in raw}

    print(f"Comparing {prev_path.stem} -> {curr_path.stem}")
    changed = 0          # a route whose published shape really moved
    availability = 0     # an endpoint that started or stopped answering
    roster = 0           # a route that entered or left the route list

    for key in sorted(prev.keys() | curr.keys()):
        rid, forward = key
        o, n = prev.get(key), curr.get(key)
        if o is None or n is None:
            print(f"  route {rid} fwd={forward}: {'added to' if o is None else 'removed from'} the route list")
            roster += 1
            continue

        label = f"  route {n.get('short_name') or rid} ({rid}) fwd={forward}"

        # About 140 of the 554 pairs answer 500 every day (directions that do not exist),
        # and one flipped to answering on 2026-12-12 after two days of errors. That is the
        # endpoint becoming available, not the route moving, and reporting it as a reroute
        # would make the alert cry wolf. A change is only a change between two real shapes.
        had, has = o["stops_sha"] is not None, n["stops_sha"] is not None
        if had != has:
            direction = "now answers" if has else "stopped answering"
            detail = n.get("stops_error") or o.get("stops_error") or ""
            print(f"{label}: endpoint {direction} (no shape to compare) {detail[:60]}".rstrip())
            availability += 1
            continue
        if not (had and has):
            continue  # erroring on both days: nothing to say

        if o["stops_sha"] != n["stops_sha"]:
            print(f"{label}: STOPS CHANGED -> {_stop_delta(o['stop_ids'], n['stop_ids'], names)}")
            changed += 1
        if o["polyline_sha"] != n["polyline_sha"]:
            print(f"{label}: GEOMETRY CHANGED -> encoded length {o['polyline_len']} -> {n['polyline_len']}")
            changed += 1

    notes = []
    if availability:
        notes.append(f"{availability} endpoint availability flip(s)")
    if roster:
        notes.append(f"{roster} route(s) added to or removed from the list")
    if notes:
        print("  (" + "; ".join(notes) + ": not route changes)")

    if not changed:
        print("  no route changes. (Either TTC published nothing, or TTC never updates these, "
              "only a reroute you can confirm on the ground settles which.)")
    else:
        print(f"  {changed} route change(s) between two shapes that both exist: a real signal.")
    return changed


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--diff", action="store_true", help="compare the two most recent snapshots instead of taking one")
    args = ap.parse_args()

    if args.diff:
        diff_latest()
        return
    take_snapshot(TTCClient.from_env())


if __name__ == "__main__":
    main()
