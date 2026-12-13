from __future__ import annotations

import contextvars
from contextlib import contextmanager
import json
import logging
import os
import sys
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Mapping


request_id_var = contextvars.ContextVar("request_id", default="")
job_id_var = contextvars.ContextVar("job_id", default="")
trace_id_var = contextvars.ContextVar("trace_id", default="")


class RuntimeMetrics:
    """Small dependency-free process metrics registry with bounded label sets."""

    BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._histograms: dict[tuple[str, tuple[tuple[str, str], ...]], dict[str, Any]] = {}

    @staticmethod
    def _key(name: str, labels: Mapping[str, Any]) -> tuple[str, tuple[tuple[str, str], ...]]:
        return name, tuple(sorted((str(key), str(value)) for key, value in labels.items()))

    def increment(self, name: str, value: float = 1.0, **labels: Any) -> None:
        with self._lock:
            self._counters[self._key(name, labels)] += float(value)

    def observe(self, name: str, value: float, **labels: Any) -> None:
        numeric = max(0.0, float(value))
        key = self._key(name, labels)
        with self._lock:
            state = self._histograms.setdefault(
                key,
                {"count": 0, "sum": 0.0, "buckets": [0] * len(self.BUCKETS)},
            )
            state["count"] += 1
            state["sum"] += numeric
            for index, boundary in enumerate(self.BUCKETS):
                if numeric <= boundary:
                    state["buckets"][index] += 1

    def stage_summary(self) -> list[dict[str, Any]]:
        """Bounded process-local pipeline stats for receipts, health and logs."""
        with self._lock:
            output = []
            for (name, labels), state in sorted(self._histograms.items()):
                if name != "lyra_pipeline_stage_seconds":
                    continue
                count = state["count"]
                p95 = next((boundary for boundary, hits in zip(self.BUCKETS, state["buckets"])
                            if hits >= count * .95), None)
                output.append(dict(dict(labels), count=count, total_seconds=state["sum"],
                                   mean_seconds=state["sum"] / count, p95_upper_bound_seconds=p95))
            return output

    def render(self) -> str:
        with self._lock:
            counters = list(self._counters.items())
            histograms = [
                (key, {**value, "buckets": list(value["buckets"])})
                for key, value in self._histograms.items()
            ]
        lines: list[str] = []
        counter_names = sorted({key[0] for key, _value in counters})
        for name in counter_names:
            lines.extend([f"# TYPE {name} counter"])
            for (metric, labels), value in sorted(counters):
                if metric == name:
                    lines.append(f"{metric}{_labels(labels)} {value:g}")
        histogram_names = sorted({key[0] for key, _value in histograms})
        for name in histogram_names:
            lines.append(f"# TYPE {name} histogram")
            for (metric, labels), state in sorted(histograms):
                if metric != name:
                    continue
                for boundary, count in zip(self.BUCKETS, state["buckets"], strict=True):
                    lines.append(
                        f'{metric}_bucket{_labels((*labels, ("le", str(boundary))))} {count}'
                    )
                lines.append(f'{metric}_bucket{_labels((*labels, ("le", "+Inf")))} {state["count"]}')
                lines.append(f"{metric}_sum{_labels(labels)} {state['sum']:g}")
                lines.append(f"{metric}_count{_labels(labels)} {state['count']}")
        return "\n".join(lines) + ("\n" if lines else "")


runtime_metrics = RuntimeMetrics()


@contextmanager
def measure_stage(stage: str):
    """Fixed call-site stage names only; never use job/device IDs as labels."""
    began = time.perf_counter()
    outcome = "ok"
    try:
        yield
    except Exception:
        outcome = "error"
        raise
    finally:
        runtime_metrics.observe("lyra_pipeline_stage_seconds", time.perf_counter() - began,
                                stage=stage, outcome=outcome)


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in (
            ("request_id", request_id_var.get()),
            ("job_id", job_id_var.get()),
            ("trace_id", trace_id_var.get()),
        ):
            if value:
                payload[key] = value
        fields = getattr(record, "structured_fields", None)
        if isinstance(fields, dict):
            payload.update(fields)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_structured_logging() -> None:
    if os.getenv("LYRA_LOG_FORMAT", "json").strip().lower() != "json":
        return
    root = logging.getLogger()
    if any(getattr(handler, "_lyra_json_handler", False) for handler in root.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())
    handler._lyra_json_handler = True  # type: ignore[attr-defined]
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(os.getenv("LYRA_LOG_LEVEL", "INFO").upper())


def _labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    encoded = ",".join(f'{key}="{_escape(value)}"' for key, value in sorted(labels))
    return "{" + encoded + "}"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
