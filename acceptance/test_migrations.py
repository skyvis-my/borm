"""Adopt a generated catalog, apply a planned upgrade and verify recovery."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

import psycopg

import diff
import introspect
import migrate


class CatalogMigration(unittest.TestCase):
    def exercise(self, conn, dialect):
        self.addCleanup(conn.close)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        ddl = Path("build/notices.pg.sql" if dialect == "postgres" else "build/notices.sqlite.sql").read_text()
        (folder / "0001_initial.sql").write_text(ddl)
        if dialect == "postgres":
            conn.execute(ddl)
        else:
            conn.executescript(ddl)
        conn.execute("INSERT INTO notices (id, title) VALUES (1, 'kept')")
        conn.commit()
        self.assertEqual(migrate.baseline(conn, folder).baselined, ["0001_initial"])
        target = json.loads(Path("build/notices.json").read_text())
        target["dialect"] = dialect
        target["tables"][0]["columns"].append(
            {"name": "visible", "type": "integer", "nullable": False, "default": 1}
        )
        steps = diff.plan(introspect.pull(conn), target)
        self.assertEqual([s["kind"] for s in steps], ["add_column"])
        self.assertFalse(steps[0]["destructive"])
        conn.commit()
        upgrade = folder / "0002_visible.sql"
        upgrade.write_text(diff.to_sql(steps))
        self.assertTrue(migrate.apply(conn, folder).changed)
        self.assertFalse(migrate.apply(conn, folder).changed)
        self.assertEqual(diff.plan(introspect.pull(conn), target), [])
        self.assertEqual(conn.execute("SELECT title, visible FROM notices").fetchall(), [("kept", 1)])
        conn.commit()
        failure = folder / "0003_retry.sql"
        failure.write_text("CREATE TABLE extra (id integer); INSERT INTO absent VALUES (1);")
        with self.assertRaises(migrate.MigrationFailureError):
            migrate.apply(conn, folder)
        conn.rollback()
        self.assertEqual(diff.plan(introspect.pull(conn), target), [])
        conn.commit()
        failure.write_text("CREATE TABLE extra (id integer);")
        self.assertTrue(migrate.apply(conn, folder).changed)
        self.assertTrue(migrate.status(conn, folder).up_to_date)
        upgrade.write_text("SELECT 1;")
        with self.assertRaises(migrate.ChecksumDriftError):
            migrate.apply(conn, folder)

    def test_sqlite(self):
        self.exercise(sqlite3.connect(":memory:"), "sqlite")

    def test_postgres(self):
        dsn = os.environ["BLOODFLOW_TEST_DSN"]
        if not dsn.startswith("host=/tmp/bloodflow-pg."):
            self.fail("Run through tools/with-postgres")
        self.exercise(psycopg.connect(dsn, autocommit=True), "postgres")
