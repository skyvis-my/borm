"""The ``_bloodflow_migrations`` history table, against a disposable SQLite file."""

from __future__ import annotations

from d1kit import (
    DEFAULT_HISTORY_TABLE,
    HISTORY_COLUMNS,
    MigrationHistory,
    MigrationSource,
    migrations_from_strings,
    quote_identifier,
    table_names,
)
from d1kit.errors import ConfigurationError, HistorySchemaError
from d1kit.testing import migration

from ._support import NoNetworkCase

HOSTILE_NAME = "0001_'; DROP TABLE users; --"


class IdentifierTest(NoNetworkCase):
    def test_valid_names_are_quoted(self) -> None:
        self.assertEqual(quote_identifier("_bloodflow_migrations"), '"_bloodflow_migrations"')

    def test_injection_attempts_are_refused(self) -> None:
        for bad in (
            'orders"; DROP TABLE users; --',
            "a b",
            "1leading",
            "",
            "tbl/column",
            "tbl'x",
        ):
            with self.subTest(bad=bad), self.assertRaises(ConfigurationError):
                quote_identifier(bad)

    def test_history_rejects_bad_table_name(self) -> None:
        with self.assertRaises(ConfigurationError):
            MigrationHistory(self.local(), table="bad name; DROP TABLE x")


class ManagedHistoryTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = self.local()
        self.history = MigrationHistory(self.db, clock=lambda: "2026-01-01T00:00:00+00:00")

    def test_defaults_to_bloodflow_migrations(self) -> None:
        self.assertEqual(self.history.table_name, DEFAULT_HISTORY_TABLE)
        self.assertEqual(self.history.ownership, "managed")

    def test_absent_table_reads_as_empty(self) -> None:
        self.assertFalse(self.history.exists())
        self.assertEqual(self.history.records(), ())
        self.assertEqual(self.history.latest_order(), 0)
        self.assertEqual(self.history.columns(), ())

    def test_columns_are_seen_after_creation(self) -> None:
        # The empty read above must not be cached: creation happens later, inside
        # the first migration batch, and the INSERT has to know the columns exist.
        one = migration("0001_init", "CREATE TABLE users (id INTEGER);")
        self.db.exec(self.history.ensure_table_statements() + self.history.insert_statements(one))
        self.assertTrue(self.history.exists())
        self.assertEqual(self.history.columns(), HISTORY_COLUMNS)
        rows = self.history.records()
        self.assertEqual([r.name for r in rows], ["0001_init"])
        self.assertEqual(rows[0].applied_at, "2026-01-01T00:00:00+00:00")
        self.assertEqual(rows[0].checksum, one.checksum)
        self.assertEqual(rows[0].statements, 1)
        self.assertEqual(rows[0].source, "managed")

    def test_ensure_table_is_idempotent(self) -> None:
        statements = self.history.ensure_table_statements()
        self.db.exec(statements)
        self.db.exec(statements)
        self.assertEqual(sorted(table_names(self.db)), [DEFAULT_HISTORY_TABLE])

    def test_duplicate_name_is_refused_rather_than_overwritten(self) -> None:
        one = migration("0001_init", "CREATE TABLE users (id INTEGER);")
        self.db.exec(self.history.ensure_table_statements())
        self.db.exec(self.history.insert_statements(one))
        with self.assertRaises(Exception) as caught:
            self.db.exec(self.history.insert_statements(one))
        self.assertIn("UNIQUE constraint", str(caught.exception))
        self.assertEqual(len(self.history.records()), 1)

    def test_insert_is_parameterised(self) -> None:
        tricky = migration(HOSTILE_NAME, "SELECT 1;")
        sql, params = self.history.insert_statements(tricky)[0]
        self.assertNotIn(HOSTILE_NAME[5:], sql)
        self.assertIn("?", sql)
        self.db.exec(self.history.ensure_table_statements() + self.history.insert_statements(tricky))
        self.assertEqual([r.name for r in self.history.records()], [HOSTILE_NAME])
        self.assertEqual(table_names(self.db), {DEFAULT_HISTORY_TABLE})

    def test_has_and_by_name(self) -> None:
        one, two = migrations_from_strings(
            [("0001_a", "CREATE TABLE a (x);"), ("0002_b", "CREATE TABLE b (x);")]
        )
        self.db.exec(
            self.history.ensure_table_statements()
            + self.history.insert_statements(one)
            + self.history.insert_statements(two)
        )
        self.assertTrue(self.history.has("0001_a"))
        self.assertFalse(self.history.has("0003_c"))
        self.assertEqual(self.history.latest_order(), 2)
        self.assertEqual(sorted(self.history.by_name()), ["0001_a", "0002_b"])

    def test_delete_statements(self) -> None:
        one = migration("0001_a", "SELECT 1;")
        self.db.exec(self.history.ensure_table_statements() + self.history.insert_statements(one))
        self.db.exec(self.history.delete_statements(["0001_a"]))
        self.assertEqual(self.history.records(), ())

    def test_managed_mode_never_validates_against_the_application(self) -> None:
        self.assertEqual(self.history.validate(), [])

    def test_count_statement(self) -> None:
        self.db.exec(self.history.ensure_table_statements())
        self.db.exec(self.history.insert_statements(migration("0001_a", "SELECT 1;")))
        sql, params = self.history.count_statements()
        self.assertEqual(self.db.all(sql, params)[0]["total"], 1)


class ApplicationOwnedHistoryTest(NoNetworkCase):
    """The application created the table; d1kit must not issue DDL and must adapt."""

    DDL = (
        "CREATE TABLE _bloodflow_migrations ("
        "  name TEXT PRIMARY KEY,"
        "  checksum TEXT NOT NULL,"
        "  applied_at TEXT NOT NULL,"
        "  source TEXT NOT NULL DEFAULT 'app',"
        "  batch_id TEXT,"
        "  applied_by TEXT DEFAULT 'app'"
        ");"
    )

    def setUp(self) -> None:
        super().setUp()
        self.db = self.local()
        self.history = MigrationHistory(self.db, ownership="application")

    def test_missing_table_is_a_problem_not_a_ddl(self) -> None:
        problems = self.history.validate()
        self.assertEqual(len(problems), 1)
        self.assertIn("does not exist", problems[0])
        self.assertEqual(self.history.ensure_table_statements(), [])
        self.assertEqual(table_names(self.db), set())

    def test_extra_columns_are_preserved(self) -> None:
        self.db.exec([(self.DDL, ())])
        self.assertEqual(self.history.validate(), [])
        one = migration("0001_a", "CREATE TABLE a (x);")
        self.db.exec(self.history.insert_statements(one, source="app-sql"))
        self.db.exec([("UPDATE _bloodflow_migrations SET batch_id = 'b7' WHERE name = ?",
                       (one.name,))])
        row = self.db.all("SELECT * FROM _bloodflow_migrations")[0]
        self.assertEqual(row["batch_id"], "b7")
        record = self.history.records()[0]
        self.assertEqual(record.name, "0001_a")
        self.assertEqual(record.extra.get("batch_id"), "b7")
        self.assertEqual(record.extra.get("applied_by"), "app")

    def test_missing_required_column_is_reported(self) -> None:
        self.db.exec([("CREATE TABLE _bloodflow_migrations (name TEXT, applied_at TEXT);", ())])
        problems = self.history.validate()
        self.assertEqual(len(problems), 1)
        self.assertIn("'checksum'", problems[0])
        with self.assertRaises(HistorySchemaError):
            self.history.insert_statements(migration("0001_a", "SELECT 1;"))

    def test_write_rows_false_leaves_the_insert_to_app_sql(self) -> None:
        self.db.exec([(self.DDL, ())])
        history = MigrationHistory(self.db, ownership="application", write_rows=False)
        self.assertEqual(history.insert_statements(migration("0001_a", "SELECT 1;")), [])

    def test_records_read_without_order_column(self) -> None:
        self.db.exec([(self.DDL, ())])
        one, two = migrations_from_strings([("0001_a", "SELECT 1;"), ("0002_b", "SELECT 2;")])
        self.db.exec(self.history.insert_statements(one) + self.history.insert_statements(two))
        self.assertEqual([r.name for r in self.history.records()], ["0001_a", "0002_b"])
        self.assertEqual(self.history.latest_order(), 0)

    def test_custom_table_name(self) -> None:
        self.db.exec([(self.DDL.replace("_bloodflow_migrations", "app_schema_version"), ())])
        history = MigrationHistory(self.db, table="app_schema_version", ownership="application")
        self.assertEqual(history.validate(), [])
        one = migration("0001_a", "SELECT 1;")
        self.db.exec(history.insert_statements(one))
        self.assertEqual([r.name for r in history.records()], ["0001_a"])
        self.assertEqual(
            table_names(self.db), {"app_schema_version"}
        )

    def test_source_defaults_to_ownership(self) -> None:
        self.db.exec([(self.DDL, ())])
        self.db.exec(self.history.insert_statements(migration("0001_a", "SELECT 1;")))
        self.assertEqual(self.history.records()[0].source, "application")


class PlanningInputTest(NoNetworkCase):
    def test_source_wrapper_exposes_names_and_lookup(self) -> None:
        source = self.migrations([("0001_a.sql", "SELECT 1;"), ("0002_b.sql", "SELECT 2;")],
                                 journal=False)
        self.assertIsInstance(source, MigrationSource)
        self.assertEqual(source.by_name("0001_a").order_no, 1)
        self.assertIsNone(source.by_name("missing"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
