"""Local and remote runs must agree, and the application may write its own rows."""

from __future__ import annotations

from d1kit import (
    DEFAULT_HISTORY_TABLE,
    MigrationHistory,
    SqliteDatabase,
    apply_plan,
    plan_source,
    table_names,
)
from d1kit.testing import migration

from ._support import NoNetworkCase

USERS = "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL);"
SEED = """INSERT INTO users (email) VALUES ('a@example.com');
INSERT INTO users (email) VALUES ('b@example.com');"""
VIEW = """-- d1kit: group=reporting
CREATE VIEW active_users AS SELECT id FROM users;"""
REPORT = "-- d1kit: group=reporting\nCREATE INDEX users_id ON users (id);"

FILES = [
    ("0001_users.sql", USERS),
    ("0002_seed.sql", SEED),
    ("0003_view.sql", VIEW),
    ("0004_index.sql", REPORT),
]


def snapshot(db, history) -> tuple[object, object]:
    return (
        tuple(sorted(table_names(db))),
        tuple(
            (r.name, r.order_no, r.checksum, r.statements, r.group_name, r.source)
            for r in history.records()
        ),
    )


class LocalRemoteParityTest(NoNetworkCase):
    def test_same_plan_same_result(self) -> None:
        local_db = self.local()
        local_history = MigrationHistory(local_db, clock=lambda: "2026-01-01T00:00:00+00:00")
        local_source = self.migrations(FILES, journal=False)
        local_plan = plan_source(local_source, local_history)
        self.assertEqual(
            [len(step.migrations) for step in local_plan.steps], [1, 1, 2],
            "the two grouped files share one transaction",
        )
        local_report = apply_plan(local_plan, local_db, local_history)

        server = self.make_server()
        remote_db = self.make_remote(server)
        remote_history = MigrationHistory(remote_db, clock=lambda: "2026-01-01T00:00:00+00:00")
        remote_source = self.migrations(FILES, journal=False)
        remote_plan = plan_source(remote_source, remote_history, for_d1=True)
        self.assertEqual(
            [len(step.migrations) for step in remote_plan.steps], [1, 1, 2]
        )
        remote_report = apply_plan(remote_plan, remote_db, remote_history)

        self.assertTrue(local_report.ok and remote_report.ok)
        self.assertEqual(local_report.applied_names, remote_report.applied_names)
        self.assertEqual(snapshot(local_db, local_history), snapshot(remote_db, remote_history))
        # grouped files share one batch; the two standalone files each get one
        self.assertEqual(server.batch_calls, 3)

    def test_row_content_matches_on_both_targets(self) -> None:
        local_db = self.local()
        local_history = MigrationHistory(local_db)
        apply_plan(
            plan_source(self.migrations(FILES, journal=False), local_history),
            local_db,
            local_history,
        )
        server = self.make_server()
        remote_db = self.make_remote(server)
        remote_history = MigrationHistory(remote_db)
        apply_plan(
            plan_source(self.migrations(FILES, journal=False), remote_history, for_d1=True),
            remote_db,
            remote_history,
        )
        local_rows = local_db.all("SELECT email FROM users ORDER BY email")
        remote_rows = server.rows("SELECT email FROM users ORDER BY email")
        self.assertEqual(local_rows, remote_rows)
        self.assertEqual(
            [r["email"] for r in local_rows], ["a@example.com", "b@example.com"]
        )


class ApplicationWritesItsOwnRowsTest(NoNetworkCase):
    """``write_rows=False``: the migration file inserts into history itself."""

    def setUp(self) -> None:
        super().setUp()
        self.db: SqliteDatabase = self.local()
        # The application's own bootstrap created the table.
        self.db.exec([(
            f"CREATE TABLE {DEFAULT_HISTORY_TABLE} ("
            "name TEXT PRIMARY KEY, checksum TEXT NOT NULL, applied_at TEXT NOT NULL);",
            (),
        )])
        self.history = MigrationHistory(
            self.db, ownership="application", write_rows=False,
            clock=lambda: "2026-01-01T00:00:00+00:00",
        )

    def test_app_sql_insert_is_verified_after_apply(self) -> None:
        probe = migration("0001_a", "CREATE TABLE a (x INTEGER);")
        own_row = (
            "INSERT INTO _bloodflow_migrations (name, checksum, applied_at) "
            f"VALUES ('0001_a', '{probe.checksum}', '2026-01-01T00:00:00+00:00');"
        )
        source = self.migrations(
            [("0001_a.sql", probe.statements[0] + ";\n" + own_row)], journal=False
        )
        plan = plan_source(source, self.history)
        self.assertEqual(len(plan.steps[0].statements), 2, "no extra INSERT from d1kit")
        report = apply_plan(plan, self.db, self.history)
        self.assertTrue(report.ok)
        self.assertEqual([r.name for r in self.history.records()], ["0001_a"])

    def test_missing_app_row_is_caught_by_post_verification(self) -> None:
        # The file forgets its history INSERT: the migration lands, but the row
        # does not, so verification has to fail instead of pretending success.
        source = self.migrations([("0001_a.sql", "CREATE TABLE a (x INTEGER);")], journal=False)
        plan = plan_source(source, self.history)
        from d1kit import MigrationApplier

        with self.assertRaises(Exception) as caught:
            MigrationApplier(self.db, self.history).apply(plan)
        self.assertIn("absent from", str(caught.exception))
        self.assertIn("a", table_names(self.db))


class IdempotentRerunTest(NoNetworkCase):
    def test_replaying_an_already_applied_file_is_a_no_op(self) -> None:
        db = self.local()
        history = MigrationHistory(db)
        source = self.migrations([("0001_users.sql", USERS)], journal=False)
        apply_plan(plan_source(source, history), db, history)
        second = plan_source(source, history)
        self.assertTrue(second.is_empty)
        report = apply_plan(second, db, history)
        self.assertEqual(report.applied_names, ())
        self.assertEqual(len(history.records()), 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
