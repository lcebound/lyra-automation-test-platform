from __future__ import annotations

import json
import hashlib
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from sqlalchemy import text

from app.database import Database


class PerformanceBaselineStore:
    COMPARABLE = (
        "avg_fps", "one_percent_low_fps", "p95_frame_time_ms", "p99_frame_time_ms",
        "memory_peak_mb", "memory_delta_mb", "cpu_percent", "temperature_c",
    )

    def __init__(self, database: Database | Path) -> None:
        self.database = database if isinstance(database, Database) else Database.for_sqlite(database)
        self.path = self.database.sqlite_path
        self.engine = self.database.engine
        self.database.initialize_schema()
        with self.engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version VARCHAR(128) NOT NULL PRIMARY KEY,
                    applied_at VARCHAR(64) NOT NULL
                )
            """))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS performance_baselines (
                    scenario_key VARCHAR(512) NOT NULL,
                    device_id VARCHAR(255) NOT NULL,
                    source_run_id VARCHAR(255) NOT NULL,
                    metrics TEXT NOT NULL,
                    created_at VARCHAR(64) NOT NULL,
                    PRIMARY KEY (scenario_key, device_id)
                )
            """))
            migration_params = {
                "version": "001_performance_baseline_candidates",
                "applied_at": datetime.now(timezone.utc).isoformat(),
            }
            conn.execute(
                text("DELETE FROM schema_migrations WHERE version=:version"), migration_params
            )
            conn.execute(text("""
                INSERT INTO schema_migrations(version, applied_at) VALUES (:version, :applied_at)
            """), migration_params)
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS performance_baseline_candidates (
                    run_id VARCHAR(255) NOT NULL PRIMARY KEY,
                    scenario_key VARCHAR(512) NOT NULL,
                    device_id VARCHAR(255) NOT NULL,
                    metrics TEXT NOT NULL,
                    created_at VARCHAR(64) NOT NULL
                )
            """))

    def promote(self, scenario_key: str, device_id: str, run_id: str, summary: dict) -> dict:
        if summary.get("data_quality") in {"synthetic", "unavailable", None}:
            raise ValueError("Synthetic or unavailable performance data cannot become a baseline")
        metrics = summary.get("metrics") or summary.get("standard_summary", {}).get("metrics") or {}
        sample_count = int(metrics.get("sample_count") or summary.get("trace_frame_count") or 0)
        if sample_count < 30:
            raise ValueError(f"At least 30 valid performance frames are required; got {sample_count}")
        if not any(metrics.get(key) is not None for key in self.COMPARABLE):
            raise ValueError("Run has no comparable performance metrics")
        scenario_key = self._contextual_scenario_key(scenario_key, summary)
        params = {
            "scenario_key": scenario_key, "device_id": device_id, "run_id": run_id,
            "metrics": json.dumps(metrics, ensure_ascii=False),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with self.engine.begin() as conn:
            conn.execute(text("DELETE FROM performance_baseline_candidates WHERE run_id=:run_id"), {"run_id": run_id})
            conn.execute(text("""
                INSERT INTO performance_baseline_candidates(run_id, scenario_key, device_id, metrics, created_at)
                VALUES (:run_id, :scenario_key, :device_id, :metrics, :created_at)
            """), params)
            rows = conn.execute(text("""
                SELECT run_id, metrics FROM performance_baseline_candidates
                WHERE scenario_key=:scenario_key AND device_id=:device_id ORDER BY created_at DESC
            """), params).mappings().all()
        if len(rows) < 3:
            return {"status": "collecting", "candidate_count": len(rows), "required_count": 3}
        candidate_metrics = [json.loads(row["metrics"]) for row in rows[:5]]
        metrics = {
            key: round(float(median([item[key] for item in candidate_metrics if item.get(key) is not None])), 3)
            for key in self.COMPARABLE
            if any(item.get(key) is not None for item in candidate_metrics)
        }
        variability = {}
        for key in self.COMPARABLE:
            values = [float(item[key]) for item in candidate_metrics if item.get(key) is not None]
            if len(values) < 2:
                continue
            center = median(values)
            variability[key] = {
                "median_absolute_deviation": round(float(median([abs(value - center) for value in values])), 3),
                "minimum": round(min(values), 3),
                "maximum": round(max(values), 3),
            }
        metrics["_baseline"] = {"candidate_count": len(candidate_metrics), "variability": variability}
        params["metrics"] = json.dumps(metrics, ensure_ascii=False)
        if self.engine.dialect.name == "mysql":
            statement = """
                INSERT INTO performance_baselines(scenario_key, device_id, source_run_id, metrics, created_at)
                VALUES (:scenario_key, :device_id, :run_id, :metrics, :created_at)
                ON DUPLICATE KEY UPDATE source_run_id=VALUES(source_run_id), metrics=VALUES(metrics), created_at=VALUES(created_at)
            """
        else:
            statement = """
                INSERT INTO performance_baselines(scenario_key, device_id, source_run_id, metrics, created_at)
                VALUES (:scenario_key, :device_id, :run_id, :metrics, :created_at)
                ON CONFLICT(scenario_key, device_id) DO UPDATE SET
                    source_run_id=excluded.source_run_id, metrics=excluded.metrics, created_at=excluded.created_at
            """
        with self.engine.begin() as conn:
            conn.execute(text(statement), params)
        return self.get(scenario_key, device_id) or {}

    def get(self, scenario_key: str, device_id: str) -> dict | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                text("SELECT * FROM performance_baselines WHERE scenario_key=:scenario_key AND device_id=:device_id"),
                {"scenario_key": scenario_key, "device_id": device_id},
            ).mappings().first()
        if not row:
            return None
        result = dict(row)
        result["metrics"] = json.loads(result["metrics"])
        return result

    def compare(self, scenario_key: str, device_id: str, summary: dict) -> dict | None:
        scenario_key = self._contextual_scenario_key(scenario_key, summary)
        baseline = self.get(scenario_key, device_id)
        if not baseline:
            return None
        current = summary.get("metrics") or summary.get("standard_summary", {}).get("metrics") or {}
        deltas = {}
        for key in self.COMPARABLE:
            current_value, baseline_value = current.get(key), baseline["metrics"].get(key)
            if current_value is None or baseline_value in {None, 0, 0.0}:
                continue
            deltas[key] = {
                "current": current_value, "baseline": baseline_value,
                "delta": round(float(current_value) - float(baseline_value), 3),
                "delta_percent": round((float(current_value) - float(baseline_value)) / abs(float(baseline_value)) * 100, 2),
            }
            variability = (baseline["metrics"].get("_baseline") or {}).get("variability", {}).get(key, {})
            noise = float(variability.get("median_absolute_deviation") or 0)
            deltas[key]["outside_noise_band"] = abs(deltas[key]["delta"]) > max(noise * 3, abs(float(baseline_value)) * 0.01)
        return {"source_run_id": baseline["source_run_id"], "created_at": baseline["created_at"], "deltas": deltas}

    @staticmethod
    def _contextual_scenario_key(scenario_key: str, summary: dict) -> str:
        environment = summary.get("environment") or {}
        if not environment:
            return scenario_key
        comparable_context = {
            key: environment.get(key)
            for key in (
                "model", "os_version", "os_build", "build_fingerprint", "refresh_rate_hz",
                "gpu", "gpu_driver", "resolution",
            )
            if environment.get(key) not in (None, "")
        }
        if not comparable_context:
            return scenario_key
        digest = hashlib.sha256(
            json.dumps(comparable_context, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:12]
        return f"{scenario_key}|env:{digest}"
