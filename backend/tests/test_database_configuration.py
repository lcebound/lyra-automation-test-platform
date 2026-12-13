from __future__ import annotations

import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from unittest.mock import patch

from sqlalchemy.exc import OperationalError

from app.database import Database, create_engine_from_url


class DatabaseConfigurationTests(unittest.TestCase):
    def test_timed_transaction_commits_and_rolls_back_without_leaking_connections(self):
        with TemporaryDirectory() as temp_dir:
            database = Database.for_sqlite(Path(temp_dir) / "transactions.db")
            try:
                with database.connect() as conn:
                    conn.execute("CREATE TABLE transaction_probe (n INTEGER)")
                self.assertTrue(conn._connection.closed)
                with self.assertRaisesRegex(RuntimeError, "rollback"):
                    with database.connect() as conn:
                        conn.execute("INSERT INTO transaction_probe VALUES (1)")
                        raise RuntimeError("rollback")
                self.assertTrue(conn._connection.closed)
                with database.connect() as conn:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM transaction_probe").fetchone()[0], 0)
                    conn.execute("INSERT INTO transaction_probe VALUES (2)")
                with database.connect() as conn:
                    self.assertEqual(conn.execute("SELECT n FROM transaction_probe").fetchone()[0], 2)
                self.assertTrue(conn._connection.closed)
            finally:
                database.engine.dispose()

    def test_mysql_pool_size_is_configurable_and_bounded(self) -> None:
        with patch.dict("os.environ", {"LYRA_DB_POOL_SIZE": "17"}):
            engine = create_engine_from_url(
                "mysql+pymysql://user:password@127.0.0.1:3306/platform"
            )
        try:
            self.assertEqual(engine.pool.size(), 17)
        finally:
            engine.dispose()

        with patch.dict("os.environ", {"LYRA_DB_POOL_SIZE": "9999"}):
            bounded = create_engine_from_url(
                "mysql+pymysql://user:password@127.0.0.1:3306/platform"
            )
        try:
            self.assertEqual(bounded.pool.size(), 200)
        finally:
            bounded.dispose()

    def test_sqlite_connections_enable_durability_and_integrity_pragmas(self) -> None:
        with TemporaryDirectory() as temp_dir:
            engine = create_engine_from_url(
                f"sqlite:///{Path(temp_dir, 'reliable.db').as_posix()}"
            )
            try:
                with engine.connect() as connection:
                    self.assertEqual(connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one(), 1)
                    self.assertEqual(connection.exec_driver_sql("PRAGMA journal_mode").scalar_one(), "wal")
                    self.assertEqual(connection.exec_driver_sql("PRAGMA synchronous").scalar_one(), 2)
                    self.assertEqual(connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one(), 30000)
            finally:
                engine.dispose()

    def test_schema_initialization_retries_transient_connection_failure(self) -> None:
        with TemporaryDirectory() as temp_dir:
            database = Database.for_sqlite(Path(temp_dir) / "retry.db")
            transient = OperationalError("initialize", {}, RuntimeError("database unavailable"))
            with (
                patch("app.database.apply_schema_migrations", side_effect=[transient, []]) as apply,
                patch("app.database.time.sleep") as wait,
                patch.dict(
                    "os.environ",
                    {"LYRA_DB_STARTUP_ATTEMPTS": "2", "LYRA_DB_STARTUP_RETRY_SECONDS": "0.05"},
                ),
            ):
                database.initialize_schema()

            self.assertEqual(apply.call_count, 2)
            wait.assert_called_once_with(0.05)

    def test_schema_initialization_runs_once_under_concurrency(self) -> None:
        with TemporaryDirectory() as temp_dir:
            database = Database.for_sqlite(Path(temp_dir) / "once.db")
            calls = 0

            def initialize(_engine):
                nonlocal calls
                calls += 1
                sleep(0.02)
                return []

            with patch("app.database.apply_schema_migrations", side_effect=initialize):
                with ThreadPoolExecutor(max_workers=8) as executor:
                    list(executor.map(lambda _index: database.initialize_schema(), range(16)))

            self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
