# TBS·Bus

**When is your bus in Tbilisi actually coming?** Pick a stop, or let it find the ones
near you, and see live arrival predictions.

### 👉 [tbsbus.com](https://tbsbus.com)

![TBS·Bus: stops with live arrival predictions next to a map of Tbilisi](docs/assets/shot_desktop.jpg)

I built it as my personal navigation tool, but anyone can use it. If a prediction is
wrong at your stop, [open an issue](https://github.com/TaskaPaska/tbsbus/issues) with
the stop and the bus number, it really helps!

> Unofficial project, not affiliated with the Tbilisi Transport Company (TTC).

---

## What it does

- **Live predictions for every stop in the city**, from my own model, shown next to how
  much they differ from the official estimate
- **Nearest stops** by your location, plus search and favorites
- **Georgian and English**, on phone and desktop

Planned next: route-change/disruption detection and a personal quality/health view.

## How accurate is it?

Average error on a held-out day (about 900,000 predictions, September 2026):

| | Off by, on average |
|---|---|
| **TBS·Bus model** | **2.0 min** |
| TTC's own live estimate | 3.9 min |

The further away the bus is, the bigger the difference: when TTC says 10-20 minutes,
the model is off by 2.4 min and TTC by 5.4. The model is retrained every week. Details
are in [how the prediction works](docs/prediction-pipeline-explained.md).

## How it works

The API doesn't return an actual arrival time: only minutes remaining. So the core
of the system is **arrival reconstruction**: for a (stop, route, direction), the
predicted-minutes series is tracked as it decreases toward zero, and that point is
taken as the actual arrival. Models are trained on labels built this way.

This repo continues from my bachelor's thesis at Caucasus University,
[`tbilisi-bus-stats`](https://github.com/TaskaPaska/tbilisi-bus-stats) (archived), which
demonstrated a distributed pipeline (Kafka, Spark, k3s) for the same problem.

## Architecture (inherited, being simplified)

```
TTC / AZRY API
     │  (polite poller: 30/60s)
     ▼
collector ──► JSONL (durable raw log, data/raw/)
     │
     └──────► Kafka topic (ttc.arrivals / ttc.positions)   ← Apache Kafka, single broker, KRaft
                   │
                   ▼
              ingest consumer ──► PostgreSQL 16 + PostGIS
                                       │
                                       ▼
                              Apache Spark (standalone cluster)
                              arrival detection + feature engineering
                                       │
                                       ▼
                              scikit-learn training ──► model.joblib
                                       │
                                       ▼
                              Flask REST API  ──►  Angular frontend
```

This is the thesis's distributed setup, sized to demonstrate Kafka/Spark/k3s for an
academic defense. A single-user app serving one city on one small always-on box
doesn't need that: default going forward is to simplify (Kafka and Spark are the
most likely to go) rather than keep it out of inertia.

## Repo structure

```
services/
  collector/    # TTC API poller → JSONL (+ Kafka)
  ingest/       # Kafka → PostgreSQL consumer
  processing/   # ETL, arrival detection, feature engineering (Python + Spark)
  ml/           # model training and evaluation
  api/          # Flask REST API
  frontend/     # Angular app
data/raw/       # JSONL snapshots (gitignored)
k8s/            # k3s manifests (inherited, likely to shrink or go)
```

Each service has its own `README.md`.

## Running it

```bash
cp .env.example services/collector/.env   # fill in API_KEY
cd services/collector && python list_all_stops.py   # once, generates all_stops.json
cd ../.. && docker compose up --build                # kafka + collector + ingest + api + postgres
```

Model training:

```bash
cd services/ml && python train.py ../../data/processed/training.csv
```

Frontend (dev):

```bash
cd services/frontend && npm install && npm start
```

| Service | Port |
|---------|------|
| Flask API | `5000` (`/predict/<stop_id>`, `/stops`, `/health`) |
| PostgreSQL | `5432` |
| Kafka (from host) | `29092` |
| Spark master UI | `8080` |

## Hosting

[tbsbus.com](https://tbsbus.com) is served from this repo (Flask API + frontend), via a
Cloudflare Tunnel. Postgres, Kafka, and Spark are not exposed.

## License

[MIT](LICENSE)
