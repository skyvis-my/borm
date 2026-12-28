"""`bloodflow drift` - live database versus the expected state."""

from __future__ import annotations

import unittest

from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


def pair_schema() -> dict:
    """Two tables whose DDL the diff double really emits (no foreign key)."""
    return core_schema("sqlite", [
        mocks.users_table(),
        mocks.make_table("logs", columns=[mocks.column("id", "text", nullable=False),
                                         mocks.column("level", "text", nullable=False, default="info")],
                        primary_key=["id"]),
    ])


class DriftTests(ProjectTestCase):
    def setUp(self):
        super().setUp()
        self.set_schema(pair_schema())
        self.generate("core")
        self.assert_ok(self.run_cli("migrate"))

    def test_an_up_to_date_database_has_no_drift(self):
        payload = self.assert_ok(self.run_cli("drift"))
        self.assertEqual("drift", payload["command"])
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["drift"])
        self.assertEqual("snapshot", payload["against"])
        self.assertEqual(str(self.path("migrations", "meta", "0000_snapshot.json")), payload["expectedOrigin"])
        self.assertEqual(2, payload["databaseTables"])
        self.assertEqual(2, payload["expectedTables"])
        self.assertEqual([], payload["missingInDatabase"])
        self.assertEqual([], payload["extraInDatabase"])
        self.assertEqual([], payload["repair"])
        self.assertEqual([], payload["reverse"])
        self.assertEqual([], payload["structural"])
        self.assertEqual(["bloodflow_migrations"], payload["excluded"])
        self.assertEqual({"missing": 0, "extra": 0},
                         {side: payload["summary"][side]["steps"] for side in ("missing", "extra")})
        self.assertIn("no drift: database matches the expected schema", self.run_text("drift").stdout)

    def test_a_table_the_migrations_never_made_is_drift(self):
        self.exec_sql('create table "audit" ("id" text not null)')
        result = self.run_cli("drift")
        self.assertEqual(4, result.code)
        payload = result.payload
        self.assertTrue(payload["drift"])
        self.assertFalse(payload["ok"])
        self.assertEqual([], payload["missingInDatabase"])
        self.assertEqual(["audit"], payload["extraInDatabase"])
        self.assertEqual(["- table audit"], payload["structural"])
        self.assertIn('drop table "audit"', payload["repair"][0]["sql"])
        self.assertTrue(payload["repair"][0]["destructive"])
        self.assertIn('create table "audit"', payload["reverse"][0]["sql"])
        self.assertFalse(payload["reverse"][0]["destructive"])
        self.assertEqual({"missing": 1, "extra": 1},
                         {side: payload["summary"][side]["steps"] for side in ("missing", "extra")})

    def test_a_missing_table_is_drift_too(self):
        self.exec_sql('drop table "logs"')
        result = self.run_cli("drift")
        self.assertEqual(4, result.code)
        payload = result.payload
        self.assertEqual(["logs"], payload["missingInDatabase"])
        self.assertEqual([], payload["extraInDatabase"])
        self.assertIn('create table "logs"', payload["repair"][0]["sql"])
        self.assertEqual("+ table logs", payload["structural"][0])

    def test_a_column_added_by_hand_is_drift(self):
        self.exec_sql('alter table "users" add column "nickname" text')
        payload = self.run_cli("drift").payload
        self.assertTrue(payload["drift"])
        # Same table on both sides, so only the name-level report and the plan carry it.
        self.assertEqual([], payload["missingInDatabase"])
        self.assertEqual([], payload["extraInDatabase"])
        self.assertEqual(["users: -nickname"], payload["structural"])
        self.assertIn('alter table "users" drop column "nickname"', payload["repair"][0]["sql"])
        self.assertIn('alter table "users" add column "nickname" text', payload["reverse"][0]["sql"])

    def test_zero_on_drift_keeps_the_exit_code_clean(self):
        self.exec_sql('create table "audit" ("id" text)')
        payload = self.assert_ok(self.run_cli("drift", "--zero-on-drift"))
        self.assertTrue(payload["drift"])
        self.assertTrue(payload["ok"])

    def test_against_schema(self):
        payload = self.assert_ok(self.run_cli("drift", "--against", "schema"))
        self.assertEqual("project schema", payload["expectedOrigin"])
        self.assertFalse(payload["drift"])
        self.exec_sql('create table "audit" ("id" text)')
        result = self.run_cli("drift", "--against", "schema")
        self.assertEqual(4, result.code)
        self.assertEqual(["audit"], result.payload["extraInDatabase"])
        self.assertIn('drop table "audit"', result.payload["repair"][0]["sql"])

    def test_against_schema_follows_the_schema_files(self):
        self.set_schema(core_schema("sqlite", [mocks.users_table()]))
        result = self.run_cli("drift", "--against", "schema")
        self.assertEqual(4, result.code)
        self.assertEqual(["logs"], result.payload["extraInDatabase"])
        self.assertIn('drop table "logs"', result.payload["repair"][0]["sql"])

    def test_against_replay_builds_a_scratch_database(self):
        payload = self.assert_ok(self.run_cli("drift", "--against", "replay"))
        self.assertEqual("replayed migrations", payload["expectedOrigin"])
        self.assertFalse(payload["drift"])
        self.assertEqual(str(self.db_path), payload["connection"]["target"])

    def test_against_replay_finds_hand_changes(self):
        self.exec_sql('alter table "users" add column "nickname" text')
        result = self.run_cli("drift", "--against", "replay")
        self.assertEqual(4, result.code)
        self.assertEqual(["users: -nickname"], result.payload["structural"])
        self.assertIn('drop column "nickname"', result.payload["repair"][0]["sql"])

    def test_against_replay_reports_a_migration_that_cannot_run(self):
        self.write("migrations/0001_extra.sql", 'insert into "nope" values (1);\n')
        self.journal_extra_entry("0001_extra")
        result = self.run_cli("drift", "--against", "replay")
        self.assertEqual(1, result.code)
        self.assertIn("replay of 0001_extra.sql failed", result.payload["error"])
        self.assertIn("does not build a usable database", result.payload["hint"])

    def test_against_replay_needs_migration_files(self):
        for path in self.path("migrations").glob("*.sql"):
            path.unlink()
        self.write("migrations/meta/_journal.json", {"version": "7", "dialect": "sqlite", "entries": []})
        result = self.run_cli("drift", "--against", "replay")
        self.assertEqual(3, result.code)
        self.assertIn("has no migration files", result.payload["error"])

    def test_no_snapshot_yet_is_an_error_with_directions(self):
        self.path("migrations", "meta", "0000_snapshot.json").unlink()
        result = self.run_cli("drift")
        self.assertEqual(1, result.code)
        self.assertIn("no snapshot in", result.payload["error"])
        self.assertIn("--against schema|replay", result.payload["hint"])

    def test_the_migrations_directory_can_be_overridden(self):
        payload = self.assert_ok(self.run_cli("drift", "--against", "replay", "-d", "migrations"))
        self.assertFalse(payload["drift"])

    def test_a_missing_database_is_an_error(self):
        result = self.run_cli("drift", "--db-url", str(self.path("nope.db")))
        self.assertEqual(1, result.code)
        self.assertIn("database file not found", result.payload["error"])

    def test_silent_introspection_is_an_error(self):
        self.modules["introspect"].pull = lambda conn: None
        result = self.run_cli("drift")
        self.assertEqual(3, result.code)
        self.assertIn("introspect.pull() returned nothing", result.payload["error"])

    def test_text_output(self):
        text = self.run_text("drift").stdout
        self.assertIn("drift check %s vs %s" % (self.db_path, self.path("migrations", "meta",
                                                                       "0000_snapshot.json")), text)
        self.assertIn("excluded: bloodflow_migrations (migration bookkeeping)", text)
        self.assertIn("no drift: database matches the expected schema", text)

    def test_text_output_for_drift(self):
        self.exec_sql('create table "audit" ("id" text)', 'drop table "logs"')
        text = self.run_text("drift").stdout
        self.assertIn("  DRIFT FOUND", text)
        self.assertIn("  missing in database: logs", text)
        self.assertIn("  extra in database: audit", text)
        self.assertIn("  repair (database -> expected): 2 step(s)", text)
        self.assertIn("  reverse (expected -> database): 2 step(s)", text)
        self.assertIn('drop table "audit"', text)
        self.assertIn("[DESTRUCTIVE]", text)
        self.assertIn("  name level:", text)
        self.assertIn("+ table logs", text)

    def journal_extra_entry(self, tag: str) -> None:
        entries = self.journal_entries()
        entries.append({"idx": len(entries), "version": "7", "when": 1, "tag": tag, "breakpoints": False,
                        "dialect": "sqlite"})
        self.write("migrations/meta/_journal.json",
                   {"version": "7", "dialect": "sqlite", "entries": entries})


class DriftD1Tests(ProjectTestCase):
    """A d1 project is still checkable against a local sqlite file, but never replayed blind."""

    def setUp(self):
        super().setUp()
        config = self.read_json("bloodflow.json")
        config["dialect"] = "d1"
        self.write("bloodflow.json", config)
        self.set_schema(core_schema("d1", [mocks.users_table()]))
        self.generate("users")

    def test_a_local_sqlite_file_can_be_drift_checked(self):
        self.assert_ok(self.run_cli("migrate"))
        payload = self.assert_ok(self.run_cli("drift"))
        self.assertFalse(payload["drift"])
        self.assertEqual(["bloodflow_migrations"], payload["excluded"])

    def test_replay_is_refused(self):
        self.assert_ok(self.run_cli("migrate"))
        result = self.run_cli("drift", "--against", "replay")
        self.assertEqual(1, result.code)
        self.assertIn("replay is not supported for d1", result.payload["error"])
        self.assertIn("scopes 10 and 16", result.payload["hint"])

    def test_any_other_url_still_refuses_to_pretend(self):
        result = self.run_cli("drift", "--db-url", "postgresql://user@localhost/db")
        self.assertEqual(1, result.code)
        self.assertIn("D1 has no local CLI connection", result.payload["error"])


if __name__ == "__main__":
    unittest.main()
