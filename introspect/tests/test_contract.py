"""The public surface of :mod:`introspect`: dispatch, argument rules, no hidden drivers."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest

import introspect

from . import fixtures as fx
from .test_postgres import Replay


class SurfaceTestCase(unittest.TestCase):
    def test_all_exports_exist(self):
        missing = [name for name in introspect.__all__ if not hasattr(introspect, name)]
        self.assertEqual([], missing)

    def test_documented_entry_points_are_callable(self):
        for name in ("pull", "validate", "assert_valid", "render", "render_statements",
                     "read_sqlite", "read_postgres", "detect_dialect", "make_fetch"):
            self.assertTrue(callable(getattr(introspect, name)), name)

    def test_constants(self):
        self.assertEqual(1, introspect.CONTRACT_VERSION)
        self.assertEqual("_bloodflow_migrations", introspect.MIGRATIONS_TABLE)
        self.assertEqual(frozenset({introspect.MIGRATIONS_TABLE, "_bloodflow_backfill_progress"}), introspect.EXCLUDED_TABLES)
        self.assertEqual(("sqlite", "postgres"),
                         (introspect.DIALECT_SQLITE, introspect.DIALECT_POSTGRES))
        self.assertEqual(("primary", "unique", "explicit"),
                         (introspect.ORIGIN_PRIMARY, introspect.ORIGIN_UNIQUE, introspect.ORIGIN_EXPLICIT))


class DriverIndependenceTestCase(unittest.TestCase):
    """psycopg3 is optional: the package must import and work with the stdlib alone."""

    def test_importing_introspect_loads_no_driver(self):
        script = textwrap.dedent(
            """
            import sys
            sys.path.insert(0, {path!r})
            import introspect
            drivers = {{"psycopg", "psycopg2", "asyncpg", "pg8000", "pgdb", "mysql",
                       "pymysql", "MySQLdb", "cx_Oracle", "oracledb", "pyodbc", "sqlalchemy"}}
            print(sorted(name.split(".")[0] for name in sys.modules if name.split(".")[0] in drivers))
            """
        ).format(path=os.path.dirname(os.path.dirname(os.path.abspath(introspect.__file__))))
        result = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True)
        self.assertEqual("", result.stderr)
        self.assertEqual([], eval(result.stdout.strip()))
        self.assertEqual("", result.stderr)

    def test_package_source_never_imports_a_driver(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(introspect.__file__)))
        offenders = []
        for name in sorted(os.listdir(root)):
            if not name.endswith(".py") or name.startswith("test"):
                continue
            with open(os.path.join(root, name), encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    stripped = line.strip()
                    if stripped.startswith(("#", '"""')) or "import" not in stripped:
                        continue
                    for driver in ("psycopg", "asyncpg", "sqlalchemy", "pymysql"):
                        if driver in stripped:
                            offenders.append(f"{name}:{number}: {stripped}")
        self.assertEqual([], offenders)

    def test_sqlite_works_with_the_standard_library_only(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        conn = sqlite3.connect(os.path.join(tmp.name, "stdlib.db"))
        self.addCleanup(conn.close)
        conn.executescript(fx.SQLITE_DDL)
        conn.commit()
        self.assertTrue(introspect.pull(conn)["tables"])


class PullDispatchTestCase(unittest.TestCase):
    def test_no_arguments(self):
        with self.assertRaises(introspect.UnsupportedConnectionError):
            introspect.pull()

    def test_fetch_without_dialect(self):
        with self.assertRaises(introspect.UnsupportedConnectionError) as caught:
            introspect.pull(fetch=lambda sql, params: [])
        self.assertIn("dialect is required", str(caught.exception))

    def test_unknown_dialect_name(self):
        with self.assertRaises(introspect.UnsupportedConnectionError):
            introspect.pull(dialect="mysql", fetch=lambda sql, params: [])

    def test_unknown_connection_type(self):
        with self.assertRaises(introspect.UnsupportedConnectionError) as caught:
            introspect.pull(object())
        self.assertIn("dialect", str(caught.exception))

    def test_explicit_dialect_accepts_any_execute_object(self):
        executed = []

        class Executor:
            """Duck-typed DB-API object: no sqlite3 or psycopg in its type."""

            def execute(self, sql, params=()):
                executed.append(sql)
                if "pragma_database_list" in sql:
                    return iter([("main",)])
                return iter(())

        document = introspect.pull(Executor(), dialect="sqlite")
        self.assertEqual({"dialect": "sqlite", "tables": []}, document)
        self.assertTrue(executed)
        self.assertIn("SELECT", executed[0])

    def test_driver_exceptions_are_wrapped(self):
        class Broken:
            def execute(self, sql, params=()):
                raise RuntimeError("connection reset by peer")

        with self.assertRaises(introspect.CatalogReadError) as caught:
            introspect.pull(Broken(), dialect="postgres")
        self.assertIn("connection reset by peer", str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, RuntimeError)


class DialectDetectionTestCase(unittest.TestCase):
    def test_sqlite_connection(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        conn = sqlite3.connect(os.path.join(tmp.name, "detect.db"))
        self.addCleanup(conn.close)
        self.assertEqual("sqlite", introspect.detect_dialect(conn))
        self.assertEqual("sqlite", introspect.detect_dialect(conn.cursor()))

    @staticmethod
    def fake(module, name="Conn"):
        return type(name, (), {"__module__": module, "execute": lambda self, sql, params=(): iter(())})()

    def test_psycopg_connection(self):
        self.assertEqual("postgres", introspect.detect_dialect(self.fake("psycopg")))

    def test_pysqlite_counts_as_sqlite(self):
        self.assertEqual("sqlite", introspect.detect_dialect(self.fake("pysqlite3")))

    def test_async_connections_are_rejected(self):
        for module, name in (
            ("psycopg", "AsyncConnection"),
            ("psycopg_async", "Connection"),
            ("asyncpg", "Pool"),
        ):
            with self.subTest(module=module, name=name):
                with self.assertRaises(introspect.UnsupportedConnectionError) as caught:
                    introspect.detect_dialect(self.fake(module, name))
                self.assertIn("asynchronous", str(caught.exception).lower())

    def test_make_fetch_matches_pull(self):
        adapter = introspect.make_fetch(self.fake("psycopg"))
        self.assertEqual("postgres", adapter.dialect)
        with self.assertRaises(introspect.UnsupportedConnectionError):
            introspect.make_fetch()


class ContractShapeTestCase(unittest.TestCase):
    """The shape a caller of ``pull`` is guaranteed, per PLAN.md scope 15."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = sqlite3.connect(os.path.join(self.tmp.name, "shape.db"))
        self.addCleanup(self.conn.close)
        self.conn.executescript(fx.SQLITE_DDL)
        self.conn.commit()

    def test_required_keys_are_present(self):
        document = introspect.pull(self.conn)
        self.assertEqual({"dialect", "tables"}, set(document))
        for entry in document["tables"]:
            self.assertTrue({"name", "columns", "primaryKey", "indexes", "foreignKeys"} <= set(entry))
            for column in entry["columns"]:
                self.assertTrue({"name", "type", "nullable", "default"} <= set(column))
                self.assertIsInstance(column["name"], str)
                self.assertIsInstance(column["type"], str)
                self.assertIsInstance(column["nullable"], bool)
                self.assertTrue(column["default"] is None or isinstance(column["default"], str))
            self.assertIsInstance(entry["primaryKey"], list)
            self.assertIsInstance(entry["indexes"], list)
            self.assertIsInstance(entry["foreignKeys"], list)

    def test_postgres_document_has_the_same_required_keys(self):
        document = introspect.pull(dialect="postgres", fetch=Replay())
        for entry in document["tables"]:
            self.assertTrue({"name", "columns", "primaryKey", "indexes", "foreignKeys"} <= set(entry))
            for column in entry["columns"]:
                self.assertTrue({"name", "type", "nullable", "default"} <= set(column))

    def test_migrations_table_is_always_excluded(self):
        recorded = [row[1] for row in fx.SQLITE_DDL.split("\n") if "_bloodflow_migrations" in row]
        self.assertTrue(recorded)  # the fixture really creates it
        for exclude in (None, set(), {"posts"}, introspect.EXCLUDED_TABLES):
            names = [entry["name"] for entry in introspect.pull(self.conn, exclude=exclude)["tables"]]
            self.assertNotIn(introspect.MIGRATIONS_TABLE, names)
            self.assertNotIn("sqlite_sequence", names)
            if exclude != {"posts"}:
                self.assertIn("posts", names)
        replayed = introspect.pull(dialect="postgres", fetch=Replay(), exclude=None)
        self.assertNotIn(introspect.MIGRATIONS_TABLE, [entry["name"] for entry in replayed["tables"]])

    def test_each_pull_returns_fresh_objects(self):
        first = introspect.pull(self.conn)
        second = introspect.pull(self.conn)
        self.assertEqual(first, second)
        first["tables"][0]["name"] = "mutated"
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
