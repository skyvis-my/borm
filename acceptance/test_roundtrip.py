"""Exercise the public migration interfaces with actual Kit snapshots and data."""
from contextlib import contextmanager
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
import snapshots

ROOT = Path(__file__).resolve().parents[1] / "fixtures/upstream"


@contextmanager
def database(dialect):
    if dialect == "sqlite":
        conn = sqlite3.connect(":memory:")
        conn.execute("pragma foreign_keys=on")
    else:
        dsn = os.environ["BLOODFLOW_TEST_DSN"]
        if not dsn.startswith("host=/tmp/bloodflow-pg."):
            raise RuntimeError("Use tools/with-postgres for this test")
        conn = psycopg.connect(dsn, autocommit=True)
    try:
        yield conn
    finally:
        conn.close()


class RoundTrip(unittest.TestCase):
    def test_import(self):
        for dialect in ("sqlite", "postgresql"):
            for version in ("stable", "rc"):
                with self.subTest(dialect=dialect, version=version):
                    file, = (ROOT / version / dialect).rglob("*snapshot.json")
                    model = json.loads(snapshots.dumps(snapshots.load(file)))
                    self.assertEqual(model, snapshots.load(ROOT / version / dialect).to_dict())
                    table, = model["tables"]
                    self.assertEqual(table["name"], "notices")
                    self.assertEqual(table["primaryKey"]["columns"], ["id"])
                    columns = {c["name"]: c for c in table["columns"]}
                    self.assertEqual(set(columns), {"id", "title", "detail", "priority"})
                    self.assertFalse(columns["title"]["nullable"])
                    self.assertTrue(columns["detail"]["nullable"])
                    self.assertEqual(str(columns["priority"]["default"]), "0")
                    self.assertEqual(table["indexes"][0]["name"], "notices_title")
                    self.assertEqual(model, snapshots.loads(json.dumps(model)).to_dict())

    def test_lifecycle(self):
        for dialect in ("sqlite", "postgresql"):
            with self.subTest(dialect=dialect), database(dialect) as conn, tempfile.TemporaryDirectory() as temp:
                directory = Path(temp)
                file, = (ROOT / "stable" / dialect).rglob("*snapshot.json")
                model = json.loads(snapshots.dumps(snapshots.load(file)))
                rc = snapshots.load(ROOT / "rc" / dialect).to_dict()
                self.assertEqual(diff.plan(model, rc), [])
                self.assertEqual(diff.plan(rc, model), [])
                steps = diff.plan(dict(dialect=model["dialect"], tables=[]), model)
                self.assertTrue(steps)
                self.assertFalse(any(step["destructive"] for step in steps))
                bootstrap = directory / "0001_create.sql"
                bootstrap.write_text("\n".join(s["sql"].rstrip(";") + ";" for s in steps))
                migrate.apply(conn, directory)
                self.assertEqual(diff.plan(introspect.pull(conn), rc), [])
                conn.execute("INSERT INTO notices (id, title) VALUES (1, 'keep')")
                conn.commit()
                upgrade = directory / "0002_upgrade.sql"
                upgrade.write_text("ALTER TABLE notices ADD COLUMN displayed integer DEFAULT 1;")
                self.assertEqual(len(migrate.apply(conn, directory).applied), 1)
                self.assertFalse(migrate.apply(conn, directory).changed)
                self.assertTrue(migrate.status(conn, directory).up_to_date)
                self.assertEqual(conn.execute("SELECT title,priority,displayed FROM notices").fetchall(),
                                 [("keep", 0, 1)])
                live = introspect.pull(conn)
                self.assertEqual([t["name"] for t in live["tables"]], ["notices"])
                self.assertEqual(diff.plan(live, live), [])
                conn.commit()
                broken = directory / "0003_recover.sql"
                broken.write_text("CREATE TABLE recovered (id integer);\nINSERT INTO missing VALUES (1);")
                with self.assertRaises(migrate.MigrationFailureError):
                    migrate.apply(conn, directory)
                conn.rollback()
                self.assertEqual([t["name"] for t in introspect.pull(conn)["tables"]], ["notices"])
                conn.commit()
                broken.write_text("CREATE TABLE recovered (id integer);")
                migrate.apply(conn, directory)
                self.assertIn("recovered", [t["name"] for t in introspect.pull(conn)["tables"]])
                conn.commit()
                upgrade.write_text("SELECT 1;")
                with self.assertRaises(migrate.ChecksumDriftError):
                    migrate.apply(conn, directory)
