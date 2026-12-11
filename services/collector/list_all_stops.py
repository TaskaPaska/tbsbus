"""Every bus stop in the city -> all_stops.json.

Unlike select_stops.py (which picks the ~30 busiest stops for training), no route-density
scan is needed here: one `stops()` call returns the whole city. The frontend's "near me"
lookup needs this file: nearest-stop search across the full city, not just the subset in
tracked_stops.json.

Names are stored in both languages. TTC already translates stop names itself, so asking for
locale=en returns "Vaso Godziashvili Park" where locale=ka returns "ვასო გოძიაშვილის ბაღი".
There is no translation table for us to build or keep up to date, just a second call. The
English pass is best-effort: if it fails, the file is still written with Georgian names only,
because an app with Georgian names beats an app with no stop list at all.

`code` is the public stop number shown on the sign at the stop itself, which is what you
would read out to someone. It usually equals the id, but it is TTC's own field, so it is
stored as given rather than assumed.

Run once, and occasionally again (stops change rarely).
"""
import json
from typing import Any, Dict, List

import config
from ttc_client import TTCClient


def bare_id(raw: Any) -> str:
    """Stop ids arrive as '1:123'; strip the '1:' prefix."""
    s = str(raw)
    return s.split(":", 1)[1] if ":" in s else s


def _bus_stops(client: TTCClient) -> List[Dict[str, Any]]:
    return [s for s in client.stops() if s.get("vehicleMode") == "BUS"]


def _english_names() -> Dict[str, str]:
    """{stop_id: English name}, or {} if the English pass fails for any reason."""
    try:
        return {bare_id(s.get("id")): s.get("name")
                for s in _bus_stops(TTCClient.from_env(locale="en"))}
    except Exception as e:  # noqa: BLE001 (a missing translation must not lose the stop list)
        print(f"  ! English names unavailable ({e}); writing Georgian names only")
        return {}


def main() -> None:
    stops = _bus_stops(TTCClient.from_env(locale="ka"))
    en = _english_names()

    bus_stops: List[Dict[str, Any]] = []
    for s in stops:
        sid = bare_id(s.get("id"))
        bus_stops.append({
            "id": sid,
            "code": s.get("code"),
            "name": s.get("name"),
            "name_en": en.get(sid),
            "lat": s.get("lat"),
            "lon": s.get("lon"),
        })

    config.ALL_STOPS_FILE.write_text(json.dumps({"stops": bus_stops}, ensure_ascii=False, indent=2))
    translated = sum(1 for s in bus_stops if s["name_en"])
    coded = sum(1 for s in bus_stops if s["code"])
    print(f"Wrote {len(bus_stops)} BUS stops -> {config.ALL_STOPS_FILE}")
    print(f"  English names: {translated}/{len(bus_stops)}   codes: {coded}/{len(bus_stops)}")


if __name__ == "__main__":
    main()
