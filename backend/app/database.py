from __future__ import annotations

import os
import re
import logging
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Connection, CursorResult, Engine, Row
from sqlalchemy.exc import DisconnectionError, OperationalError
from sqlalchemy.pool import NullPool

from app.storage.migrations import MIGRATIONS, apply_schema_migrations
from app.services.telemetry import measure_stage, runtime_metrics


LOGGER = logging.getLogger(__name__)


def database_url(sqlite_path: Path) -> str:
    configured = os.getenv("DATABASE_URL", "").strip()
    return configured or f"sqlite:///{sqlite_path.as_posix()}"


def create_database_engine(sqlite_path: Path) -> Engine:
    url = database_url(sqlite_path)
    options = {"pool_pre_ping": True, "pool_recycle": 1800}
    if url.startswith("sqlite:"):
        options["connect_args"] = {"check_same_thread": False, "timeout": 30}
        options["poolclass"] = NullPool
    engine = create_engine(url, **options)
    if url.startswith("sqlite:"):
        _configure_sqlite_engine(engine, url)
    return engine


def create_sqlite_engine(sqlite_path: Path) -> Engine:
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{sqlite_path.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
        poolclass=NullPool,
    )
    _configure_sqlite_engine(engine, f"sqlite:///{sqlite_path.as_posix()}")
    return engine


class DatabaseRow(Mapping[str, Any]):
    """Mapping row that also keeps sqlite3.Row's integer indexing behavior."""

    def __init__(self, row: Row[Any]) -> None:
        self._keys = tuple(row._mapping.keys())
        self._values = tuple(row)
        self._mapping = dict(zip(self._keys, self._values, strict=True))

    def __getitem__(self, key: str | int) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return self._mapping[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._keys)

    def __len__(self) -> int:
        return len(self._keys)


class DatabaseResult:
    def __init__(self, result: CursorResult[Any]) -> None:
        self._result = result

    @property
    def rowcount(self) -> int:
        return self._result.rowcount

    @property
    def lastrowid(self) -> Any:
        return self._result.lastrowid

    def fetchone(self) -> DatabaseRow | None:
        row = self._result.fetchone()
        return DatabaseRow(row) if row is not None else None

    def fetchall(self) -> list[DatabaseRow]:
        return [DatabaseRow(row) for row in self._result.fetchall()]

    def __iter__(self) -> Iterator[DatabaseRow]:
        for row in self._result:
            yield DatabaseRow(row)


def _replace_qmark_parameters(sql: str, values: Sequence[Any]) -> tuple[str, dict[str, Any]]:
    params: dict[str, Any] = {}
    output: list[str] = []
    quote: str | None = None
    escaped = False
    index = 0
    for character in sql:
        if quote:
            output.append(character)
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = None
            continue
        if character in {"'", '"'}:
            quote = character
            output.append(character)
            continue
        if character == "?":
            if index >= len(values):
                raise ValueError("SQL contains more placeholders than parameter values")
            name = f"p{index}"
            output.append(f":{name}")
            params[name] = values[index]
            index += 1
            continue
        output.append(character)
    if index != len(values):
        raise ValueError("SQL contains fewer placeholders than parameter values")
    return "".join(output), params


_ON_CONFLICT_UPDATE = re.compile(
    r"\s+ON\s+CONFLICT\s*\([^)]*\)\s+DO\s+UPDATE\s+SET\s+(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_INSERT_OR_REPLACE = re.compile(
    r"^\s*INSERT\s+OR\s+REPLACE\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\s*"
    r"\(([^)]+)\)\s*VALUES\s*\(([^)]+)\)\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _mysql_sql(sql: str) -> str:
    replace_match = _INSERT_OR_REPLACE.match(sql)
    if replace_match:
        table, column_list, value_list = replace_match.groups()
        columns = [column.strip() for column in column_list.split(",")]
        assignments = ", ".join(f"{column}=VALUES({column})" for column in columns)
        statement = (
            f"INSERT INTO {table} ({column_list}) VALUES ({value_list}) "
            f"ON DUPLICATE KEY UPDATE {assignments}"
        )
    else:
        statement = sql
    statement = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT IGNORE INTO", statement, flags=re.IGNORECASE)
    conflict = _ON_CONFLICT_UPDATE.search(statement)
    if conflict:
        assignments = re.sub(
            r"\bexcluded\.([A-Za-z_][A-Za-z0-9_]*)\b",
            r"VALUES(\1)",
            conflict.group(1),
            flags=re.IGNORECASE,
        )
        statement = statement[: conflict.start()] + " ON DUPLICATE KEY UPDATE " + assignments
    return statement


class DatabaseConnection:
    def __init__(self, connection: Connection, dialect: str) -> None:
        self._connection = connection
        self.dialect = dialect

    def execute(
        self,
        sql: str,
        parameters: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> DatabaseResult:
        statement = _mysql_sql(sql) if self.dialect == "mysql" else sql
        if parameters is None:
            bound: Mapping[str, Any] = {}
        elif isinstance(parameters, Mapping):
            bound = parameters
        else:
            statement, bound = _replace_qmark_parameters(statement, parameters)
        return DatabaseResult(self._connection.execute(text(statement), bound))


class Database:
    """Shared transactional database used by every backend persistence service."""

    def __init__(self, sqlite_path: Path, url: str | None = None) -> None:
        self.sqlite_path = sqlite_path
        self.engine = create_engine_from_url(url or database_url(sqlite_path), sqlite_path)
        self._schema_guard = threading.Lock()
        self._schema_initialized = False

    @classmethod
    def for_sqlite(cls, path: Path) -> "Database":
        return cls(path, f"sqlite:///{path.as_posix()}")

    @property
    def dialect(self) -> str:
        return self.engine.dialect.name

    def initialize_schema(self) -> None:
        if self._schema_initialized:
            return
        with self._schema_guard:
            if self._schema_initialized:
                return
            attempts = _bounded_env_int("LYRA_DB_STARTUP_ATTEMPTS", 6, 1, 20)
            retry_seconds = _bounded_env_float(
                "LYRA_DB_STARTUP_RETRY_SECONDS", 1.0, 0.05, 30.0
            )
            for attempt in range(1, attempts + 1):
                try:
                    apply_schema_migrations(self.engine)
                    self._schema_initialized = True
                    return
                except (OperationalError, DisconnectionError):
                    if attempt >= attempts:
                        raise
                    self.engine.dispose()
                    delay = min(retry_seconds * (2 ** (attempt - 1)), 10.0)
                    LOGGER.warning(
                        "Database schema initialization failed; retrying in %.2fs (%d/%d)",
                        delay,
                        attempt,
                        attempts,
                    )
                    time.sleep(delay)

    def require_current_schema(self) -> None:
        """A supervised child verifies the parent's migrations without acquiring a DDL lock."""
        with self._schema_guard:
            self._schema_initialized = False
            with self.engine.connect() as connection:
                versions = set(connection.execute(text("SELECT version FROM schema_migrations")).scalars())
            missing = [version for version, _ in MIGRATIONS if version not in versions]
            if missing:
                raise RuntimeError("Database schema is not current; start the API or scheduler to apply migrations: " + ", ".join(missing))
            self._schema_initialized = True

    def columns(self, table: str) -> set[str]:
        return {column["name"] for column in inspect(self.engine).get_columns(table)}

    @contextmanager
    def connect(self) -> Iterator[DatabaseConnection]:
        started = time.perf_counter()
        outcome = "ok"
        try:
            with ExitStack() as stack:
                # Includes checkout/pre-ping and transaction begin; distinct
                # from total transaction duration, never labelled by SQL text.
                with measure_stage("db_connection_acquire"):
                    connection = stack.enter_context(self.engine.begin())
                yield DatabaseConnection(connection, self.dialect)
        except Exception:
            outcome = "error"
            raise
        finally:
            runtime_metrics.observe(
                "lyra_database_operation_duration_seconds",
                time.perf_counter() - started,
                backend=self.dialect,
                operation="transaction",
                outcome=outcome,
            )


def create_engine_from_url(url: str, sqlite_path: Path | None = None) -> Engine:
    options: dict[str, Any] = {
        "pool_pre_ping": True,
        "pool_recycle": _bounded_env_int("LYRA_DB_POOL_RECYCLE_SECONDS", 1800, 60, 86400),
    }
    if url.startswith("sqlite:"):
        if sqlite_path is not None:
            sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        options["connect_args"] = {"check_same_thread": False, "timeout": 30}
        options["poolclass"] = NullPool
    else:
        options["pool_size"] = _bounded_env_int("LYRA_DB_POOL_SIZE", 10, 1, 200)
        options["max_overflow"] = _bounded_env_int("LYRA_DB_MAX_OVERFLOW", 20, 0, 400)
        options["pool_timeout"] = _bounded_env_int("LYRA_DB_POOL_TIMEOUT_SECONDS", 30, 1, 300)
    engine = create_engine(url, **options)
    if url.startswith("sqlite:"):
        _configure_sqlite_engine(engine, url)
    return engine


def _bounded_env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(value, maximum))


def _bounded_env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(value, maximum))


def _configure_sqlite_engine(engine: Engine, url: str) -> None:
    busy_timeout_ms = _bounded_env_int("LYRA_SQLITE_BUSY_TIMEOUT_MS", 30000, 1000, 300000)
    enable_wal = ":memory:" not in url
    wal_guard = threading.Lock()
    wal_configured = False

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
        nonlocal wal_configured
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
            if enable_wal and not wal_configured:
                with wal_guard:
                    if not wal_configured:
                        cursor.execute("PRAGMA journal_mode=WAL")
                        wal_configured = True
            cursor.execute("PRAGMA synchronous=FULL")
        finally:
            cursor.close()


def database_health(engine: Engine) -> dict:
    started = time.perf_counter()
    outcome = "ok"
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception:
        outcome = "error"
        raise
    finally:
        runtime_metrics.observe(
            "lyra_database_operation_duration_seconds",
            time.perf_counter() - started,
            backend=engine.url.get_backend_name(),
            operation="healthcheck",
            outcome=outcome,
        )
    return {"status": "ok", "backend": engine.url.get_backend_name()}
