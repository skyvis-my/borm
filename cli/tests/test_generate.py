"""`bloodflow generate` - migration file, snapshot and journal bookkeeping."""

from __future__ import annotations

import json

import unittest
from cli import history
from cli import sqltext
from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


def users_only(dialect: str = "sqlite") -> dict:
    return core_schema(dialect, [mocks.users_table()])


def with_column(table, name, **kwargs):
    clone = json.loads(json.dumps(table))
    clone["columns"].append(mocks.column(name, **kwargs))
    return clone


class GenerateTests(ProjectTestCase):
    def test_first_generate_writes_the_trio(self):
        result = self.generate("core")
        payload = result.payload
        self.assertEqual("0000_core", payload["tag"])
        self.assertEqual("empty schema", payload["base"])
        self.assertEqual("schema", payload["target"])
        self.assertTrue(payload["changed"])
        self.assertEqual(str(self.path("migrations", "0000_core.sql")), payload["files"]["sql"])

        sql = self.read("migrations/0000_core.sql")
        self.assertTrue(sql.startswith("-- bloodflow migration 0000_core\n-- dialect: sqlite\n\n"))
        self.assertIn('create table "users"', sql)
        self.assertIn('create table "orders"', sql)
        self.assertIn('create unique index "users_email_unique"', sql)
        self.assertEqual(4, len(sqltext.split_statements(sql)))
        self.assertEqual(3, sql.count("--> statement-breakpoint"))

        snapshot = self.read_json("migrations/meta/0000_snapshot.json")
        self.assertEqual({"version", "dialect", "id", "prevId", "data"}, set(snapshot))
        self.assertEqual("sqlite", snapshot["dialect"])
        self.assertEqual({"users", "orders"}, {table["name"] for table in snapshot["data"]["tables"]})

        entries = self.journal_entries()
        self.assertEqual(1, len(entries))
        entry = entries[0]
        self.assertEqual({"idx", "version", "when", "tag", "breakpoints", "dialect", "checksum"}, set(entry))
        self.assertEqual(0, entry["idx"])
        self.assertEqual("7", entry["version"])
        self.assertTrue(entry["breakpoints"])
        self.assertEqual(payload["written"]["checksum"], entry["checksum"])

        sidecar = self.read_json("migrations/meta/checksums.json")
        self.assertEqual({"0000_core.sql": sqltext.checksum(sql)}, sidecar["files"])
        self.assertEqual("sha256", sidecar["algorithm"])
        self.assertEqual("bloodflow migrate", payload["next"])

    def test_the_written_directory_is_self_consistent(self):
        self.generate("core")
        entry = self.journal_entries()[0]
        self.assertEqual(sqltext.checksum(self.read("migrations/0000_core.sql")), entry["checksum"])
        self.assertEqual([], history.integrity(self.path("migrations"), self.path("migrations", "meta"),
                                               dialect="sqlite"))

    def test_incremental_generate_reads_the_latest_snapshot(self):
        self.generate("core")
        self.set_schema(core_schema("sqlite", [with_column(mocks.users_table(), "phone"), mocks.orders_table()]))
        payload = self.assert_ok(self.run_cli("generate", "--name", "add_phone"))
        self.assertEqual("0001_add_phone", payload["tag"])
        self.assertEqual(str(self.path("migrations", "meta", "0000_snapshot.json")), payload["base"])
        self.assertEqual([{'sql': 'alter table "users" add column "phone" text', "destructive": False}],
                         [{"sql": step["sql"], "destructive": step["destructive"]} for step in payload["steps"]])
        self.assertEqual(["0000_core.sql", "0001_add_phone.sql"], self.migration_files())
        self.assertEqual([0, 1], [entry["idx"] for entry in self.journal_entries()])
        self.assertEqual({"0000_core.sql", "0001_add_phone.sql"},
                         set(self.read_json("migrations/meta/checksums.json")["files"]))
        self.assertTrue(self.exists("migrations/meta/0001_snapshot.json"))

    def test_the_base_snapshot_is_passed_through_to_diff(self):
        self.generate("core")
        self.set_schema(users_only())
        self.generate("drop_orders")
        impl = mocks.impl(self.modules, "diff")
        self.assertEqual(2, len(impl.calls))
        before, after = impl.calls[-1]["before"], impl.calls[-1]["after"]
        self.assertEqual({"users", "orders"}, {table["name"] for table in before["tables"]})
        self.assertEqual({"users"}, {table["name"] for table in after["tables"]})
        self.assertIsNone(impl.calls[-1]["renames"])
        self.assertEqual("sqlite", before["dialect"])

    def test_no_changes_writes_nothing(self):
        self.generate("core")
        payload = self.assert_ok(self.run_cli("generate", "--name", "again"))
        self.assertFalse(payload["changed"])
        self.assertEqual([], payload["steps"])
        self.assertEqual(["0000_core.sql"], self.migration_files())
        self.assertEqual(1, len(self.journal_entries()))
        self.assertFalse(self.exists("migrations/meta/0001_snapshot.json"))
        self.assertEqual({"0000_core.sql"}, set(self.read_json("migrations/meta/checksums.json")["files"]))

    def test_dry_run_reports_without_writing(self):
        payload = self.assert_ok(self.run_cli("generate", "--name", "core", "--dry-run"))
        self.assertTrue(payload["dryRun"])
        self.assertEqual([], self.migration_files())
        self.assertFalse(self.exists("migrations/meta/0000_snapshot.json"))
        self.assertEqual([], self.journal_entries())
        self.assertFalse(self.exists("migrations/meta/checksums.json"))
        self.assertEqual(str(self.path("migrations", "0000_core.sql")), payload["files"]["sql"])
        self.assertEqual("0000_core", payload["tag"])

    def test_name_is_slugified_and_defaults_to_migration(self):
        self.assertEqual("0000_add_orders", self.generate("Add Orders!").payload["tag"])
        # The schema no longer changed, so the next run only reports a candidate tag.
        idle = self.run_cli("generate")
        self.assertEqual(0, idle.code)
        self.assertFalse(idle.payload["changed"])
        self.assertEqual("0001_migration", idle.payload["tag"])
        self.assertEqual(["0000_add_orders.sql"], self.migration_files())
        self.set_schema(core_schema("sqlite", [with_column(mocks.users_table(), "phone"), mocks.orders_table()]))
        self.assertEqual("0001_step", self.generate().payload["tag"])
        self.assertEqual(["0000_add_orders.sql", "0001_step.sql"], self.migration_files())

    def test_no_breakpoints_flag(self):
        self.generate("core", "--no-breakpoints")
        self.assertNotIn("--> statement-breakpoint", self.read("migrations/0000_core.sql"))
        self.assertFalse(self.journal_entries()[0]["breakpoints"])
        self.assertEqual([], history.integrity(self.path("migrations"), dialect="sqlite"))

    def test_explicit_schema_paths_override_the_config(self):
        self.write("alt/other.json", core_schema("sqlite", [mocks.make_table("logs", columns=[mocks.column("id")])]))
        payload = self.assert_ok(self.run_cli("generate", "--name", "alt", "--schema", "alt/other.json"))
        self.assertEqual("alt/other.json", payload["target"])
        self.assertEqual(["logs"], [table["name"] for table in self.read_json("migrations/meta/0000_snapshot.json")["data"]["tables"]])
        self.assertIn('create table "logs"', self.read("migrations/0000_alt.sql"))

    def test_from_a_base_document(self):
        self.write("base.json", users_only())
        payload = self.assert_ok(self.run_cli("generate", "--name", "from_base", "--from", "base.json"))
        self.assertEqual("base.json", payload["base"])
        self.assertTrue(any("orders" in step["sql"] for step in payload["steps"]))

    def test_a_base_document_can_be_a_snapshot_envelope(self):
        self.generate("core")
        self.write("copy.json", self.read_json("migrations/meta/0000_snapshot.json"))
        payload = self.assert_ok(self.run_cli("generate", "--name", "noop", "--from", "copy.json"))
        self.assertFalse(payload["changed"])

    def test_directory_override_uses_its_own_meta(self):
        payload = self.assert_ok(self.run_cli("generate", "--name", "core", "--directory", "other"))
        self.assertEqual(str(self.path("other", "0000_core.sql")), payload["files"]["sql"])
        self.assertTrue(self.exists("other/meta/0000_snapshot.json"))
        self.assertEqual([], self.journal_entries())
        journal = json.loads(self.read("other/meta/_journal.json"))
        self.assertEqual(["0000_core"], [entry["tag"] for entry in journal["entries"]])

class PostgresGenerateTests(ProjectTestCase):
    dialect = "postgresql"

    def test_dialect_flows_into_every_artifact(self):
        payload = self.assert_ok(self.generate("core"))
        self.assertEqual("postgresql", payload["dialect"])
        self.assertIn("-- dialect: postgresql", self.read("migrations/0000_core.sql"))
        self.assertEqual("postgresql", self.journal_entries()[0]["dialect"])
        self.assertEqual("postgresql", self.read_json("migrations/meta/0000_snapshot.json")["dialect"])
        self.assertEqual("7", str(self.read_json("migrations/meta/0000_snapshot.json")["version"]))
        self.assertEqual([], history.integrity(self.path("migrations"), dialect="postgresql"))


class DestructiveGenerateTests(ProjectTestCase):
    def plan(self, *argv):
        self.generate("core")
        self.set_schema(users_only())
        return self.run_cli("generate", "--name", "drop_orders", *argv)

    def test_destructive_steps_are_written_but_marked(self):
        payload = self.assert_ok(self.plan())
        self.assertEqual(1, payload["summary"]["destructive"])
        self.assertEqual([0], [step["index"] for step in payload["steps"] if step["destructive"]])
        self.assertIn("drop table", payload["steps"][0]["sql"])
        header = self.read("migrations/0001_drop_orders.sql").split("\n\n")[0]
        self.assertIn("1 destructive statement(s)", header)

    def test_fail_on_destructive_refuses_to_write(self):
        result = self.plan("--fail-on-destructive")
        self.assertEqual(5, result.code)
        self.assertIn("destructive", result.payload["error"])
        self.assertIn("--fail-on-destructive", result.payload["hint"])
        self.assertEqual(["0000_core.sql"], self.migration_files())
        self.assertEqual(1, len(self.journal_entries()))
        self.assertFalse(self.exists("migrations/meta/0001_snapshot.json"))

    def test_dry_run_reports_the_plan_but_still_honours_the_gate(self):
        payload = self.assert_ok(self.plan("--dry-run"))
        self.assertTrue(payload["dryRun"])
        self.assertEqual(1, payload["summary"]["destructive"])
        self.assertEqual(["0000_core.sql"], self.migration_files())

    def test_fail_on_destructive_gates_dry_runs_too(self):
        # CI runs `generate --dry-run --fail-on-destructive` to block a migration before it exists.
        result = self.plan("--dry-run", "--fail-on-destructive")
        self.assertEqual(5, result.code)
        self.assertEqual(["0000_core.sql"], self.migration_files())


class GenerateFailureTests(ProjectTestCase):
    def test_missing_diff_reports_the_scope_hint(self):
        modules = dict(self.modules)
        modules.pop("diff")
        result = self.run_cli("generate", "--name", "core", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("cannot generate schema changes", result.payload["error"])
        self.assertIn("scope 13", result.payload["hint"])
        self.assertEqual([], self.migration_files())

    def test_missing_snapshots_stops_before_writing_anything(self):
        modules = dict(self.modules)
        modules.pop("snapshots")
        result = self.run_cli("generate", "--name", "core", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("snapshots is not available", result.payload["error"])
        self.assertIn("scope 12", result.payload["hint"])
        self.assertEqual([], self.migration_files())
        self.assertEqual([], self.journal_entries())

    def test_snapshots_dumping_a_non_string_is_reported(self):
        self.modules["snapshots"].dumps = lambda schema, **kwargs: {"data": schema}
        result = self.run_cli("generate", "--name", "core")
        self.assertEqual(3, result.code)
        self.assertIn("snapshots.dumps() returned dict", result.payload["error"])
        self.assertEqual([], self.migration_files())

    def test_diff_returning_junk_is_reported(self):
        self.modules["diff"].plan = lambda before, after, renames=None: {"unexpected": True}
        result = self.run_cli("generate", "--name", "core")
        self.assertEqual(3, result.code)
        self.assertIn("diff.plan()", result.payload["error"])
        self.assertEqual([], self.migration_files())

    def test_diff_raising_is_reported(self):
        self.modules["diff"].plan = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("diff exploded"))
        result = self.run_cli("generate", "--name", "core")
        self.assertEqual(1, result.code)
        self.assertIn("diff exploded", result.payload["error"])

    def test_broken_schema_file_is_a_friendly_failure(self):
        self.write("schema/0001_core.json", "{ not json")
        result = self.run_cli("generate", "--name", "core")
        self.assertEqual(3, result.code)
        self.assertIn("schema/0001_core.json", result.payload["error"])
        self.assertEqual([], self.migration_files())

    def test_dialect_is_required(self):
        self.write("bloodflow.json", {"schema": ["schema"], "out": "migrations"})
        result = self.run_cli("generate", "--name", "core")
        self.assertEqual(3, result.code)
        self.assertIn("dialect is unknown", result.payload["error"])

    def test_missing_schema_file_is_reported(self):
        self.path("schema", "0001_core.json").unlink()
        result = self.run_cli("generate", "--name", "core")
        self.assertEqual(3, result.code)
        self.assertIn("no JSON schema files found", result.payload["error"])


class RenameTests(ProjectTestCase):
    def test_rename_pairs_reach_diff_and_change_the_plan(self):
        self.write("base.json", core_schema("sqlite", [mocks.make_table("clients",
                                                                      columns=[mocks.column("id", "text", False)],
                                                                      primary_key=["id"])]))
        payload = self.assert_ok(self.run_cli("generate", "--name", "rename", "--from", "base.json",
                                              "--rename", "clients:users"))
        impl = mocks.impl(self.modules, "diff")
        self.assertEqual({"sources": ["clients"], "targets": ["users"]}, impl.calls[-1]["renames"])
        self.assertTrue(any("rename to" in step["sql"] for step in payload["steps"]))

    def test_bad_rename_pair_is_an_invalid_exit(self):
        result = self.run_cli("generate", "--name", "core", "--rename", "missing-colon")
        self.assertEqual(3, result.code)
        self.assertIn("expected old:new", result.payload["error"])

    def test_diff_without_rename_support_is_noted(self):
        self.modules["diff"].plan = lambda before, after: []
        result = self.run_cli("generate", "--name", "core", "--rename", "a:b")
        self.assertEqual(0, result.code, result.error())
        self.assertIn("rename hints were ignored", result.payload["notes"][0])
        self.assertFalse(result.payload["changed"])

    def test_empty_plan_still_writes_nothing(self):
        self.modules["diff"].plan = lambda before, after, renames=None: []
        result = self.run_cli("generate", "--name", "core")
        self.assertEqual(0, result.code)
        self.assertFalse(result.payload["changed"])


class GenerateTextTests(ProjectTestCase):
    def test_text_output_lists_the_plan(self):
        result = self.run_text("generate", "--name", "core")
        self.assertEqual(0, result.code, result.error())
        lines = result.stdout.splitlines()
        self.assertEqual("generate 0000_core", lines[0])
        self.assertEqual("  base:   empty schema", lines[1])
        self.assertEqual("  target: schema", lines[2])
        self.assertEqual("plan: 4 step(s), 4 statement(s), 0 destructive", lines[3])
        self.assertIn("  writes: %s" % self.path("migrations", "0000_core.sql"), lines)
        self.assertIn("  next:   bloodflow migrate", lines)
        self.assertNotIn("#0", "\n".join(lines))

    def test_text_output_for_no_changes(self):
        self.run_text("generate", "--name", "core")
        self.assertIn("no schema changes; nothing to write", self.run_text("generate").stdout)

    def test_dry_run_text_shows_the_steps(self):
        result = self.run_text("generate", "--name", "core", "--dry-run")
        self.assertIn("#0 create-table", result.stdout)
        self.assertIn("#1 create-index", result.stdout)
        self.assertEqual([], self.migration_files())


if __name__ == "__main__":
    unittest.main()
