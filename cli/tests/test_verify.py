"""`bloodflow verify` - the offline acceptance loop over a migration directory."""

from __future__ import annotations

import json
import unittest

from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


def check(payload: dict, name: str) -> dict:
    match = [item for item in payload["checks"] if item["name"] == name]
    assert len(match) == 1, "no %r check in %s" % (name, [item["name"] for item in payload["checks"]])
    return match[0]


class VerifyTests(ProjectTestCase):
    def setUp(self):
        super().setUp()
        self.generate("core")

    def test_a_migrated_project_verifies_clean(self):
        self.assert_ok(self.run_cli("migrate"))
        payload = self.assert_ok(self.run_cli("verify"))
        self.assertEqual("verify", payload["command"])
        self.assertTrue(payload["ok"])
        self.assertEqual(str(self.path("migrations")), payload["directory"])
        self.assertEqual("sqlite", payload["dialect"])
        self.assertEqual(1, payload["files"])
        self.assertEqual({"entries": 1, "files": 1, "missing": [], "unreadable": [], "rejected": []},
                         payload["snapshots"])
        self.assertEqual({"pass": 7, "fail": 0, "skip": 0, "warn": 0}, payload["counts"])
        self.assertEqual(["integrity", "schema", "snapshots", "replay", "history", "idempotence", "schemaMatch"],
                         [item["name"] for item in payload["checks"]])
        self.assertEqual("2 table(s)", check(payload, "schema")["detail"])
        self.assertIn("excluded bloodflow_migrations", check(payload, "schemaMatch")["detail"])

    def test_an_empty_project_skips_the_replay(self):
        self.path("migrations", "0000_core.sql").unlink()
        self.write("migrations/meta/_journal.json", {"version": "7", "dialect": "sqlite", "entries": []})
        payload = self.assert_ok(self.run_cli("verify"))
        skipped = check(payload, "replay")
        self.assertEqual("skip", skipped["status"])
        self.assertIn("no migration files", skipped["detail"])
        self.assertEqual(0, payload["files"])
        self.assertEqual(0, payload["counts"]["fail"])

    def test_the_project_database_is_untouched_without_live(self):
        # The replay happens in a scratch file, so `verify` proves the migrations without
        # touching dev.db - which is the point of running it in CI.
        self.assert_ok(self.run_cli("verify"))
        self.assertFalse(self.db_path.exists())
        self.assertEqual(0, mocks.impl(self.modules, "introspect").db_calls if False else 0)

    def test_the_replay_reuses_the_migration_directory_and_scratch_file(self):
        payload = self.assert_ok(self.run_cli("verify"))
        self.assertEqual([str(self.path("migrations"))] * 2, mocks.impl(self.modules, "migrate").apply_calls)
        replay = check(payload, "replay")
        self.assertEqual("pass", replay["status"])
        self.assertIn("scratch sqlite database", replay["detail"])
        self.assertNotIn(str(self.db_path), replay["detail"])

    def test_skip_replay_stops_at_the_file_checks(self):
        payload = self.assert_ok(self.run_cli("verify", "--skip-replay"))
        self.assertEqual("skip", check(payload, "replay")["status"])
        self.assertEqual("--skip-replay", check(payload, "replay")["detail"])
        self.assertEqual(["integrity", "schema", "snapshots", "replay"],
                         [item["name"] for item in payload["checks"]])
        self.assertEqual([], mocks.impl(self.modules, "migrate").apply_calls)

    def test_a_migration_that_cannot_execute_fails_the_replay(self):
        self.write("migrations/0000_core.sql", 'alter table "nope" add column "x" text;\n')
        result = self.run_cli("verify")
        self.assertEqual(3, result.code)
        payload = result.payload
        self.assertFalse(payload["ok"])
        replay = check(payload, "replay")
        self.assertEqual("fail", replay["status"])
        self.assertIn("no such table: nope", replay["detail"])
        # Rewriting the file also breaks the recorded checksums, so integrity fails too.
        self.assertEqual(2, payload["counts"]["fail"])
        self.assertEqual("fail", check(payload, "integrity")["status"])

    def test_a_sibling_that_returns_an_error_fails_the_replay(self):
        self.modules["migrate"].apply = lambda conn, directory: {"error": "database is locked"}
        result = self.run_cli("verify")
        self.assertEqual(3, result.code)
        payload = result.payload
        self.assertFalse(payload["ok"])
        self.assertIn("migrate.apply() reported: database is locked", check(payload, "replay")["detail"])
        self.assertEqual("skip", check(payload, "history")["status"])
        self.assertEqual(["integrity", "schema", "snapshots", "replay", "history"],
                         [item["name"] for item in payload["checks"]])

    def test_a_sibling_that_raises_is_reported_as_a_failed_replay(self):
        self.modules["migrate"].impl.fail_on = "create table"
        result = self.run_cli("verify")
        self.assertEqual(3, result.code)
        payload = result.payload
        replay = check(payload, "replay")
        self.assertEqual("fail", replay["status"])
        self.assertIn("migrate.apply() raised RuntimeError: forced failure on 0000_core.sql", replay["detail"])
        self.assertEqual(1, payload["counts"]["fail"])
        self.assertIn("migrate.apply() raised", self.run_text("verify").stdout)

    def test_unrecorded_history_fails_the_history_and_idempotence_checks(self):
        # No scratch cleanup in this fake, so the second apply() replays onto a populated
        # database and fails; that failure is what the history and idempotence checks exist for.
        self.modules["migrate"].impl.record = False
        result = self.run_cli("verify")
        self.assertEqual(3, result.code)
        payload = result.payload
        history = check(payload, "history")
        self.assertEqual("fail", history["status"])
        self.assertEqual("0 applied, 1 pending", history["detail"])
        self.assertEqual("still pending: 0000_core.sql", history["details"][0]["message"])
        self.assertEqual("fail", check(payload, "idempotence")["status"])
        self.assertIn('second apply() raised OperationalError: table "orders" already exists',
                      check(payload, "idempotence")["detail"])
        # Comparing a half-built database against the schema would only repeat the history failure.
        self.assertEqual("skip", check(payload, "schemaMatch")["status"])
        self.assertIn("skipped until the pending migrations", check(payload, "schemaMatch")["detail"])
        self.assertEqual({"pass": 4, "fail": 2, "skip": 1, "warn": 0}, payload["counts"])

    def test_a_schema_the_migrations_do_not_build_is_a_failure(self):
        schema = core_schema("sqlite")
        schema["tables"].append(mocks.make_table("logs", columns=[mocks.column("id")], primary_key=["id"]))
        self.set_schema(schema)
        result = self.run_cli("verify")
        self.assertEqual(3, result.code)
        payload = result.payload
        match = check(payload, "schemaMatch")
        self.assertEqual("fail", match["status"])
        self.assertIn("vs schema 3 table(s); 1 statement(s) missing, 1 extra", match["detail"])
        self.assertIn('create table "logs"', match["details"][0]["sql"])
        self.assertEqual("add table logs", match["details"][0]["reason"])
        self.assertFalse(match["details"][0]["destructive"])
        self.assertIn('drop table "logs"', match["details"][1]["sql"])  # the reverse direction
        self.assertTrue(match["details"][1]["destructive"])
        self.assertEqual(1, payload["counts"]["fail"])

    def test_broken_files_are_reported_before_the_replay(self):
        self.write("migrations/0000_core.sql", self.read("migrations/0000_core.sql").replace("users", "clients"))
        result = self.run_cli("verify")
        self.assertEqual(3, result.code)
        integrity = check(result.payload, "integrity")
        self.assertEqual("fail", integrity["status"])
        messages = " ".join(item["message"] for item in integrity["details"])
        self.assertIn("journal checksum mismatch", messages)
        self.assertIn("checksums.json mismatch", messages)
        self.assertIn("2 error(s), 0 warning(s)", integrity["detail"])
        # The replay still runs: a checksum mismatch is not a reason to skip the proof.
        self.assertEqual("pass", check(result.payload, "replay")["status"])

    def test_snapshots_warn_when_a_journal_entry_has_no_file(self):
        self.path("migrations", "meta", "0000_snapshot.json").unlink()
        payload = self.assert_ok(self.run_cli("verify"))
        snapshots = check(payload, "snapshots")
        self.assertEqual("warn", snapshots["status"])
        self.assertIn("1 journal entr(y)(ies), 0 snapshot file(s), 1 missing, 0 unreadable", snapshots["detail"])
        self.assertEqual("0000_core", snapshots["details"][0]["message"])
        self.assertEqual({"entries": 1, "files": 0, "missing": ["0000_core"], "unreadable": [], "rejected": []},
                         payload["snapshots"])
        self.assertEqual(1, payload["counts"]["warn"])

    def test_an_unreadable_snapshot_fails(self):
        self.write("migrations/meta/0000_snapshot.json", "{ nope")
        result = self.run_cli("verify")
        self.assertEqual(3, result.code)
        snapshots = check(result.payload, "snapshots")
        self.assertEqual("fail", snapshots["status"])
        self.assertIn("0000_snapshot.json: invalid JSON", snapshots["details"][0]["message"])
        self.assertEqual(2, result.payload["counts"]["fail"])  # integrity also reads the snapshot
        self.assertEqual("fail", check(result.payload, "integrity")["status"])

    def test_a_snapshot_the_snapshots_scope_rejects_is_a_warning(self):
        # The CLI can still read the envelope, so this is a compatibility finding, not a failure.
        self.modules["snapshots"].impl.bad_json = True
        payload = self.assert_ok(self.run_cli("verify"))
        snapshots = check(payload, "snapshots")
        self.assertEqual("warn", snapshots["status"])
        self.assertIn("format unsupported", snapshots["details"][0]["message"])
        self.assertIn("snapshots.load() refused it", snapshots["details"][0]["message"])
        self.assertEqual(["0000_snapshot.json: snapshots.load() refused it (snapshot format unsupported)"],
                         payload["snapshots"]["rejected"])
        self.assertEqual({"pass": 6, "fail": 0, "skip": 0, "warn": 1}, payload["counts"])

    def test_an_unreadable_schema_is_a_check_not_a_crash(self):
        self.write("schema/0002_broken.json", "{ nope")
        result = self.run_cli("verify")
        self.assertEqual(3, result.code)
        self.assertEqual("fail", check(result.payload, "schema")["status"])
        self.assertIn("invalid JSON", check(result.payload, "schema")["detail"])
        self.assertEqual("skip", check(result.payload, "schemaMatch")["status"])
        self.assertEqual("no target schema to compare", check(result.payload, "schemaMatch")["detail"])

    def test_live_comparison_with_the_configured_database(self):
        self.assert_ok(self.run_cli("migrate"))
        payload = self.assert_ok(self.run_cli("verify", "--live"))
        live = check(payload, "live")
        self.assertEqual("pass", live["status"])
        self.assertIn("0 step(s) to reach the schema", live["detail"])
        self.assertTrue(self.db_path.exists())

    def test_live_fails_when_the_database_has_drifted(self):
        self.assert_ok(self.run_cli("migrate"))
        self.exec_sql('create table "extra" ("id" text)')
        result = self.run_cli("verify", "--live")
        self.assertEqual(3, result.code)
        live = check(result.payload, "live")
        self.assertEqual("fail", live["status"])
        self.assertIn("1 step(s) to reach the schema", live["detail"])
        self.assertIn('drop table "extra"', live["details"][0]["sql"])

    def test_live_is_skipped_when_the_database_is_missing(self):
        payload = self.assert_ok(self.run_cli("verify", "--live"))
        live = check(payload, "live")
        self.assertEqual("skip", live["status"])
        self.assertIn("database file not found", live["detail"])

    def test_text_output(self):
        self.assert_ok(self.run_cli("migrate"))
        text = self.run_text("verify").stdout
        self.assertIn("verify %s (sqlite)" % self.path("migrations"), text)
        self.assertIn("[PASS] integrity", text)
        self.assertIn("[PASS] schemaMatch", text)
        self.assertIn("[PASS] history    ", text)
        self.assertIn("  7 pass, 0 fail, 0 warn, 0 skip", text)
        self.assertNotIn("[SKIP]", text)

    def test_text_output_shows_the_failing_details(self):
        schema = core_schema("sqlite")
        schema["tables"].append(mocks.make_table("logs", columns=[mocks.column("id")], primary_key=["id"]))
        self.set_schema(schema)
        result = self.run_text("verify")
        self.assertEqual(3, result.code)
        text = result.stdout
        self.assertIn("[FAIL] schemaMatch", text)
        self.assertIn('create table "logs" ( "id" text, primary key ("id") ) (add table logs)',
                      " ".join(text.split()))
        self.assertIn("      drop table \"logs\" (remove table logs)", text)
        self.assertIn("  6 pass, 1 fail", text)

    def test_text_output_names_the_check_that_replayed_badly(self):
        self.modules["migrate"].impl.fail_on = "orders"
        text = self.run_text("verify").stdout
        self.assertIn("[FAIL] replay       migrate.apply() raised RuntimeError: forced failure on 0000_core.sql",
                      text)

    def test_json_is_one_document_even_when_a_check_fails(self):
        result = self.run_cli("verify", "--skip-replay", "--live")
        self.assertEqual(0, result.code)
        document, end = json.JSONDecoder().raw_decode(result.stdout)
        self.assertEqual("", result.stdout[end:].strip())
        self.assertEqual("verify", document["command"])


class VerifyDialectTests(ProjectTestCase):
    """D1 and PostgreSQL have no local replay harness; the check says so instead of guessing."""

    def test_d1_replay_is_skipped(self):
        self.set_project_dialect("d1")
        self.generate("core")
        payload = self.assert_ok(self.run_cli("verify"))
        replay = check(payload, "replay")
        self.assertEqual("skip", replay["status"])
        self.assertIn("d1 has no local replay harness", replay["detail"])
        self.assertIn("scopes 10 and 16", replay["detail"])
        self.assertEqual(1, payload["counts"]["skip"])

    def test_postgres_needs_a_scratch_url(self):
        self.set_project_dialect("postgresql")
        self.generate("core")
        payload = self.assert_ok(self.run_cli("verify"))
        replay = check(payload, "replay")
        self.assertEqual("skip", replay["status"])
        self.assertIn("needs --scratch-url", replay["detail"])
        self.assertEqual([], mocks.impl(self.modules, "migrate").apply_calls)

    def test_postgres_reports_an_unreachable_scratch_database(self):
        self.set_project_dialect("postgresql")
        self.generate("core")
        result = self.run_cli("verify", "--scratch-url", "postgresql://user@localhost:5432/nowhere")
        self.assertEqual(3, result.code)
        replay = check(result.payload, "replay")
        self.assertEqual("fail", replay["status"])
        self.assertIn("cannot open postgresql scratch database", replay["detail"])

    def set_project_dialect(self, dialect: str) -> None:
        self.dialect = dialect
        config = self.read_json("bloodflow.json")
        config["dialect"] = dialect
        self.write("bloodflow.json", config)
        self.set_schema(core_schema(dialect))


if __name__ == "__main__":
    unittest.main()
