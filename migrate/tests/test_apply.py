"""apply() and status() against a real disposable SQLite database."""

from __future__ import annotations

import re
import sqlite3

import migrate
from migrate.errors import MigrationFailureError, UsageError

from ._sandbox import SQLiteCase, history, history_ids, rows, write_file


class Bootstrap(SQLiteCase):
    def setUp(self):
        super().setUp()
        self.dir = self.new_migration_dir(
            {
                "0001_users.sql": (
                    "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL);\n"
                ),
                "0002_admin.sql": "INSERT INTO users (id, email) VALUES (1, 'admin@x.dev');\n",
                "0003_orders.sql": (
                    "CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER "
                    "NOT NULL REFERENCES users(id));\n"
                ),
            }
        )

    def test_history_table_shape(self):
        conn = self.conn()
        migrate.apply(conn, self.dir)
        cols = {r[1] for r in rows(conn, "PRAGMA table_info(_bloodflow_migrations)")}
        self.assertEqual(
            cols,
            {
                "migration_id", "checksum", "status", "kind", "started_at",
                "applied_at", "duration_ms", "attempts", "batch", "error",
            },
        )
        self.assertTrue(migrate.HISTORY_TABLE.startswith("_bloodflow_"))

    def test_files_apply_in_order(self):
        conn = self.conn()
        result = migrate.apply(conn, self.dir)
        self.assertEqual(
            [r.migration_id for r in result.applied],
            ["0001_users", "0002_admin", "0003_orders"],
        )
        self.assertEqual(rows(conn, "SELECT count(*) FROM users")[0][0], 1)
        self.assertEqual(history_ids(conn), ["0001_users", "0002_admin", "0003_orders"])
        self.assertTrue(all(r["status"] == "applied" for r in history(conn)))
        self.assertEqual({r["batch"] for r in history(conn)}, {result.batch})

    def test_checksums_are_recorded_from_files(self):
        conn = self.conn()
        migrate.apply(conn, self.dir)
        recorded = {r["migration_id"]: r["checksum"] for r in history(conn)}
        for mig in migrate.discover(self.dir):
            self.assertEqual(recorded[mig.migration_id], mig.checksum)

    def test_replay_is_a_no_op(self):
        conn = self.conn()
        migrate.apply(conn, self.dir)
        again = migrate.apply(conn, self.dir)
        self.assertEqual(again.applied, [])
        self.assertFalse(again.changed)
        self.assertEqual(sorted(again.skipped), ["0001_users", "0002_admin", "0003_orders"])
        self.assertEqual(len(history(conn)), 3)
        # 0002 inserts a fixed id, so a second execution would violate the primary key.
        self.assertEqual(rows(conn, "SELECT count(*) FROM users")[0][0], 1)

    def test_apply_creates_history_on_an_empty_database(self):
        conn = self.conn()
        self.assertFalse(migrate.status(conn, self.dir).initialized)
        result = migrate.apply(conn, self.dir)
        self.assertEqual(result.batch, 1)
        self.assertTrue(migrate.status(conn, self.dir).initialized)

    def test_empty_directory_is_allowed(self):
        empty = self.new_migration_dir({})
        conn = self.conn()
        result = migrate.apply(conn, empty)
        self.assertEqual(result.applied, [])
        self.assertTrue(migrate.status(conn, empty).up_to_date)

    def test_durations_and_timestamps_are_recorded(self):
        conn = self.conn()
        migrate.apply(conn, self.dir)
        stamp = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+00:00$")
        for row in history(conn):
            self.assertIsInstance(row["duration_ms"], int)
            self.assertGreaterEqual(row["duration_ms"], 0)
            # Fixed width is what makes ORDER BY started_at chronological.
            self.assertRegex(row["started_at"], stamp)
            self.assertRegex(row["applied_at"], stamp)
            self.assertLessEqual(row["started_at"], row["applied_at"])

    def test_incremental_upgrade_only_runs_new_files(self):
        conn = self.conn()
        migrate.apply(conn, self.dir)
        with open(f"{self.dir}/0004_items.sql", "w") as fh:
            fh.write("CREATE TABLE items (sku TEXT PRIMARY KEY);\n")
        result = migrate.apply(conn, self.dir)
        self.assertEqual([r.migration_id for r in result.applied], ["0004_items"])
        self.assertEqual(result.batch, 2)
        batches = {r["migration_id"]: r["batch"] for r in history(conn)}
        self.assertEqual(batches["0001_users"], 1)
        self.assertEqual(batches["0004_items"], 2)

    def test_replay_does_not_advance_recorded_batches(self):
        conn = self.conn()
        migrate.apply(conn, self.dir)
        migrate.apply(conn, self.dir)  # replay must not consume a batch number
        write_file(self.dir, "0004_items.sql", "CREATE TABLE items (sku TEXT PRIMARY KEY);")
        self.assertEqual(migrate.apply(conn, self.dir).batch, 2)
        self.assertEqual(
            {r["migration_id"]: r["batch"] for r in history(conn)},
            {"0001_users": 1, "0002_admin": 1, "0003_orders": 1, "0004_items": 2},
        )

    def test_unsupported_connection_is_rejected(self):
        class Fake:
            def execute(self, *a):
                raise AssertionError

        with self.assertRaises(UsageError):
            migrate.apply(Fake(), self.dir)


class StatusReport(SQLiteCase):
    def test_pending_and_applied(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {"0001_a.sql": "CREATE TABLE a(x);", "0002_b.sql": "CREATE TABLE b(x);"}
        )
        st = migrate.status(conn, dir_)
        self.assertEqual([m.migration_id for m in st.pending], ["0001_a", "0002_b"])
        self.assertEqual(st.applied, [])
        self.assertFalse(st.up_to_date)

        migrate.apply(conn, dir_)
        st = migrate.status(conn, dir_)
        self.assertEqual([m.migration_id for m in st.pending], [])
        self.assertEqual(len(st.applied), 2)
        self.assertTrue(st.up_to_date)
        self.assertFalse(st.needs_recovery)

    def test_status_reports_dialect_and_database(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": "SELECT 1;"})
        st = migrate.status(conn, dir_)
        self.assertEqual(st.dialect, "sqlite")
        self.assertIn("app.db", st.database)
        self.assertIn("sqlite", st.summary())

    def test_status_does_not_create_the_history_table(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": "SELECT 1;"})
        migrate.status(conn, dir_)
        self.assertEqual(
            rows(conn, "SELECT count(*) FROM sqlite_master WHERE name LIKE '_bloodflow%'")[0][0],
            0,
        )

    def test_status_summary_mentions_failure(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": "SELECT * FROM nope;"})
        with self.assertRaises(MigrationFailureError):
            migrate.apply(conn, dir_)
        st = migrate.status(conn, dir_)
        self.assertTrue(st.needs_recovery)
        self.assertIn("failed", st.summary())
        payload = st.to_dict()
        self.assertEqual(payload["failed"][0]["migration_id"], "0001_a")
        self.assertFalse(payload["up_to_date"])


class TransactionalPolicy(SQLiteCase):
    def test_transactional_override_false_still_applies(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": "CREATE TABLE a(x);", "0002_b.sql": "INSERT INTO a VALUES (1);"})
        result = migrate.apply(conn, dir_, transactional=False)
        self.assertEqual(len(result.applied), 2)
        self.assertEqual(rows(conn, "SELECT x FROM a"), [(1,)])

    def test_file_directive_makes_a_migration_non_transactional(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {"0001_a.sql": "-- bloodflow: non_transactional\nCREATE TABLE a(x);\nINSERT INTO a VALUES (1);\n"}
        )
        result = migrate.apply(conn, dir_)
        self.assertEqual(len(result.applied), 1)
        self.assertEqual(history(conn)[0]["status"], "applied")


if __name__ == "__main__":
    unittest.main()
