"""Exercise schema shapes shared by the CLI, snapshots and catalog reader."""
import sqlite3
import unittest

import diff
from diff.typenorm import canonical_type


class Interchange(unittest.TestCase):
    def test_temporal_precision(self):
        for spelling, canonical in (
            ("timestamp(6) with time zone", "timestamptz(6)"),
            ("timestamp(3) without time zone", "timestamp(3)"),
            ("time(2) with time zone[]", "timetz(2)[]"),
        ):
            self.assertEqual(canonical_type("postgresql", spelling), canonical)

    def test_mixed_case_and_foreign_key_round_trip(self):
        parent = {"name": "users", "primaryKey": ["id"],
                  "columns": [{"name": "id", "type": "text", "nullable": False}]}
        child = {"name": "orders", "columns": [
            {"name": "userId", "type": "text"},
            {"name": "amount", "type": "integer", "default": 0},
        ], "foreignKeys": [{"columns": ["userId"], "table": "users", "foreignColumns": ["id"]}]}
        before = {"dialect": "sqlite", "tables": [parent, child]}
        after = {"dialect": "sqlite", "tables": [parent, {
            **child, "columns": [child["columns"][0], {"name": "amount", "type": "integer", "default": "0"}],
            "foreignKeys": [{"columns": ["userId"], "referencedTable": "users",
                             "referencedColumns": ["id"], "onUpdate": "NO_ACTION", "onDelete": "NO ACTION"}],
        }]}
        self.assertEqual(diff.plan(before, after), [])
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(diff.to_sql(diff.plan({"dialect": "sqlite", "tables": []}, before)))
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO users VALUES (NULL)")

    def test_keyword_literal_is_data(self):
        def model(value):
            return {"dialect": "sqlite", "tables": [{"name": "notes", "columns": [
                {"name": "body", "type": "text", "default": value}]}]}
        text = model({"literal": "CURRENT_TIMESTAMP"})
        self.assertTrue(diff.plan(text, model({"expr": "CURRENT_TIMESTAMP"})))
        self.assertTrue(diff.plan(text, model({"literal": "current_timestamp"})))
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(diff.to_sql(diff.plan({"dialect": "sqlite", "tables": []}, text)))
        db.execute("INSERT INTO notes DEFAULT VALUES")
        self.assertEqual(db.execute("SELECT body FROM notes").fetchone(), ("CURRENT_TIMESTAMP",))
