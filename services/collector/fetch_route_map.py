"""Generate the route_id -> shortName mapping (route_map.json).

positions.jsonl records a route_id (e.g. "R101593") but not the route number (shortName,
e.g. "388") that build_features.py uses as its lane key. tracked_stops.json does not store
that pairing — only two separately sorted lists, route_ids and routes, with no guarantee
they line up. This script is cheap: one call to /routes, rather than route_stops for every
route and direction the way select_stops.py does, so it needs no regeneration of
tracked_stops.json and no change to the selected stops.

Usage:
    cd services/collector && python fetch_route_map.py
"""
import json

import config
from select_stops import bare_id
from ttc_client import TTCClient

ROUTE_MAP_FILE = config.COLLECTOR_DIR / "route_map.json"


def main() -> None:
    client = TTCClient.from_env()
    routes = client.routes(modes="BUS")
    route_map = {bare_id(r.get("id")): r.get("shortName") or r.get("name") for r in routes}
    ROUTE_MAP_FILE.write_text(json.dumps(route_map, ensure_ascii=False, indent=2))
    print(f"Wrote {len(route_map)} route_id -> shortName pairs -> {ROUTE_MAP_FILE}")


if __name__ == "__main__":
    main()
