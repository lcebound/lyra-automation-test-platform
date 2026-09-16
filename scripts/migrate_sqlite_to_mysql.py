from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import and_, create_engine, select
from sqlalchemy.engine import Connection, Engine


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.storage.schema import TABLES_BY_NAME, metadata, platform_migrations  # noqa: E402


PLATFORM_TABLES = (
    "test_cases",
    "test_case_categories",
    "test_case_execution_configs",
    "test_case_runs",
    "performance_samples",
    "deleted_seed_test_cases",
    "devices",
    "runtime_tasks",
    "performance_baselines",
    "performance_baseline_candidates",
    "schema_migrations",
    "ci_pipelines",
    "ci_test_plans",
    "ci_pipeline_stages",
    "ci_device_leases",
    "execution_jobs",
    "execution_resource_leases",
    "agent_tasks",
    "agent_tool_calls",
    "agent_case_drafts",
)
MIGRATION_VERSION = "20260714_sqlite_to_mysql_v1"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def backup_sqlite(source: Path, destination: Path) -> dict[str, Any]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True) as source_db:
        with sqlite3.connect(destination) as backup_db:
            source_db.backup(backup_db)
    with sqlite3.connect(f"file:{destination.as_posix()}?mode=ro", uri=True) as check_db:
        integrity = check_db.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise RuntimeError(f"Backup integrity check failed for {source}: {integrity}")
    return {
        "source": str(source.resolve()),
        "backup": str(destination.resolve()),
        "bytes": destination.stat().st_size,
        "sha256": sha256(destination),
        "integrity": integrity,
    }


def sqlite_tables(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def read_rows(connection: sqlite3.Connection, table_name: str) -> list[dict[str, Any]]:
    connection.row_factory = sqlite3.Row
    return [dict(row) for row in connection.execute(f'SELECT * FROM "{table_name}"')]


def primary_key(table_name: str) -> tuple[str, ...]:
    table = TABLES_BY_NAME[table_name]
    return tuple(column.name for column in table.primary_key.columns)


def row_key(row: dict[str, Any], keys: tuple[str, ...]) -> tuple[Any, ...]:
    return tuple(row[key] for key in keys)


def comparable(row: dict[str, Any], columns: set[str]) -> dict[str, Any]:
    return {key: row.get(key) for key in sorted(columns) if key in row}


def migrate_rows(
    target: Connection,
    table_name: str,
    rows: list[dict[str, Any]],
    conflict_policy: str,
) -> dict[str, Any]:
    table = TABLES_BY_NAME[table_name]
    table_columns = set(table.c.keys())
    keys = primary_key(table_name)
    inserted = identical = overwritten = kept = 0
    source_keys: list[tuple[Any, ...]] = []

    for source_row in rows:
        values = {key: value for key, value in source_row.items() if key in table_columns}
        key = row_key(values, keys)
        source_keys.append(key)
        predicate = and_(*(table.c[name] == values[name] for name in keys))
        existing = target.execute(select(table).where(predicate)).mappings().first()
        if existing is None:
            target.execute(table.insert().values(**values))
            inserted += 1
            continue
        existing_values = comparable(dict(existing), set(values))
        source_values = comparable(values, set(values))
        if existing_values == source_values:
            identical += 1
            continue
        if conflict_policy == "fail":
            raise RuntimeError(
                f"Conflicting target row in {table_name} for primary key {key}; "
                "nothing from this transaction was committed"
            )
        if conflict_policy == "source-wins":
            target.execute(table.update().where(predicate).values(**values))
            overwritten += 1
        else:
            kept += 1

    verified = 0
    for source_row, key in zip(rows, source_keys, strict=True):
        values = {name: value for name, value in source_row.items() if name in table_columns}
        predicate = and_(*(table.c[name] == key[index] for index, name in enumerate(keys)))
        target_row = target.execute(select(table).where(predicate)).mappings().first()
        if target_row is None:
            raise RuntimeError(f"Verification failed: {table_name} primary key {key} is missing")
        if conflict_policy != "target-wins" and comparable(dict(target_row), set(values)) != comparable(values, set(values)):
            raise RuntimeError(f"Verification failed: {table_name} primary key {key} differs")
        verified += 1

    target_count = target.execute(select(table)).mappings().all()
    if len(target_count) < len(rows):
        raise RuntimeError(
            f"Verification failed: {table_name} target has {len(target_count)} rows, source has {len(rows)}"
        )
    return {
        "source_rows": len(rows),
        "target_rows": len(target_count),
        "inserted": inserted,
        "identical": identical,
        "overwritten": overwritten,
        "target_kept": kept,
        "verified": verified,
    }


def migrate(
    platform_db: Path,
    agent_db: Path,
    database_url: str,
    backup_root: Path,
    conflict_policy: str,
    skip_if_applied: bool = False,
) -> dict[str, Any]:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = backup_root / f"mysql-migration-{stamp}"
    report: dict[str, Any] = {
        "migration": MIGRATION_VERSION,
        "started_at": utc_now(),
        "target": database_url.split("@")[-1],
        "conflict_policy": conflict_policy,
        "backups": [],
        "tables": {},
    }
    target_engine: Engine = create_engine(database_url, pool_pre_ping=True, pool_recycle=1800)
    if target_engine.dialect.name != "mysql":
        raise RuntimeError("Migration target must be MySQL")
    metadata.create_all(target_engine)
    if skip_if_applied:
        with target_engine.connect() as target:
            applied = target.execute(
                select(platform_migrations.c.version).where(
                    platform_migrations.c.version == MIGRATION_VERSION
                )
            ).first()
        if applied is not None:
            target_engine.dispose()
            return {
                **report,
                "finished_at": utc_now(),
                "status": "already_applied",
                "message": "Verified migration marker exists; source SQLite files were left untouched.",
            }

    report["backups"].append(backup_sqlite(platform_db, backup_dir / "platform.db"))
    if agent_db.exists():
        report["backups"].append(backup_sqlite(agent_db, backup_dir / "agent_tasks.sqlite3"))

    platform_source = sqlite3.connect(f"file:{platform_db.as_posix()}?mode=ro", uri=True)
    agent_source = (
        sqlite3.connect(f"file:{agent_db.as_posix()}?mode=ro", uri=True)
        if agent_db.exists()
        else None
    )
    try:
        available = sqlite_tables(platform_source)
        with target_engine.begin() as target:
            for table_name in PLATFORM_TABLES:
                if table_name not in available:
                    report["tables"][table_name] = {"source_rows": 0, "status": "source_table_absent"}
                    continue
                report["tables"][table_name] = migrate_rows(
                    target,
                    table_name,
                    read_rows(platform_source, table_name),
                    conflict_policy,
                )

            if agent_source is not None and "agent_tasks" in sqlite_tables(agent_source):
                report["tables"]["agent_orchestrator_tasks"] = migrate_rows(
                    target,
                    "agent_orchestrator_tasks",
                    read_rows(agent_source, "agent_tasks"),
                    conflict_policy,
                )

            details = json.dumps(report["tables"], ensure_ascii=False, sort_keys=True)
            existing_marker = target.execute(
                select(platform_migrations).where(platform_migrations.c.version == MIGRATION_VERSION)
            ).mappings().first()
            if existing_marker is None:
                target.execute(
                    platform_migrations.insert().values(
                        version=MIGRATION_VERSION,
                        applied_at=utc_now(),
                        details=details,
                    )
                )
            else:
                target.execute(
                    platform_migrations.update()
                    .where(platform_migrations.c.version == MIGRATION_VERSION)
                    .values(applied_at=utc_now(), details=details)
                )
    finally:
        platform_source.close()
        if agent_source is not None:
            agent_source.close()
        target_engine.dispose()

    report["finished_at"] = utc_now()
    report["status"] = "verified"
    report_path = backup_dir / "migration-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["report_path"] = str(report_path.resolve())
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely migrate Lyra platform SQLite records to MySQL")
    parser.add_argument("--platform-db", type=Path, default=ROOT / "data" / "platform.db")
    parser.add_argument(
        "--agent-db",
        type=Path,
        default=ROOT / "LyraTestAgent" / "generated" / "state" / "agent_tasks.sqlite3",
    )
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL", ""))
    parser.add_argument("--backup-root", type=Path, default=ROOT / "data" / "backups")
    parser.add_argument(
        "--conflict",
        choices=("fail", "source-wins", "target-wins"),
        default="fail",
    )
    parser.add_argument("--skip-if-applied", action="store_true")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("DATABASE_URL is required through the environment or --database-url")
    if not args.platform_db.exists():
        parser.error(f"SQLite source does not exist: {args.platform_db}")
    result = migrate(
        args.platform_db.resolve(),
        args.agent_db.resolve(),
        args.database_url,
        args.backup_root.resolve(),
        args.conflict,
        args.skip_if_applied,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
