from __future__ import annotations

import json
import statistics
import time
from datetime import datetime, timezone

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.database import Database
from app.services.performance import PerformanceSample
from app.storage.schema import performance_ingest_batches


class PerfFrame(BaseModel):
    fps: float = Field(ge=0, le=1000)
    frame_time_ms: float = Field(gt=0, le=1000)
    game_thread_ms: float | None = Field(default=None, ge=0, le=1000)
    render_thread_ms: float | None = Field(default=None, ge=0, le=1000)
    rhi_thread_ms: float | None = Field(default=None, ge=0, le=1000)
    gpu_frame_ms: float | None = Field(default=None, ge=0, le=1000)
    draw_calls: int | None = Field(default=None, ge=0)
    triangles: int | None = Field(default=None, ge=0)
    timestamp_us: int = Field(gt=0)
    frame_number: int | None = Field(default=None, ge=0)
    file_read_bytes: int | None = Field(default=None, ge=0)
    synchronous_load_count: int | None = Field(default=None, ge=0)
    asset_load_duration_ms: float | None = Field(default=None, ge=0)
    allocation_rate: float | None = Field(default=None, ge=0)
    free_rate: float | None = Field(default=None, ge=0)
    allocation_bytes_rate: float | None = Field(default=None, ge=0)
    load_event_count: int | None = Field(default=None, ge=0)
    load_event_duration_ms: float | None = Field(default=None, ge=0)


class PerfMemory(BaseModel):
    process_rss_mb: float | None = Field(default=None, ge=0)
    process_pss_mb: float | None = Field(default=None, ge=0)
    ue_tracked_memory_mb: float | None = Field(default=None, ge=0)
    system_used_memory_mb: float | None = Field(default=None, ge=0)
    physical_used_mb: float | None = Field(default=None, ge=0)
    physical_total_mb: float | None = Field(default=None, ge=0)
    virtual_used_mb: float | None = Field(default=None, ge=0)
    timestamp_us: int = Field(default=0, ge=0)
    loaded_uobject_count: int | None = Field(default=None, ge=0)


class PerfBatch(BaseModel):
    session_id: str = Field(min_length=1, max_length=255)
    platform: str = Field(min_length=1, max_length=64)
    device_id: str = Field(min_length=1, max_length=255)
    ping_ms: float = Field(default=-1, ge=-1)
    packet_loss_incoming: float = Field(default=-1, ge=-1, le=100)
    packet_loss_outgoing: float = Field(default=-1, ge=-1, le=100)
    packet_rate_incoming: float = Field(default=-1, ge=-1)
    packet_rate_outgoing: float = Field(default=-1, ge=-1)
    packet_size_incoming: float = Field(default=-1, ge=-1)
    packet_size_outgoing: float = Field(default=-1, ge=-1)
    player_count: int = Field(default=0, ge=0)
    pawn_count: int = Field(default=0, ge=0)
    bot_pawn_count: int = Field(default=0, ge=0)
    actor_count: int = Field(default=0, ge=0)
    batch_time_us: int = Field(gt=0)
    is_final: bool = False
    map_name: str | None = Field(default=None, max_length=1024)
    game_phase: str | None = Field(default=None, max_length=255)
    app_foreground: bool | None = None
    temperature_c: float | None = None
    battery_percent: float | None = Field(default=None, ge=0, le=100)
    screen_width: int | None = Field(default=None, ge=0)
    screen_height: int | None = Field(default=None, ge=0)
    quality_profile: str | None = Field(default=None, max_length=128)
    fps_limit: float | None = Field(default=None, ge=0)
    metrics_available: dict[str, bool] = Field(default_factory=dict)
    memory: PerfMemory
    frames: list[PerfFrame] = Field(min_length=1, max_length=600)


class PerformanceIngestStore:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.database.initialize_schema()

    def ingest(self, batch: PerfBatch) -> dict:
        payload = batch.model_dump()
        received_at = datetime.now(timezone.utc).isoformat()
        with self.database.engine.begin() as connection:
            existing = connection.execute(
                select(performance_ingest_batches.c.id).where(
                    performance_ingest_batches.c.session_id == batch.session_id,
                    performance_ingest_batches.c.device_id == batch.device_id,
                    performance_ingest_batches.c.batch_time_us == str(batch.batch_time_us),
                )
            ).first()
            if existing is None:
                connection.execute(performance_ingest_batches.insert().values(
                    session_id=batch.session_id,
                    device_id=batch.device_id,
                    platform=batch.platform,
                    batch_time_us=str(batch.batch_time_us),
                    received_at=received_at,
                    payload=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                ))
        return {
            "accepted": True,
            "duplicate": existing is not None,
            "session_id": batch.session_id,
            "frame_count": len(batch.frames),
        }

    def samples_for_session(self, session_id: str, wait_for_final_seconds: float = 0.0) -> list[PerformanceSample]:
        deadline = time.monotonic() + max(0.0, wait_for_final_seconds)
        rows = []
        while True:
            with self.database.engine.connect() as connection:
                rows = connection.execute(
                    select(performance_ingest_batches.c.payload)
                    .where(performance_ingest_batches.c.session_id == session_id)
                    .order_by(performance_ingest_batches.c.batch_time_us)
                ).all()
            if any(json.loads(row.payload).get("is_final") for row in rows):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        samples: list[PerformanceSample] = []
        for row in rows:
            batch = PerfBatch.model_validate(json.loads(row.payload))
            for frame in batch.frames:
                sampled_at = datetime.fromtimestamp(frame.timestamp_us / 1_000_000, timezone.utc).isoformat()
                sample = PerformanceSample(
                    timestamp=sampled_at,
                    platform=self._platform(batch.platform),
                    source="lyra-test-agent:perf-batch",
                    fps=frame.fps,
                    frame_time_ms=frame.frame_time_ms,
                    cpu_percent=0.0,
                    memory_mb=(
                        batch.memory.process_pss_mb
                        or batch.memory.process_rss_mb
                        or batch.memory.ue_tracked_memory_mb
                        or batch.memory.physical_used_mb
                        or 0.0
                    ),
                    temperature_c=0.0,
                    game_thread_ms=frame.game_thread_ms or 0.0,
                    render_thread_ms=frame.render_thread_ms or 0.0,
                    rhi_thread_ms=frame.rhi_thread_ms or 0.0,
                    gpu_ms=frame.gpu_frame_ms or 0.0,
                    draw_calls=frame.draw_calls or 0,
                    triangles=frame.triangles or 0,
                )
                sample.ping_ms = batch.ping_ms
                sample.packet_loss_incoming = batch.packet_loss_incoming
                sample.packet_loss_outgoing = batch.packet_loss_outgoing
                sample.loaded_uobject_count = batch.memory.loaded_uobject_count
                sample.player_count = batch.player_count
                sample.pawn_count = batch.pawn_count
                sample.bot_pawn_count = batch.bot_pawn_count
                sample.actor_count = batch.actor_count
                samples.append(sample)
        return samples

    def telemetry_for_session(self, session_id: str, wait_for_final_seconds: float = 0.0):
        """Return detector input without converting unavailable measurements to zero."""
        from app.services.performance_faults import TelemetryPoint

        deadline = time.monotonic() + max(0.0, wait_for_final_seconds)
        rows = []
        while True:
            with self.database.engine.connect() as connection:
                rows = connection.execute(
                    select(performance_ingest_batches.c.payload)
                    .where(performance_ingest_batches.c.session_id == session_id)
                    .order_by(performance_ingest_batches.c.batch_time_us)
                ).all()
            if any(json.loads(row.payload).get("is_final") for row in rows):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        output = []
        for row in rows:
            batch = PerfBatch.model_validate(json.loads(row.payload))
            for frame in batch.frames:
                output.append(TelemetryPoint(
                    timestamp_ns=frame.timestamp_us * 1000,
                    frame_number=frame.frame_number,
                    frame_time_ms=frame.frame_time_ms,
                    game_thread_ms=frame.game_thread_ms,
                    render_thread_ms=frame.render_thread_ms,
                    rhi_thread_ms=frame.rhi_thread_ms,
                    gpu_frame_ms=frame.gpu_frame_ms,
                    file_read_bytes=frame.file_read_bytes,
                    synchronous_load_count=frame.synchronous_load_count,
                    asset_load_duration_ms=frame.asset_load_duration_ms,
                    load_event_count=frame.load_event_count,
                    load_event_duration_ms=frame.load_event_duration_ms,
                    allocation_rate=frame.allocation_rate,
                    free_rate=frame.free_rate,
                    allocation_bytes_rate=frame.allocation_bytes_rate,
                    map_name=batch.map_name,
                    game_phase=batch.game_phase,
                    app_foreground=batch.app_foreground,
                    screen_width=batch.screen_width,
                    screen_height=batch.screen_height,
                    quality_profile=batch.quality_profile,
                    fps_limit=batch.fps_limit,
                ))
        return sorted(output, key=lambda item: item.timestamp_ns)

    def resource_telemetry_for_session(self, session_id: str, wait_for_final_seconds: float = 0.0):
        """Return one resource sample per batch using the resource sample's own timestamp."""
        from app.services.performance_faults import ResourceTelemetryPoint

        deadline = time.monotonic() + max(0.0, wait_for_final_seconds)
        rows = []
        while True:
            with self.database.engine.connect() as connection:
                rows = connection.execute(
                    select(performance_ingest_batches.c.payload)
                    .where(performance_ingest_batches.c.session_id == session_id)
                    .order_by(performance_ingest_batches.c.batch_time_us)
                ).all()
            if any(json.loads(row.payload).get("is_final") for row in rows):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        output = []
        for row in rows:
            batch = PerfBatch.model_validate(json.loads(row.payload))
            memory = batch.memory
            timestamp_us = memory.timestamp_us or batch.batch_time_us
            allocation_rates = [frame.allocation_rate for frame in batch.frames if frame.allocation_rate is not None]
            free_rates = [frame.free_rate for frame in batch.frames if frame.free_rate is not None]
            byte_rates = [frame.allocation_bytes_rate for frame in batch.frames if frame.allocation_bytes_rate is not None]
            output.append(ResourceTelemetryPoint(
                timestamp_ns=timestamp_us * 1000,
                process_rss_mb=memory.process_rss_mb or memory.physical_used_mb,
                process_pss_mb=memory.process_pss_mb,
                ue_tracked_memory_mb=memory.ue_tracked_memory_mb,
                system_used_memory_mb=memory.system_used_memory_mb,
                loaded_uobject_count=memory.loaded_uobject_count,
                allocation_rate=statistics.fmean(allocation_rates) if allocation_rates else None,
                free_rate=statistics.fmean(free_rates) if free_rates else None,
                allocation_bytes_rate=statistics.fmean(byte_rates) if byte_rates else None,
                temperature_c=batch.temperature_c,
                battery_percent=batch.battery_percent,
                app_foreground=batch.app_foreground,
            ))
        return sorted(output, key=lambda item: item.timestamp_ns)

    @staticmethod
    def _platform(value: str) -> str:
        lowered = value.lower()
        if "android" in lowered:
            return "android"
        if "server" in lowered:
            return "windows_server"
        return "windows_client"
