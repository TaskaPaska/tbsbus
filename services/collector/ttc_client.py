"""Client for the Tbilisi Transport Company (TTC / AzRy) API.

Endpoints come from the reference API wrapper (https://github.com/sunneydev/ttc-api).
"""
import os
from typing import Any, Dict, List, Optional, Tuple

import requests


class TTCClient:
    def __init__(self, api_key: str, base_url: str = "https://transit.ttc.com.ge/pis-gateway/api/v2",
                 locale: str = "ka", timeout: float = 15.0):
        self.base_url = base_url
        self.default_params = {"locale": locale}
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"X-Api-Key": api_key})

    @classmethod
    def from_env(cls, **kwargs) -> "TTCClient":
        """Build a client from the API_KEY environment variable."""
        try:
            from dotenv import load_dotenv
            load_dotenv()
        except ImportError:
            pass
        api_key = os.getenv("API_KEY")
        if not api_key:
            raise RuntimeError("API_KEY is not configured (add it to services/collector/.env)")
        return cls(api_key=api_key, **kwargs)

    def _get(self, endpoint: str, params: Optional[Dict[str, Any]] = None) -> Any:
        url = f"{self.base_url}{endpoint}"
        request_params = {**self.default_params, **(params or {})}
        response = self.session.get(url, params=request_params, timeout=self.timeout)
        response.raise_for_status()
        return response.json()

    # --- endpoints ------------------------------------------------------------

    # Every stop.
    def stops(self) -> List[Dict[str, Any]]:
        return self._get("/stops")

    # A single stop, by id.
    def stop(self, stop_id: str) -> Dict[str, Any]:
        return self._get(f"/stops/1:{stop_id}")

    # Every route.
    def routes(self, modes: str = "BUS") -> List[Dict[str, Any]]:
        return self._get("/routes", {"modes": modes})

    # The routes that serve a given stop.
    def stop_routes(self, stop_id: str) -> List[Dict[str, Any]]:
        return self._get(f"/stops/1:{stop_id}/routes")

    # When a bus is due at a given stop, according to TTC's own API.
    def arrival_times(self, stop_id: str, ignore_scheduled: bool = False) -> Any:
        # Note: the server itself misspells "Schedulerd"; the API only accepts that spelling.
        params = {"ignoreSchedulerdArrivalTimes": str(ignore_scheduled).lower()}
        return self._get(f"/stops/1:{stop_id}/arrival-times", params)

    # Current vehicle positions on a route. `forward` selects the direction of travel.
    def positions(self, route_id: str, forward: bool = True) -> Any:
        params = {"forward": str(forward).lower()}
        return self._get(f"/routes/1:{route_id}/positions", params)

    # The route's shape / path geometry.
    def bus_polyline(self, route_id: str, forward: bool = True) -> Any:
        params = {"forward": str(forward).lower()}
        return self._get(f"/routes/1:{route_id}/polyline", params)

    # The route's stops, in order.
    def route_stops(self, route_id: str, forward: bool = False) -> List[Dict[str, Any]]:
        params = {"forward": str(forward).lower()}
        return self._get(f"/routes/1:{route_id}/stops", params)

    # Trip planning between two points. Walking and bus only.
    def plan(self, from_coords: Tuple[float, float], to_coords: Tuple[float, float]) -> Any:
        params = {
            "fromPlace": f"{from_coords[0]},{from_coords[1]}",
            "toPlace": f"{to_coords[0]},{to_coords[1]}",
            "departMode": "leaveNow",
            "modes": "WALK,BUS",
            "optimize": "quick",
        }
        return self._get("/plan", params)