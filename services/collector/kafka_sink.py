"""Optional Kafka producer for the collector.

Design: JSONL stays the collector's *durable* raw log; Kafka is only a streaming transport
that a consumer (services/ingest) writes into Postgres. When KAFKA_BOOTSTRAP is empty,
`KafkaSink` is a no-op and the collector behaves exactly as before, so production on atlas
is unaffected until that env var is set.

kafka-python is imported only in enabled mode; disabled mode needs no such library.
"""
import json
from typing import Any, Dict, Optional


class KafkaSink:
    def __init__(self, bootstrap: str, acks: int = 1, linger_ms: int = 200):
        self.enabled = bool(bootstrap)
        self.producer = None
        if not self.enabled:
            return
        from kafka import KafkaProducer  # lazy — only needed when enabled
        self.producer = KafkaProducer(
            bootstrap_servers=[b.strip() for b in bootstrap.split(",")],
            value_serializer=lambda v: json.dumps(v, ensure_ascii=False).encode("utf-8"),
            key_serializer=lambda k: k.encode("utf-8") if k is not None else None,
            acks=acks,            # 1 = leader ack, enough for a single broker
            linger_ms=linger_ms,  # small batches — the poll cycle is infrequent anyway
            retries=3,
        )

    def send(self, topic: str, record: Dict[str, Any], key: Optional[str] = None) -> None:
        """Publishes the same record that went to JSONL. key -> partition affinity, so one
        stop/route stays on one partition and lane order holds even on a single broker."""
        if self.producer is not None:
            self.producer.send(topic, value=record, key=key)

    def close(self) -> None:
        if self.producer is not None:
            self.producer.flush()
            self.producer.close()
