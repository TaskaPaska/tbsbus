"""Prediction logic — ML model plus live TTC data -> corrected minutes to arrival.

This module is testable without Flask: `PredictionService` takes one live arrival-times
entry and returns the model's prediction. The column lists (NUMERIC/CATEGORICAL) must match
train.py's SERVING_NUMERIC/CATEGORICAL exactly, or model.predict() will fail — or, worse,
quietly return nonsense.

Avoiding train/serve skew: build_features.py also produces more columns (trend —
rt_delta_min/rt_rate/stall_s, GPS — veh_dist_m/...), but those need reading history and
position polls, which /predict's single live call does not have. So they are *not* in the
training contract either (see train.py's EXPERIMENTAL_NUMERIC) — which means no placeholder
columns are needed here. Measurement favours this: the base-contract model scores 2.00 min
MAE live, while one trained with trend+GPS (fed NaNs live) scores 2.03.

The model returns label_min (minutes until arrival) directly, not a correction, so
model.predict()'s output is used as-is.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import joblib
import pandas as pd

# train.py's feature contract — column names and order must match the model's fit exactly.
NUMERIC = ["rt_min", "sched_min", "hour", "dow"]
CATEGORICAL = ["route", "stop_id", "pattern"]
# Georgia is permanently UTC+4 with no DST — the same constant lives in build_features.py.
TBILISI_UTC_OFFSET_H = 4


def _now_local() -> datetime:
    """Current time in Tbilisi local time — for the hour/dow features."""
    return datetime.now(timezone.utc) + timedelta(hours=TBILISI_UTC_OFFSET_H)


def feature_row(entry: Dict[str, Any], stop_id: str, now_local: datetime) -> Dict[str, Any]:
    """Turn a live arrival-times entry into one feature row for the model.

    `entry` is one element of the TTCClient.arrival_times(stop_id) payload. The pattern/route
    rule matches detect_arrivals.read_lanes exactly: route=shortName, pattern=patternSuffix or "".
    """
    return {
        "rt_min": entry["realtimeArrivalMinutes"],
        "sched_min": entry.get("scheduledArrivalMinutes"),
        "hour": now_local.hour,
        "dow": now_local.weekday(),  # 0 = Monday
        "route": entry["shortName"],
        "stop_id": stop_id,
        "pattern": entry.get("patternSuffix") or "",
    }


class PredictionService:
    def __init__(self, model_path: Path):
        self.model_path = Path(model_path)
        self.model = joblib.load(self.model_path)

    def _to_frame(self, rows: List[Dict[str, Any]]) -> pd.DataFrame:
        df = pd.DataFrame(rows, columns=NUMERIC + CATEGORICAL)
        # The model was fit on category dtype (HistGradientBoosting native categorical); sklearn
        # matches categories *by value*, not by code, so a local astype is safe here and the
        # model maps values it never saw during the fit to "missing" itself.
        for c in CATEGORICAL:
            df[c] = df[c].astype("category")
        return df

    def predict_rows(self, rows: List[Dict[str, Any]]) -> List[float]:
        if not rows:
            return []
        preds = self.model.predict(self._to_frame(rows))
        # This is a regressor and can go negative (measured ~0.9% of rows, min -2.7 min).
        # "-2.7 minutes until arrival" is meaningless, so clamp at 0 ("now").
        return [round(max(0.0, float(p)), 2) for p in preds]

    def predict_stop(self, stop_id: str, payload: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Return per-bus predictions from a live arrival-times payload.

        Only `realtime` entries are used — the model was trained on realtime records alone.
        Each result carries both the model's prediction and the operator baseline, so the two
        can be compared side by side.
        """
        now_local = _now_local()
        results: List[Dict[str, Any]] = []
        rows = []
        meta = []
        for a in payload:
            if not a.get("realtime"):
                continue
            rows.append(feature_row(a, stop_id, now_local))
            meta.append(a)
        preds = self.predict_rows(rows)
        for a, row, pred in zip(meta, rows, preds):
            results.append({
                "route": a["shortName"],
                "headsign": a.get("headsign", ""),
                "pattern": row["pattern"],
                "operator_min": row["rt_min"],       # baseline: the operator's realtimeArrivalMinutes
                "scheduled_min": row["sched_min"],   # baseline: the timetable
                "predicted_min": pred,               # our model's corrected prediction
            })
        results.sort(key=lambda r: r["predicted_min"])
        return results
