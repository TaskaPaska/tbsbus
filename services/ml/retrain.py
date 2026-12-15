"""Scheduled automatic retraining: build_features -> train -> check -> promote.

Why: the 2026-09-03 measurement showed the biggest gain was not a better model but a
*fresher* one: the June-trained model scored 2.287 min MAE, while the same code retrained on
new data scored 1.999. That drift will build up again over time, so retraining is on a
schedule rather than done by hand.

The safeguard: a new model reaches production *only* if, on the same held-out day, it:
  1. beats the operator baseline, and
  2. beats the model currently live (so a bad retrain cannot quietly replace a good model).
Otherwise the old model stays and the exit code is 0 (a normal outcome, not a failure).

Usage:
    python retrain.py                 # the last 8 full days, check + promote
    python retrain.py --days 14
    python retrain.py --dry-run       # computes and summarises, leaves the model alone
"""
import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

import joblib
import pandas as pd
from sklearn.metrics import mean_absolute_error

sys.path.insert(0, str(Path(__file__).resolve().parent))
from train import CATEGORICAL, RT_BUCKETS, SERVING_NUMERIC, make_hgb  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
ARRIVALS_DIR = Path(os.getenv("ARRIVALS_DIR", REPO / "data" / "raw" / "arrival-times"))
MODEL_PATH = Path(os.getenv("MODEL_PATH", Path(__file__).resolve().parent / "model.joblib"))
BUILD_FEATURES = REPO / "services" / "processing" / "build_features.py"
HISTORY = Path(os.getenv("RETRAIN_HISTORY", REPO / "data" / "retrain-history.jsonl"))
LOCK = Path(os.getenv("RETRAIN_LOCK", "/tmp/tbsbus-retrain.lock"))
API_UNIT = os.getenv("API_UNIT", "ttc-api")

# Only these columns are read from the CSV: atlas has 8GB and training.csv also carries the
# trend columns, which the production contract does not use (see train.py's EXPERIMENTAL_NUMERIC).
USECOLS = ["ts"] + SERVING_NUMERIC + CATEGORICAL + ["label_min"]
DTYPES = {"stop_id": "string", "route": "string", "pattern": "string",
          "hour": "int8", "dow": "int8",
          "rt_min": "float32", "sched_min": "float32", "label_min": "float32"}


def log(msg):
    print(f"[retrain] {msg}", file=sys.stderr, flush=True)


def recent_days(n):
    """The last n *full* days of files: today is skipped, as it is still filling."""
    today = date.today()
    out = []
    for i in range(1, n + 60):           # look past gaps, not just the last n calendar days
        day = today - timedelta(days=i)
        # Older days are gzipped in place by compress_archive.py; take whichever exists.
        for f in (ARRIVALS_DIR / f"{day}.jsonl", ARRIVALS_DIR / f"{day}.jsonl.gz"):
            if f.exists() and f.stat().st_size > 0:
                out.append(f)
                break
        if len(out) == n:
            break
    return sorted(out)


def build_features(files, out_csv, workdir):
    """Each day is built separately and the results are concatenated into one CSV.

    Passing every day in one run would be simpler, but build_features.py holds all readings of
    *all* lanes in memory: over 8 days that peaks around 5.6GB, and atlas has 8GB in total with
    the collector on the same machine. Splitting by day drops the peak to ~0.7GB.
    The only loss is approaches that straddle midnight: iter_approaches already cuts a series
    on a gap over 180s, and there is almost no night service (measured difference <0.1%).
    """
    log(f"building features from {len(files)} day(s): {files[0].stem}..{files[-1].stem}")
    parts = []
    for i, f in enumerate(files, 1):
        part = workdir / f"part-{f.stem}.csv"
        r = subprocess.run([sys.executable, str(BUILD_FEATURES), str(f), "-o", str(part)],
                           cwd=str(BUILD_FEATURES.parent), capture_output=True, text=True)
        if r.returncode != 0:
            log((r.stdout + r.stderr)[-2000:])
            sys.exit(f"build_features failed on {f.name} (exit {r.returncode})")
        parts.append(part)
        log(f"  [{i}/{len(files)}] {f.stem}: {sum(1 for _ in part.open()) - 1:,} rows")

    with out_csv.open("w", encoding="utf-8") as out:
        for i, part in enumerate(parts):
            with part.open(encoding="utf-8") as fh:
                header = fh.readline()
                if i == 0:
                    out.write(header)
                for line in fh:
                    out.write(line)
            part.unlink()


def buckets(y, pred, rt):
    return "  ".join(f"({lo},{hi}]:{mean_absolute_error(y[m], pred[m]):.2f}"
                     for lo, hi in RT_BUCKETS if (m := (rt > lo) & (rt <= hi)).sum())


def score_current(test, features, y_test):
    """MAE of the currently live model on the same test day. None if it is missing or will not load."""
    if not MODEL_PATH.exists():
        return None
    try:
        cur = joblib.load(MODEL_PATH)
        return float(mean_absolute_error(y_test, cur.predict(test[features])))
    except Exception as e:                                  # noqa: BLE001, any incompatibility
        log(f"current model could not be scored ({type(e).__name__}: {e}); treating as no baseline")
        return None


def reload_api():
    """Reload the gunicorn workers via SIGHUP: needs no root (the unit runs as atlas)."""
    try:
        pid = int(subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", API_UNIT],
                                 capture_output=True, text=True).stdout.strip())
    except ValueError:
        pid = 0
    if pid <= 0:
        log(f"{API_UNIT} not running: skipping reload (it will load the new model when it next starts)")
        return False
    cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace") if Path(f"/proc/{pid}").exists() else ""
    if "gunicorn" not in cmdline:
        log(f"PID {pid} does not look like gunicorn: refusing to signal it")
        return False
    os.kill(pid, signal.SIGHUP)
    log(f"sent SIGHUP to {API_UNIT} (pid {pid}): workers reload with the new model")
    return True


def record(entry):
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def main():
    ap = argparse.ArgumentParser(description="Rebuild features, retrain, and promote the model if it is better.")
    ap.add_argument("--days", type=int, default=8, help="how many complete days to use (default: 8)")
    ap.add_argument("--test-days", type=int, default=2,
                    help="how many of the most recent days to hold out for scoring (default: 2). "
                         "One day is noisy enough that weather or a holiday decides the gate.")
    ap.add_argument("--stale-days", type=int, default=21,
                    help="once the live model is this old, a candidate within --tie-margin of it "
                         "is promoted rather than losing the tie (default: 21)")
    ap.add_argument("--tie-margin", type=float, default=0.05,
                    help="minutes of MAE treated as a tie when the live model is stale (default: 0.05)")
    ap.add_argument("--dry-run", action="store_true", help="evaluate but never replace the live model")
    ap.add_argument("--keep-csv", type=Path, help="keep the generated training CSV here instead of a temp file")
    args = ap.parse_args()

    LOCK.touch(exist_ok=True)
    lock_fh = LOCK.open("r+")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("another retrain is already running: exiting")

    started = time.time()
    features = SERVING_NUMERIC + CATEGORICAL
    files = recent_days(args.days)
    if len(files) < 2:
        sys.exit(f"need at least 2 days of data in {ARRIVALS_DIR}, found {len(files)}")

    tmpdir = tempfile.TemporaryDirectory(prefix="tbsbus-retrain-")
    csv_path = args.keep_csv or Path(tmpdir.name) / "training.csv"
    build_features(files, csv_path, Path(tmpdir.name))

    log("loading training rows")
    df = pd.read_csv(csv_path, usecols=USECOLS, dtype=DTYPES)
    df["day"] = df["ts"].str.slice(0, 10)
    df.drop(columns=["ts"], inplace=True)
    all_days = sorted(df["day"].unique())
    n_test = max(1, min(args.test_days, len(all_days) - 1))
    test_days = all_days[-n_test:]
    test_day = test_days[-1]
    train, test = df[~df["day"].isin(test_days)], df[df["day"].isin(test_days)]
    log(f"{len(df):,} rows total | train {len(train):,} | test {len(test):,} "
        f"(held out {', '.join(test_days)})")
    if train.empty or test.empty:
        sys.exit("empty train or test split")

    y_train, y_test = train["label_min"].values, test["label_min"].values
    rt_test = test["rt_min"].values
    operator = float(mean_absolute_error(y_test, rt_test))

    # Categories are fixed by the training set; the test set is pinned to the same ones.
    Xtr, Xte = train[features].copy(), test[features].copy()
    for c in CATEGORICAL:
        Xtr[c] = Xtr[c].astype("category")
        Xte[c] = pd.Categorical(Xte[c], categories=Xtr[c].cat.categories)

    current = score_current(test, features, y_test)

    log("fitting")
    model = make_hgb()
    model.fit(Xtr, y_train)
    pred = model.predict(Xte)
    candidate = float(mean_absolute_error(y_test, pred))

    log(f"operator baseline : {operator:.3f} min")
    log(f"current live model: {current:.3f} min" if current is not None else "current live model: (none)")
    log(f"new candidate     : {candidate:.3f} min")
    log(f"  by bucket -> operator  {buckets(y_test, rt_test, rt_test)}")
    log(f"  by bucket -> candidate {buckets(y_test, pred, rt_test)}")

    beats_operator = candidate < operator
    beats_current = current is None or candidate < current

    # The old gate was "strictly better than the live model", which makes the incumbent
    # win every tie for ever. In practice it rejected candidates by 0.0087 min (half a
    # second) and left a model from 2026-11-15 serving into December. Once the live model
    # is genuinely old, a candidate that is not meaningfully worse should win instead: it
    # has seen weeks of traffic the incumbent never did.
    age_days = ((time.time() - MODEL_PATH.stat().st_mtime) / 86400.0) if MODEL_PATH.exists() else None
    stale = age_days is not None and age_days >= args.stale_days
    within_tie = current is not None and candidate < current + args.tie_margin
    refresh = bool(stale and within_tie and beats_operator and not beats_current)

    promote = beats_operator and (beats_current or refresh) and not args.dry_run

    reason = ("dry-run" if args.dry_run else
              "worse than operator baseline" if not beats_operator else
              f"refresh: live model {age_days:.0f} days old, candidate within "
              f"{args.tie_margin} min" if refresh else
              "worse than the model already live" if not beats_current else "promoted")
    if age_days is not None:
        log(f"live model age   : {age_days:.1f} days"
            + (f" (stale, >= {args.stale_days})" if stale else ""))

    if promote:
        backup = MODEL_PATH.with_name(f"model.joblib.prev")
        if MODEL_PATH.exists():
            backup.write_bytes(MODEL_PATH.read_bytes())
        tmp_model = MODEL_PATH.with_suffix(".joblib.new")
        joblib.dump(model, tmp_model)
        os.replace(tmp_model, MODEL_PATH)     # atomic: the API can never see a half-written file
        log(f"promoted -> {MODEL_PATH} (previous kept at {backup.name})")
        reload_api()
    else:
        log(f"NOT promoting: {reason}. Live model left untouched.")

    record({
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "days": len(files),
        "train_rows": int(len(train)), "test_rows": int(len(test)), "test_day": test_day,
        "test_days": test_days, "model_age_days": round(age_days, 1) if age_days is not None else None,
        "operator_mae": round(operator, 4),
        "current_mae": round(current, 4) if current is not None else None,
        "candidate_mae": round(candidate, 4),
        "promoted": bool(promote), "reason": reason,
        "seconds": round(time.time() - started, 1),
    })
    log(f"done in {time.time() - started:.0f}s, {reason}")
    tmpdir.cleanup()


if __name__ == "__main__":
    # A crash used to leave no trace in the history file, so a run that died (as the
    # 2026-11-29 one did, on a torn JSONL line) was invisible unless you read the journal.
    # Record the failure, then re-raise so systemd still marks the unit failed.
    try:
        main()
    except SystemExit as e:
        if e.code not in (0, None):
            record({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "promoted": False,
                    "reason": f"exited: {e.code}", "failed": True})
        raise
    except BaseException as e:
        record({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "promoted": False,
                "reason": f"{type(e).__name__}: {e}"[:300], "failed": True})
        raise
