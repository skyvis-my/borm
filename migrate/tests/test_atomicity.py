"""Rollback and atomicity of a single migration unit."""

from __future__ import annotations

import sqlite3

import migrate
from migrate.errors import MigrationFailureError

from ._sandbox import SQLiteCase, history, history_ids, rows, table_exists, write_file

BASE = "0001_logs.sql"
BROKEN = "0002_broken.sql"
AFTER = "0003_after.sql"

TREE = {
    BASE: "CREATE TABLE logs (msg TEXT NOT NULL);\n",
    BROKEN: (
        "CREATE TABLE never (id INTEGER PRIMARY KEY);\n"
        "INSERT INTO logs (msg) VALUES ('half way');\n"
        "SELECT * FROM missing_table;\n"
    ),
    AFTER: "CREATE TABLE never_ran (id INTEGER);\n",
}


class Rollback(SQLiteCase):
    def test_failing_migration_rolls_back_its_ddl_and_dml(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(TREE)
        with self.assertRaises(MigrationFailureError) as ctx:
            migrate.apply(conn, dir_)

        err = ctx.exception
        self.assertEqual(err.migration_id, "0002_broken")
        self.assertEqual(err.statement_index, 2)
        self.assertEqual(err.line, 3)
        self.assertIn("missing_table", str(err.cause))

        # The completed file stays applied.
        self.assertEqual(history_ids(conn, "applied"), ["0001_logs"])
        self.assertTrue(table_exists(conn, "logs"))
        # The failing file left nothing behind.
        self.assertFalse(table_exists(conn, "never"))
        self.assertEqual(rows(conn, "SELECT count(*) FROM logs")[0][0], 0)
        # And the engine stopped instead of continuing down the list.
        self.assertFalse(table_exists(conn, "never_ran"))
        self.assertEqual(history_ids(conn, "applied"), ["0001_logs"])

    def test_failure_is_recorded_with_reason_and_no_pending_row(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(TREE)
        with self.assertRaises(MigrationFailureError):
            migrate.apply(conn, dir_)
        rows_ = history(conn)
        self.assertEqual(len(rows_), 2)
        failed = [r for r in rows_ if r["status"] == "failed"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["migration_id"], "0002_broken")
        self.assertIn("no such table", failed[0]["error"])
        self.assertEqual(failed[0]["attempts"], 1)
        self.assertIsNone(failed[0]["applied_at"])
        # A transactional unit leaves no 'pending' row: the record rolled back with it.
        self.assertEqual([r for r in rows_ if r["status"] == "pending"], [])

    def test_failed_transactional_migration_is_retried_by_the_next_apply(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {
                BASE: "CREATE TABLE logs (msg TEXT NOT NULL);",
                BROKEN: "INSERT INTO logs (msg) VALUES ('ran');\nSELECT * FROM gate;\n",
            }
        )
        with self.assertRaises(MigrationFailureError):
            migrate.apply(conn, dir_)
        self.assertEqual(rows(conn, "SELECT count(*) FROM logs")[0][0], 0)

        # The operator supplies the missing dependency out of band and runs again.
        conn.isolation_level = None
        conn.execute("CREATE TABLE gate (id INTEGER)")
        result = migrate.apply(conn, dir_)
        self.assertEqual([r.migration_id for r in result.applied], ["0002_broken"])
        self.assertEqual(rows(conn, "SELECT msg FROM logs"), [("ran",)])

        row = next(r for r in history(conn) if r["migration_id"] == "0002_broken")
        self.assertEqual(row["status"], "applied")
        self.assertEqual(row["attempts"], 2)
        self.assertIsNone(row["error"])

    def test_retry_does_not_repeat_an_applied_file(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {
                "0001_a.sql": "CREATE TABLE counters (n INTEGER PRIMARY KEY);",
                "0002_b.sql": "INSERT INTO counters VALUES (1); SELECT * FROM nope;",
            }
        )
        with self.assertRaises(MigrationFailureError):
            migrate.apply(conn, dir_)
        write_file(dir_, "0002_b.sql", "INSERT INTO counters VALUES (1);\n")
        migrate.apply(conn, dir_)
        self.assertEqual(rows(conn, "SELECT n FROM counters ORDER BY n"), [(1,)])

    def test_data_only_failure_rolls_back(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {
                "0001_a.sql": "CREATE TABLE t (id INTEGER PRIMARY KEY);",
                "0002_b.sql": (
                    "INSERT INTO t VALUES (1);\n"
                    "INSERT INTO t VALUES (1);\n"  # primary key violation
                ),
            }
        )
        with self.assertRaises(MigrationFailureError):
            migrate.apply(conn, dir_)
        self.assertEqual(rows(conn, "SELECT count(*) FROM t")[0][0], 0)
        self.assertEqual(history(conn)[1]["status"], "failed")

    def test_semicolon_in_a_string_does_not_shift_statement_numbering(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {
                "0001_a.sql": (
                    "-- header\nCREATE TABLE t (id TEXT);\n"
                    "INSERT INTO t VALUES ('a;b');\n"
                    "INSERT INTO t VALUES (1, 2);\n"  # wrong column count: fails
                )
            }
        )
        with self.assertRaises(MigrationFailureError) as ctx:
            migrate.apply(conn, dir_)
        self.assertEqual(ctx.exception.statement_index, 2)
        self.assertEqual(ctx.exception.line, 4)
        self.assertEqual(ctx.exception.statement, "INSERT INTO t VALUES (1, 2)")

    def test_quoted_semicolon_is_one_statement(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {"0001_a.sql": "CREATE TABLE t (id TEXT);\nINSERT INTO t VALUES ('a;b');\n"}
        )
        migrate.apply(conn, dir_)
        self.assertEqual(rows(conn, "SELECT id FROM t"), [("a;b",)])

    def test_dialect_error_is_preserved_as_cause(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": "SELECT * FROM nope;"})
        with self.assertRaises(MigrationFailureError) as ctx:
            migrate.apply(conn, dir_)
        self.assertIsInstance(ctx.exception.cause, sqlite3.OperationalError)


if __name__ == "__main__":
    import unittest

    unittest.main()
