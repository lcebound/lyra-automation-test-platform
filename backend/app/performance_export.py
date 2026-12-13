"""Export worker samples in bounded pages; never deletes database records."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path


def export_worker_session(store, session_id, output, *, page_size=100):
    if not session_id or len(session_id) > 255:
        raise ValueError("A valid session ID is required")
    if not 1 <= page_size <= 1000:
        raise ValueError("Page size must be between 1 and 1000")
    before = store.worker_delivery_status(session_id)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    partial = output / "worker-batches.jsonl.gz.partial"
    archive = output / "worker-batches.jsonl.gz"
    streams, count, samples = {}, 0, 0
    with gzip.open(partial, "wt", encoding="utf-8", newline="\n") as target:
        for batch in store.iter_worker_batches(session_id, page_size=page_size):
            target.write(json.dumps(batch, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")
            count += 1
            sample_count = len(batch["samples"])
            samples += sample_count
            state = streams.setdefault(batch["stream_id"], dict(persisted_batches=0, persisted_samples=0,
                expected_batches=None, first=None, last=0, final=False))
            state["persisted_samples"] += sample_count
            if batch["is_final"]:
                state["final"] = True
                state["expected_batches"] = max(state["expected_batches"] or 0, batch["expected_batches"])
            else:
                state["persisted_batches"] += 1
                state["first"] = min(state["first"] or batch["sequence"], batch["sequence"])
                state["last"] = max(state["last"], batch["sequence"])
    exported = []
    for stream_id, state in sorted(streams.items()):
        batches, expected = state["persisted_batches"], state["expected_batches"]
        complete = state["final"] and expected is not None and batches == expected and (
            batches == 0 or state["first"] == 1 and state["last"] == expected)
        exported.append(dict(stream_id=stream_id, persisted_batches=batches,
            persisted_samples=state["persisted_samples"], expected_batches=expected, complete=bool(complete)))
    after = store.worker_delivery_status(session_id)
    consistent = before == after and exported == after["streams"]
    digest = hashlib.sha256()
    with partial.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    os.replace(partial, archive)
    manifest = dict(format_version=1, session_id=session_id, exported_at=datetime.now(timezone.utc).isoformat(),
        archive=archive.name, sha256=digest.hexdigest(), batches=count, samples=samples,
        consistent=consistent, delivery_complete=consistent and after["complete"],
        source_deleted=False, streams=exported)
    temporary = output / "manifest.json.partial"
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, output / "manifest.json")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--output", type=Path, required=True, help="New directory; existing output is never overwritten")
    args = parser.parse_args()
    from app.database import Database
    from app.services.performance_ingest import PerformanceIngestStore
    database = Database(Path(__file__).resolve().parents[2] / "data" / "platform.db")
    try:
        # An export must not implicitly migrate a production database.
        database.require_current_schema()
        manifest = export_worker_session(PerformanceIngestStore(database), args.session_id, args.output)
        print(json.dumps(manifest, ensure_ascii=False))
    finally:
        database.engine.dispose()


if __name__ == "__main__":
    main()
