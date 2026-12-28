"""Compare the actual Blood-generated catalog with its exported schema."""
import json
import os
from pathlib import Path
import sqlite3
import unittest

import diff
import introspect


class GeneratedCatalog(unittest.TestCase):
    def check_catalog(self, conn):
        actual = introspect.pull(conn)
        introspect.assert_valid(actual)
        table, = actual["tables"]
        expected, = json.loads(Path("build/notices.json").read_text())["tables"]
        target = {"dialect": actual["dialect"], "tables": [expected]}
        self.assertEqual(diff.plan(actual, target), [])
        self.assertEqual(diff.plan(target, actual), [])
        self.assertEqual(table["name"], expected["name"])
        self.assertEqual(table["primaryKey"], expected["primaryKey"]["columns"])
        self.assertEqual(table["foreignKeys"], expected["foreignKeys"])
        self.assertEqual(len(table["columns"]), len(expected["columns"]))
        pg = actual["dialect"] == "postgres"
        for live, model in zip(table["columns"], expected["columns"], strict=True):
            for key in ("name", "nullable"):
                self.assertEqual(live[key], model[key])
            typ = model["type"]
            if typ == "timestamptz(6)":
                typ = "timestamp(6) with time zone" if pg else "text"
            self.assertEqual(live["type"].lower(), typ)
            self.assertEqual(str(live["default"]).lower(), str(model["default"]).lower())
        indexes = [(i["name"], i["columns"], i["unique"]) for i in table["indexes"]
                   if i["origin"] == "explicit"]
        self.assertEqual(indexes, [(i["name"], [c["column"] for c in i["columns"]], i["unique"])
                                   for i in expected["indexes"]])

    def test_generated_sqlite(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript(Path("build/notices.sqlite.sql").read_text())
        self.check_catalog(conn)

    def test_generated_postgres(self):
        import psycopg
        with psycopg.connect(os.environ["BLOODFLOW_TEST_DSN"]) as conn:
            self.check_catalog(conn)
