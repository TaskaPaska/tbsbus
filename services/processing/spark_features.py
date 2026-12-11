"""Distributed feature engineering with Apache Spark — phase 3.

Does the same job as build_features.py, but **distributed**: it reads arrival_snapshot from
Postgres over JDBC (partitioned by id), spreads the lanes across workers and runs the *same*
`iter_approaches` logic on each lane (applyInPandas). The distribution is real, but the ML
result is unchanged — the core is the same, already-verified code.

`--master`: local[*] in dev (one JVM, java required); spark://spark-master:7077 for the demo,
where the forge/laptop workers join via the master's URL — no code change needed.

Run (in a container, see Dockerfile.spark / docker-compose):
    spark-submit --master spark://spark-master:7077 --py-files detect_arrivals.py \\
        spark_features.py --jdbc jdbc:postgresql://postgres:5432/ttc --out /data/processed/training_spark
"""
import argparse
from datetime import timedelta

import pandas as pd
from pyspark.sql import SparkSession
from pyspark.sql.types import (DoubleType, IntegerType, StructField, StructType, StringType)

# The same logic and constants as the batch version — shipped to executors via --py-files.
from detect_arrivals import iter_approaches
from build_features import MAX_LABEL_MIN, TBILISI_UTC_OFFSET_H

# Output schema for applyInPandas — exactly build_features.py's columns.
OUT_SCHEMA = StructType([
    StructField("stop_id", StringType()),
    StructField("route", StringType()),
    StructField("pattern", StringType()),
    StructField("ts", StringType()),
    StructField("hour", IntegerType()),
    StructField("dow", IntegerType()),
    StructField("rt_min", IntegerType()),
    StructField("sched_min", DoubleType()),   # may be null
    StructField("label_min", DoubleType()),
])


def lane_to_rows(pdf: pd.DataFrame) -> pd.DataFrame:
    """One lane's records (stop_id, route, pattern) -> training rows.

    Repeats build_features.build_from_lanes's inner loop exactly, but for a single lane.
    iter_approaches cuts it into approaches here and gives us the true arrival_ts.
    """
    stop_id = pdf["stop_id"].iloc[0]
    route = pdf["route"].iloc[0]
    pattern = pdf["pattern"].iloc[0]
    # readings = (timestamp, rt_min, sched_min); iter_approaches sorts by time itself.
    readings = list(zip(pd.to_datetime(pdf["ts"]).tolist(),
                        pdf["rt_min"].tolist(),
                        [None if pd.isna(v) else int(v) for v in pdf["sched_min"]]))
    out = []
    for approach, arrival_ts in iter_approaches(readings):
        for ts, rt_min, sched_min in approach:
            label_min = (arrival_ts - ts).total_seconds() / 60.0
            if label_min < 0 or label_min > MAX_LABEL_MIN:
                continue
            local = ts + timedelta(hours=TBILISI_UTC_OFFSET_H)
            out.append((stop_id, route, pattern, ts.isoformat(),
                        int(local.hour), int(local.weekday()),
                        None if rt_min is None else int(rt_min),
                        None if sched_min is None else float(sched_min),
                        round(label_min, 2)))
    return pd.DataFrame(out, columns=[f.name for f in OUT_SCHEMA.fields])


def jdbc_bounds(spark, url, props):
    """min/max of id — for a partitioned JDBC read."""
    q = "(SELECT min(id) lo, max(id) hi FROM arrival_snapshot WHERE realtime) t"
    row = spark.read.jdbc(url, q, properties=props).first()
    return (row["lo"], row["hi"]) if row and row["lo"] is not None else (0, 0)


def main():
    ap = argparse.ArgumentParser(description="Distributed feature engineering with Spark.")
    ap.add_argument("--master", default="local[*]", help="Spark master URL")
    ap.add_argument("--jdbc", default="jdbc:postgresql://postgres:5432/ttc", help="Postgres JDBC URL")
    ap.add_argument("--user", default="ttc")
    ap.add_argument("--password", default="ttc")
    ap.add_argument("--partitions", type=int, default=8, help="JDBC read partitions (by id)")
    ap.add_argument("--out", help="output dir for training CSV (coalesced) — local/shared FS")
    ap.add_argument("--out-table", help="output Postgres table (distributed JDBC write — better on k8s)")
    args = ap.parse_args()
    if not args.out and not args.out_table:
        ap.error("pass --out (CSV) or --out-table (Postgres) — at least one")

    spark = (SparkSession.builder.appName("ttc-features").master(args.master)
             .getOrCreate())
    props = {"user": args.user, "password": args.password, "driver": "org.postgresql.Driver"}

    lo, hi = jdbc_bounds(spark, args.jdbc, props)
    print(f"arrival_snapshot id range: {lo}..{hi}", flush=True)

    # Partitioned read — each partition covers one range of ids.
    snaps = spark.read.jdbc(
        args.jdbc, "(SELECT id, ts, stop_id, route, pattern, rt_min, sched_min "
                   "FROM arrival_snapshot WHERE realtime) t",
        column="id", lowerBound=int(lo), upperBound=int(hi) + 1,
        numPartitions=args.partitions, properties=props)

    # Group into lanes and build the features distributed.
    rows = (snaps.groupBy("stop_id", "route", "pattern")
            .applyInPandas(lane_to_rows, schema=OUT_SCHEMA)).cache()

    # Order does not matter — train.py splits by day, not by row order, so no orderBy.
    n = rows.count()
    print(f"training rows: {n:,}", flush=True)

    if args.out:
        (rows.coalesce(1).write.mode("overwrite")
         .option("header", True).option("nullValue", "").csv(args.out))
        print(f"wrote training CSV -> {args.out}", flush=True)
    if args.out_table:
        # Distributed JDBC write — needs no shared FS (the main route on k8s).
        rows.write.jdbc(args.jdbc, args.out_table, mode="overwrite", properties=props)
        print(f"wrote training rows -> Postgres table {args.out_table}", flush=True)

    spark.stop()


if __name__ == "__main__":
    main()
