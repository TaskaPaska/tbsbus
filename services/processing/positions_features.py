"""Vehicle GPS position join — for feature engineering.

collector.py already gathers live vehicle positions (poll_positions -> raw/positions/*.jsonl),
but build_features.py previously used only one scalar (rt_min) and never saw where the bus
actually was. This module joins positions to stops: each position record carries a
`nextStopId`, and when that matches our target stop_id the bus is heading straight for this
stop, so the real-world distance to it can be computed (haversine).

At busy stops (many routes through one stop) nextStopId alone does not narrow the candidates
enough — 8 to 13 buses on different routes may name the same stop as their next stop at once.
So when route_map is supplied (route_id -> shortName, from fetch_route_map.py), candidates are
filtered by route as well. Direction (`forward`) is not used in the filter: the relationship
between patternSuffix's direction digit and `forward` is unconfirmed, so a route-level match
is enough to remove most candidates, after which we match on the nearest time.

Measured result (2026-09-03, 8 days, 7.08M rows) — this feature does *not* yet work as
intended, and is therefore excluded from the default training contract (train.py's
EXPERIMENTAL_NUMERIC):

  * corr(veh_dist_m, label_min) = 0.016 — essentially zero.
  * The median veh_dist_m is ~165 m in every rt_min bucket: the same whether the bus is 2
    minutes away or 31.
  * Which implies an average speed of dist/label = 0.93 km/h (median) — physically absurd.

The cause is structural: `nextStopId == stop_id` only ever matches a bus whose *immediate*
next stop is ours — so always one stop away (~165 m, the mean spacing between stops). A bus
that will arrive in 12 minutes is "pointed at" some other stop and never enters this index at
all. So veh_dist_m ends up being this stop's spacing to its neighbour — a near-constant
per-stop value that the stop_id category already encodes.

Making this feature work would require following a specific vehicle (by vehicleId) along the
route geometry and measuring distance *along the route* rather than straight-line — separate
work, not a fix to this module.
"""
import bisect
import json
from collections import defaultdict
from datetime import datetime
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
from typing import Dict, Iterable, Optional, Tuple

from jsonl_io import iter_records

EARTH_R_M = 6_371_000.0
# Positions are usually collected every ~60s (POSITIONS_POLL_INTERVAL_SECONDS), so a match
# older than this is no longer trustworthy as a "current" position.
MAX_POS_AGE_S = 90


def _bare_id(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    return raw.split(":", 1)[1] if ":" in raw else raw


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1, lon1, lat2, lon2 = map(radians, (lat1, lon1, lat2, lon2))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return 2 * EARTH_R_M * asin(sqrt(a))


def load_stop_coords(path: Path) -> Dict[str, Tuple[float, float]]:
    """tracked_stops.json (or all_stops.json) -> {stop_id: (lat, lon)}."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out = {}
    for s in data.get("stops", []):
        if s.get("lat") is not None and s.get("lon") is not None:
            out[str(s["id"])] = (s["lat"], s["lon"])
    return out


# stop_id -> ([epoch_seconds, ...] sorted, [(epoch_seconds, lat, lon), ...] in the same order)
PositionsIndex = Dict[str, Tuple[list, list]]


def load_route_map(path: Path) -> Dict[str, str]:
    """Output of fetch_route_map.py -> {route_id: shortName}."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_positions_index(paths: Iterable[Path]) -> PositionsIndex:
    raw = defaultdict(list)
    for rec in iter_records(paths, label="positions"):
        epoch = datetime.fromisoformat(rec["ts"]).timestamp()
        route_id = rec.get("route_id")  # one poll = one route_id for every vehicle in the payload
        for v in rec.get("payload", []):
            sid = _bare_id(v.get("nextStopId"))
            lat, lon = v.get("lat"), v.get("lon")
            if sid is None or lat is None or lon is None:
                continue
            raw[sid].append((epoch, lat, lon, route_id))
    idx: PositionsIndex = {}
    for sid, entries in raw.items():
        entries.sort(key=lambda e: e[0])
        idx[sid] = ([e[0] for e in entries], entries)
    return idx


def vehicle_features(idx: PositionsIndex, stop_coord: Optional[Tuple[float, float]],
                      stop_id: str, ts: datetime, route_short: Optional[str] = None,
                      route_map: Optional[Dict[str, str]] = None
                      ) -> Tuple[Optional[float], Optional[float], int]:
    """(veh_dist_m, veh_pos_age_s, veh_candidates) for a given stop_id at time ts.

    veh_candidates = how many position records (before route filtering) fell inside the
    +/-MAX_POS_AGE_S window — an ambiguity indicator: the more there are, the less trustworthy
    a match is without route_map.
    """
    hit = idx.get(stop_id)
    if not hit or stop_coord is None:
        return None, None, 0
    times, entries = hit
    epoch = ts.timestamp()
    lo = bisect.bisect_left(times, epoch - MAX_POS_AGE_S)
    hi = bisect.bisect_right(times, epoch + MAX_POS_AGE_S)
    candidates = entries[lo:hi]
    n_candidates = len(candidates)
    if n_candidates == 0:
        return None, None, 0

    pool = candidates
    if route_short and route_map:
        filtered = [e for e in candidates if route_map.get(e[3]) == route_short]
        if filtered:  # if nothing matched (route_map incomplete), keep the whole pool as a fallback
            pool = filtered

    best = min(pool, key=lambda e: abs(e[0] - epoch))
    age = abs(best[0] - epoch)
    if age > MAX_POS_AGE_S:
        return None, None, n_candidates

    lat, lon = stop_coord
    dist_m = haversine_m(lat, lon, best[1], best[2])
    return round(dist_m, 1), round(age, 1), n_candidates
