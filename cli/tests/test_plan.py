"""`bloodflow plan` - the offline statement preview."""

from __future__ import annotations

import unittest
from cli import sqltext
from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


class PlanTests(ProjectTestCase):
    def test_plan_for_an_empty_project_is_the_full_schema(self):
        payload = self.assert_ok(self.run_cli("plan"))
        self.assertEqual("plan", payload["command"])
        self.assertEqual("empty schema", payload["from"])
        self.assertEqual("schema", payload["to"])
        self.assertTrue(payload["changed"])
        self.assertEqual(4, payload["summary"]["steps"])
        self.assertEqual(4, len(payload["statements"]))
        self.assertIn('create table "users"', payload["sql"])
        self.assertIn("--> statement-breakpoint", payload["sql"])
        self.assertEqual({"directory": str(self.path("migrations")), "files": 0, "journalEntries": 0},
                         payload["onDisk"])
        self.assertEqual(0, payload["summary"]["destructive"])

    def test_steps_carry_kind_reason_and_risk(self):
        payload = self.assert_ok(self.run_cli("plan"))
        first = payload["steps"][0]
        self.assertEqual({"index", "sql", "reason", "destructive", "kind", "table", "risks"}, set(first))
        self.assertEqual(0, first["index"])
        self.assertTrue(first["reason"])
        self.assertEqual("create-table", first["kind"])

    def test_plan_against_the_latest_snapshot_is_empty(self):
        self.generate("core")
        payload = self.assert_ok(self.run_cli("plan"))
        self.assertFalse(payload["changed"])
        self.assertEqual([], payload["steps"])
        self.assertEqual("", payload["sql"])
        self.assertEqual(str(self.path("migrations", "meta", "0000_snapshot.json")), payload["from"])
        self.assertEqual({"directory": str(self.path("migrations")), "files": 1, "journalEntries": 1},
                         payload["onDisk"])

    def test_plan_shows_the_next_change_after_a_schema_edit(self):
        self.generate("core")
        schema = core_schema("sqlite")
        schema["tables"][0]["columns"].append(mocks.column("score", "integer", nullable=False, default=0))
        self.set_schema(schema)
        payload = self.assert_ok(self.run_cli("plan"))
        self.assertEqual(['alter table "users" add column "score" integer not null default 0'], payload["statements"])
        self.assertEqual('alter table "users" add column "score" integer not null default 0;\n', payload["sql"])

    def test_explicit_from_and_to(self):
        self.write("a.json", core_schema("sqlite", [mocks.users_table()]))
        self.write("b.json", core_schema("sqlite", [mocks.orders_table()]))
        payload = self.assert_ok(self.run_cli("plan", "--from", "a.json", "--to", "b.json"))
        self.assertEqual("a.json", payload["from"])
        self.assertEqual("b.json", payload["to"])
        kinds = [step["kind"] for step in payload["steps"]]
        self.assertIn("create-table", kinds)
        self.assertIn("drop-table", kinds)

    def test_no_breakpoints(self):
        payload = self.assert_ok(self.run_cli("plan", "--no-breakpoints"))
        self.assertNotIn("--> statement-breakpoint", payload["sql"])
        self.assertEqual(4, len(sqltext.split_statements(payload["sql"])))

    def test_output_file(self):
        payload = self.assert_ok(self.run_cli("plan", "-o", "out/next.sql"))
        self.assertEqual(str(self.path("out", "next.sql")), payload["output"])
        self.assertEqual(payload["sql"], self.read("out/next.sql"))

    def test_output_file_resolves_against_the_project_root(self):
        payload = self.assert_ok(self.run_cli("plan", "--output", "nested/dir/plan.sql"))
        self.assertTrue(self.path("nested", "dir", "plan.sql").is_file())
        self.assertIn(payload["output"], str(self.path("nested", "dir", "plan.sql")))

    def test_renames_are_forwarded(self):
        self.write("base.json", core_schema("sqlite", [mocks.make_table("clients", primary_key=["id"],
                                                                      columns=[mocks.column("id", "text", False)])]))
        payload = self.assert_ok(self.run_cli("plan", "--from", "base.json", "--rename", "clients:users",
                                              "--rename", "x:y"))
        impl = mocks.impl(self.modules, "diff")
        self.assertEqual({"sources": ["clients", "x"], "targets": ["users", "y"]}, impl.calls[-1]["renames"])
        self.assertTrue(any("rename to" in step["sql"] for step in payload["steps"]))

    def test_renames_file(self):
        self.write("renames.json", {"sources": ["clients"], "targets": ["users"]})
        self.assert_ok(self.run_cli("plan", "--renames", "renames.json"))
        self.assertEqual({"sources": ["clients"], "targets": ["users"]},
                         mocks.impl(self.modules, "diff").calls[-1]["renames"])

    def test_missing_diff_module(self):
        modules = dict(self.modules)
        modules.pop("diff")
        result = self.run_cli("plan", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("cannot plan schema changes", result.payload["error"])

    def test_directory_override_changes_the_on_disk_counts(self):
        self.generate("core")
        payload = self.assert_ok(self.run_cli("plan", "--directory", "other"))
        self.assertEqual({"directory": str(self.path("other")), "files": 0, "journalEntries": 0}, payload["onDisk"])

    def test_broken_snapshot_is_reported(self):
        self.generate("core")
        self.write("migrations/meta/0000_snapshot.json", "nope")
        result = self.run_cli("plan")
        self.assertEqual(3, result.code)
        self.assertIn("0000_snapshot.json", result.payload["error"])


class PlanDestructiveTests(ProjectTestCase):
    def make_destructive(self):
        self.generate("core")
        self.set_schema(core_schema("sqlite", [mocks.users_table()]))

    def test_destructive_steps_are_listed(self):
        self.make_destructive()
        payload = self.assert_ok(self.run_cli("plan"))
        self.assertEqual(1, payload["summary"]["destructive"])
        self.assertEqual([0], payload["summary"]["destructiveSteps"])
        self.assertEqual("drop-table", payload["steps"][0]["kind"])
        self.assertTrue(any(risk["severity"] == "destructive" for risk in payload["steps"][0]["risks"]))

    def test_fail_on_destructive_exits_five_with_a_single_document(self):
        self.make_destructive()
        result = self.run_cli("plan", "--fail-on-destructive")
        self.assertEqual(5, result.code)
        self.assertIn("plan contains 1 destructive change(s)", result.payload["error"])
        self.assertIn("drop table", result.payload["error"])
        self.assertIn("--fail-on-destructive", result.payload["hint"])
        # Exactly one JSON document on stdout, so `| jq` still works.
        self.assertEqual(1, result.stdout.count("\n}\n"))

    def test_output_is_not_written_when_the_gate_fails(self):
        self.make_destructive()
        result = self.run_cli("plan", "--fail-on-destructive", "-o", "leak.sql")
        self.assertEqual(5, result.code)
        self.assertFalse(self.exists("leak.sql"))


class PlanTextTests(ProjectTestCase):
    def test_default_renderer(self):
        result = self.run_text("plan")
        lines = result.stdout.splitlines()
        self.assertEqual("plan empty schema -> schema", lines[0])
        self.assertEqual("summary: 4 step(s), 4 statement(s), 0 destructive", lines[1])
        self.assertEqual("kinds: create-index=2, create-table=2", lines[2])
        self.assertEqual("", lines[3])
        self.assertTrue(lines[4].startswith("#0 create-table"))
        self.assertIn('create table "orders"', result.stdout)

    def test_sql_only(self):
        result = self.run_text("plan", "--sql-only")
        self.assertEqual(result.stdout.rstrip().splitlines()[0], 'create table "orders" (')
        self.assertNotIn("#0", result.stdout)
        self.assertEqual(4, len(sqltext.split_statements(result.stdout)))

    def test_no_changes_text(self):
        self.generate("core")
        self.assertIn("no changes", self.run_text("plan").stdout)

    def test_quiet_does_not_swallow_the_plan(self):
        result = self.run_text("plan", "--quiet")
        self.assertIn('create table "users"', result.stdout)


if __name__ == "__main__":
    unittest.main()
