"""TTC data collection — phase 1.

Collected into:
  data/raw/arrival-times/YYYY-MM-DD.jsonl   one record per stop
  data/raw/positions/YYYY-MM-DD.jsonl       one record per route

The whole payload is stored, plus a little metadata (timestamp, endpoint, id). Nothing is
dropped or transformed here; that belongs to the phase-2 ETL, which is re-runnable.

"""
import json
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import requests

import config
from kafka_sink import KafkaSink
from ttc_client import TTCClient


# Helpers, so timestamps are always written in one format (ISO 8601 UTC).
def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def utc_date() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class JsonlWriter:
    """Opens a new file for each day and appends records to it."""

    def __init__(self, stream_dir: Path):
        self.stream_dir = stream_dir
        self.stream_dir.mkdir(parents=True, exist_ok=True)
        self._date = None
        self._fh = None

    def write(self, record: Dict[str, Any]) -> None:
        today = utc_date()
        if today != self._date:
            if self._fh:
                self._fh.close()
            self._fh = (self.stream_dir / f"{today}.jsonl").open("a", encoding="utf-8")
            self._date = today
        self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._fh.flush()  # write through immediately, so an abrupt stop loses nothing
    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None


class Collector:
    def __init__(self):
        # Initialise the API client.
        self.client = TTCClient.from_env()
        tracked = json.loads(config.TRACKED_STOPS_FILE.read_text(encoding="utf-8"))
        self.stops: List[Dict[str, Any]] = tracked["stops"]
        # Normally "route_ids"; if absent, fall back to the route names.
        self.route_ids: List[str] = tracked.get("route_ids") or tracked.get("routes", [])
        self.arrivals = JsonlWriter(config.DATA_DIR / "arrival-times")
        self.positions = JsonlWriter(config.DATA_DIR / "positions")
        # Kafka is optional — a no-op when bootstrap is empty (JSONL only).
        self.kafka = KafkaSink(config.KAFKA_BOOTSTRAP)
        self._skip_positions: set = set()
        # A 500 can mean a server fault or a route/direction that simply does not exist. To
        # avoid pointless requests such a pair is skipped, but we come back to it periodically
        # in case the fault was temporary.
        self._positions_cycles = 0
        self._running = True
        signal.signal(signal.SIGINT, self._stop)
        signal.signal(signal.SIGTERM, self._stop)

    def _stop(self, *_):
        print("\nstopping...", flush=True)
        self._running = False

    def poll_arrivals(self) -> int:
        """Fetch upcoming buses for the tracked stops, handling errors per stop."""
        ok = 0
        for stop in self.stops:
            sid = stop["id"]
            try:
                payload = self.client.arrival_times(sid)
                record = {
                    "ts": utc_now_iso(), "endpoint": "arrival-times",
                    "stop_id": sid, "payload": payload,
                }
                self.arrivals.write(record)
                self.kafka.send(config.KAFKA_TOPIC_ARRIVALS, record, key=str(sid))
                ok += 1
            except Exception as e:
                print(f"  ! arrival-times stop {sid}: {e}", flush=True)
            if not self._running:
                break
            time.sleep(config.INTER_REQUEST_DELAY)
        return ok

    def poll_positions(self) -> int:
        """Fetch vehicle positions per route, handling errors per route."""
        ok = 0
        self._positions_cycles += 1
        # Periodically retry the pairs that were skipped earlier.
        if (config.POSITIONS_SKIP_RETRY_CYCLES
                and self._positions_cycles % config.POSITIONS_SKIP_RETRY_CYCLES == 0
                and self._skip_positions):
            print(f"  retrying ~{len(self._skip_positions)} skipped position pairs", flush=True)
            self._skip_positions.clear()
        directions = (True, False) if config.POSITIONS_BOTH_DIRECTIONS else (True,)
        for route_id in self.route_ids:
            for forward in directions:
                if (route_id, forward) in self._skip_positions:
                    continue  # a pair we already know fails — skip it
                try:
                    payload = self.client.positions(route_id, forward=forward)
                    record = {
                        "ts": utc_now_iso(), "endpoint": "positions",
                        "route_id": route_id, "forward": forward, "payload": payload,
                    }
                    self.positions.write(record)
                    self.kafka.send(config.KAFKA_TOPIC_POSITIONS, record, key=str(route_id))
                    ok += 1
                except requests.exceptions.HTTPError as e:
                    if e.response is not None and e.response.status_code == 500:
                        # Record the pairs that failed with a 500.
                        self._skip_positions.add((route_id, forward))
                        print(f"  ~ positions route {route_id} fwd={forward}: no pattern (500), skipping henceforth", flush=True)
                    else:
                        print(f"  ! positions route {route_id} fwd={forward}: {e}", flush=True)
                except Exception as e:
                    # Record pairs that failed with any other error.
                    print(f"  ! positions route {route_id} fwd={forward}: {e}", flush=True)
                if not self._running:
                    return ok
                time.sleep(config.INTER_REQUEST_DELAY)
        return ok

    def run(self) -> None:
        """Main loop: periodically call the fetchers and write what they return to file."""
        print(f"Collector started: {len(self.stops)} stops, {len(self.route_ids)} routes.", flush=True)
        print(f"  arrival interval={config.POLL_INTERVAL_SECONDS}s  "
              f"positions interval={config.POSITIONS_POLL_INTERVAL_SECONDS}s  "
              f"-> {config.DATA_DIR}", flush=True)
        print(f"  kafka: {'on -> ' + config.KAFKA_BOOTSTRAP if self.kafka.enabled else 'off (JSONL only)'}",
              flush=True)
        next_positions = 0.0
        while self._running:
            cycle_start = time.monotonic()

            n_arr = self.poll_arrivals()
            n_pos = 0
            if self._running and cycle_start >= next_positions:
                n_pos = self.poll_positions()
                next_positions = time.monotonic() + config.POSITIONS_POLL_INTERVAL_SECONDS

            # Each interval is nominally 30s, but if a fetch overran, the next cycle does not
            # start until the current one has finished. That protects the API from overlapping
            # cycles piling requests on top of each other.
            elapsed = time.monotonic() - cycle_start  # how long this cycle took
            print(f"[{utc_now_iso()}] arrivals={n_arr} positions={n_pos} "
                  f"skip={len(self._skip_positions)} cycle={elapsed:.1f}s", flush=True)

            sleep_for = config.POLL_INTERVAL_SECONDS - elapsed  # time "left" in this cycle
            while sleep_for > 0 and self._running:
                # Sleep in sub-second slices, so a stop signal is noticed quickly.
                time.sleep(min(sleep_for, 1.0))
                sleep_for -= 1.0

        self.arrivals.close()
        self.positions.close()
        self.kafka.close()
        print("Stopped cleanly.", flush=True)


def main() -> None:
    if not config.TRACKED_STOPS_FILE.exists():
        sys.exit(f"No tracked stops file at {config.TRACKED_STOPS_FILE}. Run select_stops.py first.")
    Collector().run()


if __name__ == "__main__":
    main()
