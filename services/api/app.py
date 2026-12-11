"""Flask REST service: serves live arrival predictions to the frontend.

A thin layer: it holds no ML or feature logic (that is in predict.py) and reuses the
collector's existing TTCClient for live data rather than duplicating it. In dev the
collector directory is added to sys.path; in Docker both services are copied together.

Run:
    cd services/api && API_KEY=... python app.py
"""
import json
import os
import sys
from pathlib import Path

from flask import Flask, jsonify, request
import requests

from predict import PredictionService

# Reuse the collector's TTCClient (via path in dev; copied together in Docker).
_COLLECTOR = Path(__file__).resolve().parents[1] / "collector"
sys.path.insert(0, str(_COLLECTOR))
from ttc_client import TTCClient  # noqa: E402

MODEL_PATH = Path(os.getenv("MODEL_PATH", Path(__file__).resolve().parents[1] / "ml" / "model.joblib"))
# Every stop in the city (list_all_stops.py): for the frontend's search, map and "near me".
# predict.py treats stop_id as a category and maps unseen values to "missing", so /predict
# works for any real TTC stop_id, not only the tracked subset.
ALL_STOPS_FILE = Path(os.getenv("ALL_STOPS_FILE", _COLLECTOR / "all_stops.json"))
# Fallback until list_all_stops.py has run: the tracked subset still beats an empty list.
TRACKED_STOPS_FILE = Path(os.getenv("TRACKED_STOPS_FILE", _COLLECTOR / "tracked_stops.json"))


def _load_stops():
    """Stop list for the frontend: the whole city when available, else the tracked subset.

    `name` is the Georgian name and `name_en` its English counterpart, both straight from TTC
    (list_all_stops.py asks for each locale). `name_en` and `code` are absent from the older
    tracked_stops.json fallback, so both are optional and the frontend treats a missing
    `name_en` as "show the Georgian name".
    """
    stops_file = ALL_STOPS_FILE if ALL_STOPS_FILE.exists() else TRACKED_STOPS_FILE
    with open(stops_file, encoding="utf-8") as f:
        raw = json.load(f).get("stops", [])
    return [{"id": s["id"], "code": s.get("code"), "name": s["name"],
             "name_en": s.get("name_en"), "lat": s["lat"], "lon": s["lon"],
             "routes": s.get("routes", [])} for s in raw]


app = Flask(__name__)
service = PredictionService(MODEL_PATH)
# One client per locale. TTC translates headsigns itself, exactly as it does stop names,
# so the language the user picked has to reach the API call or the destinations come back
# in Georgian while the rest of the page is English.
CLIENTS = {"ka": TTCClient.from_env(locale="ka"), "en": TTCClient.from_env(locale="en")}
STOPS = _load_stops()  # loaded once at startup; small and static.


@app.get("/health")
def health():
    return jsonify(status="ok", model=str(MODEL_PATH.name))


@app.get("/stops")
def stops():
    """The list of covered stops: for the frontend's search and map."""
    return jsonify(stops=STOPS)


@app.get("/predict/<stop_id>")
def predict(stop_id: str):
    """Live prediction for one stop: our model against the operator baseline, per bus.

    ?lang=en asks TTC for English headsigns. Anything unrecognised falls back to Georgian.
    """
    client = CLIENTS.get(request.args.get("lang", "ka"), CLIENTS["ka"])
    try:
        payload = client.arrival_times(stop_id)
    except requests.HTTPError as e:
        return jsonify(error="TTC API error", detail=str(e)), 502
    except requests.RequestException as e:
        return jsonify(error="TTC API unreachable", detail=str(e)), 504
    return jsonify(stop_id=stop_id, arrivals=service.predict_stop(stop_id, payload))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")))
