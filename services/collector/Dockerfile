# Lightweight collector image — polls the TTC API and writes JSONL into the /data volume.
# A slim base, for RAM-limited nodes.
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# A self-contained directory (config, ttc_client, tracked_stops.json all together).
COPY . /app/

# JSONL on its own volume, so the data survives a container restart.
ENV DATA_DIR=/data
VOLUME ["/data"]

CMD ["python", "collector.py"]
