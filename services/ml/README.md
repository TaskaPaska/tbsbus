# services/ml — model training and retraining

We learn the minutes remaining until arrival from `build_features.py`'s `training.csv` and
save `model.joblib`, which `services/api` then uses.

## Versions — important

The model must be trained with the *same* versions that are on the API host
(`requirements.txt`: `scikit-learn==1.5.2`, `pandas==2.2.3`). A `model.joblib` pickled by a
newer sklearn **will not load** on atlas
(`AttributeError: Can't get attribute '_RemainderColsList'`).

```bash
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
```

## Training by hand

```bash
./.venv/bin/python train.py ../../data/processed/training.csv --model-out model.joblib
```

It prints the two baselines (the operator's `rt_min`, and the timetable), three models, and
MAE by `rt_min` range. The held-out day defaults to the last day in the data (change it with
`--test-day`).

**The feature contract** (`SERVING_NUMERIC`) deliberately matches what `predict.py` can
compute live. `build_features.py` produces more columns (trend, GPS distance) — those are
available via `--with-experimental`, but they make the result *worse* in production, because
`/predict` does not have them live (measured: 1.999 -> 2.029 min MAE). See the comments in
`train.py`.

## Automatic retraining (atlas)

`retrain.py` runs the full cycle: build features for the last N full days -> train ->
compare -> promote.

```bash
./.venv/bin/python retrain.py --days 8          # the full cycle
./.venv/bin/python retrain.py --dry-run         # computes, leaves the model alone
```

- **The safeguard:** a new model goes live only if, on the same held-out day, it beats
  *both* the operator baseline and the model currently running. Otherwise the old one stays.
- **Atomic replacement:** `os.replace`, with the previous version kept as `model.joblib.prev`.
- **Reload:** `SIGHUP` to the gunicorn master (no root needed).
- **History:** `data/retrain-history.jsonl` — the MAEs and the decision for every run.
- **Memory:** features are built day by day; the peak is ~2.5GB (safe on an 8GB atlas). The
  unit sets `MemoryMax=4G` so unexpected growth kills the retrain rather than the collector.

The schedule is `ttc-retrain.timer` (weekly, Sunday 03:00 UTC):

```bash
sudo cp ttc-retrain.service ttc-retrain.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now ttc-retrain.timer
systemctl list-timers ttc-retrain.timer
journalctl -u ttc-retrain -n 50
```

## Why on a schedule

The 2026-09-03 measurement showed the biggest gain was not a better model but **freshness**:
the June-trained model that was live in production scored 2.287 min MAE, while the same code
retrained on new data scored 1.999 (operator baseline 3.860). That drift will build up again.
