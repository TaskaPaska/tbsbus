"""Every bus stop in the city -> all_stops.json.

Unlike select_stops.py (which picks the ~30 busiest stops for training), no route-density
scan is needed here: one `stops()` call returns the whole city. The frontend's "near me"
lookup needs this file — nearest-stop search across the full city, not just the subset in
tracked_stops.json.

Run once, and occasionally again (stops change rarely).
"""
import json
from typing import Any, Dict

import config
from ttc_client import TTCClient


def bare_id(raw: Any) -> str:
    """Stop ids arrive as '1:123'; strip the '1:' prefix."""
    s = str(raw)
    return s.split(":", 1)[1] if ":" in s else s


def main() -> None:
    client = TTCClient.from_env()

    all_stops = client.stops()
    bus_stops: list[Dict[str, Any]] = [
        {
            "id": bare_id(s.get("id")),
            "name": s.get("name"),
            "lat": s.get("lat"),
            "lon": s.get("lon"),
        }
        for s in all_stops
        if s.get("vehicleMode") == "BUS"
    ]

    out = {"stops": bus_stops}
    config.ALL_STOPS_FILE.write_text(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"Wrote {len(bus_stops)} BUS stops -> {config.ALL_STOPS_FILE}")


if __name__ == "__main__":
    main()
