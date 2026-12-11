# A thin image; later for docker-compose/k3s. A slim base, for RAM-limited nodes.
FROM python:3.12-slim

WORKDIR /app

# The TTCClient it uses comes from the collector — both directories are copied together.
COPY services/api/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY services/collector/ttc_client.py /app/ttc_client.py
COPY services/api/ /app/
COPY services/ml/model.joblib /model/model.joblib

ENV MODEL_PATH=/model/model.joblib \
    PORT=5000
EXPOSE 5000

# gunicorn — 2 workers is enough for a thin service; the model loads once per worker.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "app:app"]
