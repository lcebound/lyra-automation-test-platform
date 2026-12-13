"""Verify completed worker archives, seal streams, then prune raw rows in chunks."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import tempfile

from sqlalchemy import delete, func, select, update

from app.storage.schema import execution_jobs, performance_worker_archives as archives
from app.storage.schema import performance_worker_batches as batches, performance_worker_streams as streams
from app.storage.transaction_retry import TransactionRetryTracker, retry_mysql_deadlock

MAX_LINE = 512 * 1024
PROGRESS_FIELDS = ("session_id", "persisted_batches", "persisted_samples", "expected_batches",
                   "has_final", "first_sequence", "last_sequence")


def _hash_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_hash(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _index_archive(manifest_path, index):
    if manifest_path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("Archive manifest exceeds 2 MiB")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("format_version") != 1 or manifest.get("consistent") is not True
            or manifest.get("delivery_complete") is not True or not isinstance(manifest.get("streams"), list)
            or not manifest["streams"] or any(not isinstance(item, dict) or not isinstance(item.get("stream_id"), str)
                                             for item in manifest["streams"])):
        raise ValueError("Only complete, consistent worker archives can be pruned")
    name = manifest.get("archive")
    if not isinstance(name, str) or Path(name).name != name or name in {".", ".."}:
        raise ValueError("Archive file must belong to its manifest directory")
    archive = (manifest_path.parent / name).resolve()
    if archive.parent != manifest_path.parent or not re.fullmatch(r"[0-9a-f]{64}", str(manifest.get("sha256", ""))):
        raise ValueError("Invalid archive path or checksum")
    if _hash_file(archive) != manifest["sha256"]:
        raise ValueError("Archive checksum does not match")
    index.execute("CREATE TABLE proof (stream TEXT, sequence INTEGER, digest TEXT, job_id TEXT, PRIMARY KEY(stream,sequence))")
    found, count, sample_count = {}, 0, 0
    with gzip.open(archive, "rt", encoding="utf-8") as source:
        while True:
            line = source.readline(MAX_LINE + 2)
            if not line:
                break
            if len(line.encode()) > MAX_LINE + 1:
                raise ValueError("Archive batch exceeds supported message size")
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError("Invalid worker batch in archive")
            stream_id, sequence, job_id = payload.get("stream_id"), payload.get("sequence"), payload.get("job_id")
            if (not isinstance(stream_id, str) or not 1 <= len(stream_id) <= 255
                    or type(sequence) is not int or not 1 <= sequence <= 2147483647
                    or not isinstance(job_id, str) or not 1 <= len(job_id) <= 255
                    or payload.get("session_id") != manifest.get("session_id")
                    or type(payload.get("is_final")) is not bool or not isinstance(payload.get("samples"), list)
                    or len(payload["samples"]) > 50):
                raise ValueError("Invalid worker batch in archive")
            try:
                index.execute("INSERT INTO proof VALUES (?,?,?,?)", (stream_id, sequence, _canonical_hash(payload), job_id))
            except sqlite3.IntegrityError as exc:
                raise ValueError("Archive contains duplicate batch identities") from exc
            state = found.setdefault(stream_id, dict(data=0, samples=0, final=0, expected=None, first=None, last=0, jobs=set()))
            state["jobs"].add(job_id)
            state["samples"] += len(payload["samples"])
            if payload["is_final"]:
                if payload["samples"] or payload.get("expected_batches") != sequence - 1:
                    raise ValueError("Invalid archive final marker")
                state["final"] += 1
                state["expected"] = sequence - 1
            else:
                if not payload["samples"]:
                    raise ValueError("An archive data batch cannot be empty")
                state["data"] += 1
                state["first"] = min(state["first"] or sequence, sequence)
                state["last"] = max(state["last"], sequence)
            count += 1
            sample_count += len(payload["samples"])
    index.commit()
    declared = {item["stream_id"]: item for item in manifest["streams"]}
    if (len(declared) != len(manifest["streams"]) or set(declared) != set(found)
            or count != manifest.get("batches") or sample_count != manifest.get("samples")):
        raise ValueError("Archive contents do not match manifest totals")
    for stream_id, state in found.items():
        item = declared[stream_id]
        if (item.get("complete") is not True or state["final"] != 1 or state["expected"] != state["data"]
                or state["data"] and (state["first"] != 1 or state["last"] != state["expected"])
                or item.get("persisted_batches") != state["data"] or item.get("persisted_samples") != state["samples"]
                or item.get("expected_batches") != state["expected"] or len(state["jobs"]) > 128):
            raise ValueError("Archive stream is incomplete or has inconsistent metadata")
    if _hash_file(archive) != manifest["sha256"]:
        raise ValueError("Archive changed while it was being read")
    return manifest, found


class WorkerTelemetryRetention(TransactionRetryTracker):
    CHUNK_SIZE = 256

    def __init__(self, database):
        self.database = database
        self.database.require_current_schema()  # A maintenance command never runs DDL implicitly.
        self._initialize_transaction_retries()

    def _verify_stream(self, stream_id, proof, index, manifest, cutoff):
        with self.database.engine.connect() as connection:
            state = connection.execute(select(streams).where(streams.c.stream_id == stream_id)).mappings().first()
            if state is None:
                raise ValueError("Archive stream does not exist in this database")
            state = dict(state)
            archived = connection.execute(select(archives).where(archives.c.stream_id == stream_id)).mappings().first()
        if state.get("archived"):
            if not archived or archived["sha256"] != manifest["sha256"]:
                raise ValueError("Sealed stream belongs to a different archive")
            return state
        if (state["session_id"] != manifest["session_id"] or not state["has_final"]
                or state["persisted_batches"] != proof["data"] or state["persisted_samples"] != proof["samples"]
                or state["expected_batches"] != proof["expected"] or state["first_sequence"] != proof["first"]
                or (state["last_sequence"] or 0) != proof["last"]):
            raise ValueError("Database stream no longer matches its archive")
        last, matched = 0, 0
        while True:
            with self.database.engine.connect() as connection:
                rows = connection.execute(select(batches.c.sequence, batches.c.payload, batches.c.job_id, batches.c.received_at)
                    .where(batches.c.stream_id == stream_id, batches.c.sequence > last)
                    .order_by(batches.c.sequence).limit(64)).all()
            if not rows:
                break
            for row in rows:
                archived_row = index.execute("SELECT digest,job_id FROM proof WHERE stream=? AND sequence=?",
                                              (stream_id, row.sequence)).fetchone()
                if archived_row is None or archived_row != (_canonical_hash(json.loads(row.payload)), row.job_id):
                    raise ValueError("Database payload does not match the verified archive")
                received = datetime.fromisoformat(row.received_at)
                if (received if received.tzinfo else received.replace(tzinfo=timezone.utc)) > cutoff:
                    raise ValueError("Raw data is newer than the retention cutoff")
                matched += 1
            last = rows[-1].sequence
        if matched != proof["data"] + 1:
            raise ValueError("Raw batch set does not match the archive")
        with self.database.engine.connect() as connection:
            jobs = connection.execute(select(execution_jobs.c.id, execution_jobs.c.status).where(
                execution_jobs.c.id.in_(sorted(proof["jobs"])))).all()
        if len(jobs) != len(proof["jobs"]) or any(row.status not in {"passed", "failed", "canceled"} for row in jobs):
            raise ValueError("All referenced execution jobs must exist and be terminal")
        return state

    @retry_mysql_deadlock
    def _seal(self, stream_id, snapshot, proof, manifest, manifest_path):
        with self.database.engine.begin() as connection:
            if self.database.dialect == "sqlite":
                connection.execute(update(streams).where(streams.c.stream_id == stream_id).values(archived=streams.c.archived))
            state = connection.execute(select(streams).where(streams.c.stream_id == stream_id).with_for_update()).mappings().one()
            if state["archived"]:
                existing = connection.execute(select(archives.c.sha256).where(archives.c.stream_id == stream_id)).scalar_one()
                if existing != manifest["sha256"]:
                    raise ValueError("Sealed stream belongs to a different archive")
                connection.execute(update(archives).where(archives.c.stream_id == stream_id).values(manifest_path=str(manifest_path)))
                return
            if any(state[key] != snapshot[key] for key in PROGRESS_FIELDS):
                raise ValueError("Stream changed after archive verification")
            jobs = connection.execute(select(execution_jobs.c.status).where(
                execution_jobs.c.id.in_(sorted(proof["jobs"]))).order_by(execution_jobs.c.id).with_for_update()).all()
            if len(jobs) != len(proof["jobs"]) or any(row.status not in {"passed", "failed", "canceled"} for row in jobs):
                raise ValueError("Execution state changed before retention")
            count = connection.execute(select(func.count()).select_from(batches).where(batches.c.stream_id == stream_id)).scalar_one()
            if count != proof["data"] + 1:
                raise ValueError("Raw data changed before retention")
            connection.execute(archives.insert().values(stream_id=stream_id, session_id=state["session_id"],
                manifest_path=str(manifest_path), sha256=manifest["sha256"], expected_batches=count,
                deleted_batches=0, cleanup_complete=0, archived_at=datetime.now(timezone.utc).isoformat()))
            connection.execute(update(streams).where(streams.c.stream_id == stream_id).values(archived=1))

    @retry_mysql_deadlock
    def _delete_chunk(self, stream_id, sha256):
        with self.database.engine.begin() as connection:
            if self.database.dialect == "sqlite":
                connection.execute(update(streams).where(streams.c.stream_id == stream_id).values(archived=streams.c.archived))
            state = connection.execute(select(streams.c.archived).where(streams.c.stream_id == stream_id).with_for_update()).scalar_one()
            archive = connection.execute(select(archives).where(archives.c.stream_id == stream_id)).mappings().one()
            if not state or archive["sha256"] != sha256:
                raise ValueError("Stream is not sealed to this archive")
            ids = connection.execute(select(batches.c.sequence).where(batches.c.stream_id == stream_id)
                .order_by(batches.c.sequence).limit(self.CHUNK_SIZE)).scalars().all()
            if not ids:
                connection.execute(update(archives).where(archives.c.stream_id == stream_id).values(cleanup_complete=1))
                return 0
            removed = connection.execute(delete(batches).where(batches.c.stream_id == stream_id,
                batches.c.sequence.in_(ids))).rowcount
            connection.execute(update(archives).where(archives.c.stream_id == stream_id).values(
                deleted_batches=archives.c.deleted_batches + removed))
            return removed

    def prune(self, manifest_path, *, apply=False, retention_days=7):
        if type(apply) is not bool:
            raise ValueError("apply must be a boolean")
        if type(retention_days) is not int or not 1 <= retention_days <= 3650:
            raise ValueError("Retention must be between 1 and 3650 days")
        path = Path(manifest_path).expanduser().resolve(strict=True)
        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        with tempfile.TemporaryDirectory(prefix="lyra-retention-proof-") as directory, \
             closing(sqlite3.connect(str(Path(directory) / "proof.db"))) as index:
            manifest, proofs = _index_archive(path, index)
            snapshots = {stream: self._verify_stream(stream, proof, index, manifest, cutoff)
                         for stream, proof in sorted(proofs.items())}
            if apply and _hash_file((path.parent / manifest["archive"]).resolve()) != manifest["sha256"]:
                raise ValueError("Archive changed after database verification")
            result = dict(session_id=manifest["session_id"], applied=apply, streams=[])
            for stream_id, proof in sorted(proofs.items()):
                removed = 0
                if apply:
                    self._seal(stream_id, snapshots[stream_id], proof, manifest, path)
                    while True:
                        count = self._delete_chunk(stream_id, manifest["sha256"])
                        removed += count
                        if not count:
                            break
                result["streams"].append(dict(stream_id=stream_id, eligible=True, deleted_now=removed,
                    already_archived=bool(snapshots[stream_id].get("archived"))))
            return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--retention-days", type=int, default=7)
    parser.add_argument("--apply", action="store_true", help="Seal and prune verified old raw batches; default only checks eligibility")
    args = parser.parse_args()
    from app.database import Database
    database = Database(Path(__file__).resolve().parents[2] / "data" / "platform.db")
    try:
        print(json.dumps(WorkerTelemetryRetention(database).prune(args.manifest, apply=args.apply,
            retention_days=args.retention_days), ensure_ascii=False))
    finally:
        database.engine.dispose()


if __name__ == "__main__":
    main()
