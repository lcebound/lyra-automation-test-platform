from __future__ import annotations

import json
import base64
import statistics
import time
from datetime import datetime, timezone

from pydantic import BaseModel, Field
from sqlalchemy import select, tuple_

from app.database import Database
from app.services.performance import PerformanceSample
from app.storage.schema import performance_ingest_batches, performance_worker_batches, performance_worker_streams, performance_worker_archives
from app.storage.transaction_retry import TransactionRetryTracker, retry_mysql_deadlock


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


class InvalidPerformanceStream(ValueError):
    """A new batch changes a stream's session or extends an archived stream."""


class PerformanceIngestStore(TransactionRetryTracker):
    def __init__(self, database: Database) -> None:
        self.database = database
        self._initialize_transaction_retries()
        self.database.initialize_schema()

    @retry_mysql_deadlock
    def ingest(self, batch: PerfBatch) -> dict:
        with self.database.engine.begin() as connection:
            existing = connection.execute(
                select(performance_ingest_batches.c.id).where(
                    performance_ingest_batches.c.session_id == batch.session_id,
                    performance_ingest_batches.c.device_id == batch.device_id,
                    performance_ingest_batches.c.batch_time_us == str(batch.batch_time_us),
                )
            ).first()
            self._write_many(connection, [("perf_batch", batch)])
        return {
            "accepted": True,
            "persisted": True,
            "delivery": "database",
            "duplicate": existing is not None,
            "session_id": batch.session_id,
            "frame_count": len(batch.frames),
        }

    @staticmethod
    def _insert_idempotent(connection, table, rows):
        if not rows:
            return
        if connection.dialect.name == "mysql":
            from sqlalchemy.dialects.mysql import insert
            key = list(table.primary_key.columns)[0]
            def statement_for(page):
                return insert(table).values(page).on_duplicate_key_update(**{key.name: key})
        elif connection.dialect.name == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
            def statement_for(page):
                return insert(table).values(page).on_conflict_do_nothing()
        else:
            raise ValueError("Performance delivery supports MySQL and SQLite")
        # Explicit multi-VALUES is intentional. Some PyMySQL/SQLAlchemy SQL
        # forms fall back to one server statement per executemany row. Bound
        # both rows and estimated UTF-8 payload size without splitting the TX.
        page, size = [], 0
        max_rows = min(128, max(1, 900 // len(rows[0]))) if connection.dialect.name == "sqlite" else 128
        for row in rows:
            row_size = sum(len(value.encode("utf-8")) if isinstance(value, str) else 16
                           for value in row.values()) + 128
            if page and (len(page) >= max_rows or size + row_size > 1024 * 1024):
                connection.execute(statement_for(page))
                page, size = [], 0
            page.append(row)
            size += row_size
        if page:
            connection.execute(statement_for(page))

    def _write_many(self, connection, messages):
        perf_rows, worker_rows = [], []
        received_at = datetime.now(timezone.utc).isoformat()
        for kind, batch in messages:
            row = dict(session_id=batch.session_id, device_id=batch.device_id, received_at=received_at,
                       payload=json.dumps(batch.model_dump(exclude_none=True), ensure_ascii=False,
                                          separators=(",", ":"), allow_nan=False))
            if kind == "perf_batch":
                row.update(platform=batch.platform, batch_time_us=str(batch.batch_time_us))
                perf_rows.append(row)
            elif kind == "worker_samples":
                row.update(stream_id=batch.stream_id, sequence=batch.sequence, job_id=batch.job_id, node_id=batch.node_id)
                row.update(is_final=int(batch.is_final), sample_count=len(batch.samples), expected_batches=batch.expected_batches)
                worker_rows.append(row)
            else:
                raise ValueError("Unknown performance message kind")
        self._insert_idempotent(connection, performance_ingest_batches,
            sorted(perf_rows, key=lambda row: (row["session_id"], row["device_id"], row["batch_time_us"])))
        self._write_worker_rows(connection, worker_rows)

    def _write_worker_rows(self, connection, rows):
        if not rows:
            return
        # First-writer-wins for duplicate identities, including within one flush.
        unique = {}
        for row in rows:
            unique.setdefault((row["stream_id"], row["sequence"]), row)
        identities = sorted(unique)
        streams = sorted({key[0] for key in identities})
        first = {}
        for identity in identities:
            first.setdefault(identity[0], unique[identity])
        # These no-op upserts lock streams in a deterministic order *before*
        # inspecting batch keys. All consumer processes use the same lock rows.
        self._insert_idempotent(connection, performance_worker_streams,
            [dict(stream_id=stream, session_id=first[stream]["session_id"]) for stream in streams])
        state_rows = connection.execute(select(performance_worker_streams).where(
            performance_worker_streams.c.stream_id.in_(streams)).order_by(
                performance_worker_streams.c.stream_id).with_for_update()).mappings().all()
        states = {row["stream_id"]: dict(row) for row in state_rows}
        existing = set()
        active_identities = [key for key in identities if not states[key[0]].get("archived")]
        for offset in range(0, len(active_identities), 200):
            existing.update(tuple(row) for row in connection.execute(select(
                performance_worker_batches.c.stream_id, performance_worker_batches.c.sequence).where(
                    tuple_(performance_worker_batches.c.stream_id, performance_worker_batches.c.sequence).in_(
                        active_identities[offset:offset + 200])).with_for_update()))
        new_rows, changed = [], set()
        for identity in identities:
            if identity in existing:
                continue
            row = unique[identity]
            state = states[row["stream_id"]]
            if row["session_id"] != state["session_id"]:
                raise InvalidPerformanceStream("A worker stream cannot change its session")
            if state.get("archived"):
                expected = state["expected_batches"]
                if expected is not None and 1 <= row["sequence"] <= expected + 1:
                    continue  # Complete sealed range is a permanent dedup tombstone.
                raise InvalidPerformanceStream("An archived worker stream cannot accept new sequence numbers")
            state["persisted_samples"] += row["sample_count"]
            if row["is_final"]:
                state["has_final"] = 1
                expected = row["expected_batches"]
                if expected is not None:
                    state["expected_batches"] = max(state["expected_batches"] or 0, expected)
            else:
                state["persisted_batches"] += 1
                state["first_sequence"] = min(state["first_sequence"] or row["sequence"], row["sequence"])
                state["last_sequence"] = max(state["last_sequence"] or 0, row["sequence"])
            changed.add(row["stream_id"])
            new_rows.append(row)
        self._insert_idempotent(connection, performance_worker_batches, new_rows)
        if changed:
            updates = [states[stream] for stream in sorted(changed)]
            table = performance_worker_streams
            if connection.dialect.name == "mysql":
                from sqlalchemy.dialects.mysql import insert
                statement = insert(table).values(updates)
                statement = statement.on_duplicate_key_update(**{
                    column.name: statement.inserted[column.name] for column in table.c if column.name != "stream_id"})
            else:
                from sqlalchemy.dialects.sqlite import insert
                statement = insert(table).values(updates)
                statement = statement.on_conflict_do_update(index_elements=["stream_id"], set_={
                    column.name: statement.excluded[column.name] for column in table.c if column.name != "stream_id"})
            connection.execute(statement)

    def ingest_many(self, messages):
        # Retrying a rolled-back transaction must not reuse an exhausted input
        # generator and ACK an empty second attempt.
        self._ingest_many(tuple(messages))

    @retry_mysql_deadlock
    def _ingest_many(self, messages):
        with self.database.engine.begin() as connection:
            self._write_many(connection, messages)

    def _worker_batches(self, session_id, limit=None):
        if limit is not None:
            return self.worker_batches_page(session_id, limit=limit)["batches"]
        return self.iter_worker_batches(session_id)

    def recent_worker_batches(self, session_id, limit=20):
        return self._worker_batches(session_id, limit=limit)

    def worker_batches_page(self, session_id, *, limit=20, cursor=None, received_after=None, received_before=None):
        if not 1 <= limit <= 1000:
            raise ValueError("Batch page limit must be between 1 and 1000")
        table = performance_worker_batches.c
        clauses = [table.session_id == session_id]
        bounds = []
        for value in (received_after, received_before):
            if value is None:
                bounds.append(None)
                continue
            instant = datetime.fromisoformat(value) if isinstance(value, str) else value
            if not isinstance(instant, datetime) or instant.tzinfo is None:
                raise ValueError("Receive time bounds must include a timezone")
            bounds.append(instant.astimezone(timezone.utc).isoformat())
        after, before = bounds
        if after and before and after >= before:
            raise ValueError("received_after must be before received_before")
        if after:
            clauses.append(table.received_at >= after)
        if before:
            clauses.append(table.received_at < before)
        if cursor:
            try:
                if not isinstance(cursor, str) or len(cursor) > 2048:
                    raise ValueError()
                position = json.loads(base64.b64decode(cursor.encode(), altchars=b"-_", validate=True))
                if (not isinstance(position, list) or len(position) != 6
                        or position[0] != session_id or position[4:] != [after, before]
                        or not isinstance(position[1], str) or len(position[1]) > 64
                        or not isinstance(position[2], str) or not 1 <= len(position[2]) <= 255
                        or type(position[3]) is not int or not 1 <= position[3] <= 2147483647):
                    raise ValueError()
                instant = datetime.fromisoformat(position[1])
                if instant.tzinfo is None or instant.astimezone(timezone.utc).isoformat() != position[1]:
                    raise ValueError()
                clauses.append(tuple_(table.received_at, table.stream_id, table.sequence) < tuple(position[1:4]))
            except (ValueError, TypeError, UnicodeError) as exc:
                raise ValueError("Invalid batch cursor or changed query scope") from exc
        with self.database.engine.connect() as connection:
            rows = connection.execute(select(table.received_at, table.stream_id, table.sequence, table.payload)
                .where(*clauses).order_by(table.received_at.desc(), table.stream_id.desc(), table.sequence.desc())
                .limit(limit + 1)).all()
        next_cursor = None
        if len(rows) > limit:
            rows = rows[:limit]
            last = rows[-1]
            next_cursor = base64.urlsafe_b64encode(json.dumps(
                [session_id, last.received_at, last.stream_id, last.sequence, after, before],
                separators=(",", ":")).encode()).decode()
        return dict(session_id=session_id, batches=[json.loads(row.payload) for row in rows], next_cursor=next_cursor)

    def iter_worker_batches(self, session_id, *, page_size=100, received_after=None, received_before=None):
        cursor = None
        while True:
            page = self.worker_batches_page(session_id, limit=page_size, cursor=cursor,
                received_after=received_after, received_before=received_before)
            yield from page["batches"]
            cursor = page["next_cursor"]
            if cursor is None:
                break

    def worker_delivery_status(self, session_id):
        with self.database.engine.connect() as connection:
            streams = connection.execute(select(performance_worker_streams).where(
                performance_worker_streams.c.session_id == session_id).order_by(
                    performance_worker_streams.c.stream_id)).mappings().all()
        output = []
        for stream in streams:
            expected, count = stream["expected_batches"], int(stream["persisted_batches"])
            complete = bool(stream["has_final"]) and expected is not None and count == expected and (
                not count or (stream["first_sequence"] == 1 and stream["last_sequence"] == expected))
            output.append(dict(stream_id=stream["stream_id"], persisted_batches=count, expected_batches=expected,
                               persisted_samples=int(stream["persisted_samples"]), complete=complete))
        result = dict(session_id=session_id, source="worker_samples", streams=output,
                      complete=bool(output) and all(stream["complete"] for stream in output))
        archived = [stream["stream_id"] for stream in streams if stream.get("archived")]
        if archived:
            result["archived_streams"] = archived
        return result

    def worker_archives(self, session_id):
        with self.database.engine.connect() as connection:
            rows = connection.execute(select(performance_worker_archives).where(
                performance_worker_archives.c.session_id == session_id).order_by(
                    performance_worker_archives.c.stream_id)).mappings().all()
        return [dict(row) for row in rows]

    def samples_for_session(self, session_id: str, wait_for_final_seconds: float = 0.0,
                            *, include_worker_samples: bool = True) -> list[PerformanceSample]:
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
        if include_worker_samples:
            for batch in self._worker_batches(session_id):
                for index, data in enumerate(batch["samples"]):
                    sample = PerformanceSample(**data)
                    metadata = batch.get("sample_metadata") or []
                    if metadata:
                        for key, value in metadata[index].items():
                            setattr(sample, key, value)
                    samples.append(sample)
        return sorted(samples, key=lambda sample: sample.timestamp)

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
