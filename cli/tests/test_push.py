"""`bloodflow push` - apply the project schema straight to a database."""

from __future__ import annotations

import sqlite3
import unittest

from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


class PushTests(ProjectTestCase):
    schema_tables = None  # the FK-free shape, so the pushed DDL round-trips

    def setUp(self):
        super().setUp()
        self.set_schema(core_schema("sqlite", [mocks.users_table(),
                                              mocks.make_table("logs", columns=[mocks.column("id", "text",
                                                                                             nullable=False),
                                                                                mocks.column("level", "text")],
                                                              primary_key=["id"])]))

    def test_push_creates_a_database_from_the_schema(self):
        payload = self.assert_ok(self.run_cli("push"))
        self.assertEqual("push", payload["command"])
        self.assertTrue(payload["changed"])
        self.assertFalse(payload["dryRun"])
        self.assertEqual(0, payload["actualTables"])  # a fresh database has nothing yet
        self.assertEqual([], payload["excluded"])  # no history table to hide
        self.assertTrue(payload["executed"]["elapsedMs"] >= 0)
        self.assertEqual(3, payload["summary"]["steps"])
        self.assertEqual({"create-table": 2, "create-index": 1}, payload["summary"]["kinds"])
        self.assertEqual(0, payload["summary"]["destructive"])
        self.assertEqual([], payload["blocked"])
        self.assertEqual(3, payload["executed"]["statements"])
        self.assertTrue(payload["executed"]["transactional"])
        self.assertTrue(payload["verification"]["matches"])
        self.assertEqual(0, payload["verification"]["remainingSteps"])
        self.assertEqual(["logs", "users"], sorted(self.table_names()))

    def test_push_creates_the_file_when_the_database_is_missing(self):
        self.assertFalse(self.db_path.exists())
        self.assert_ok(self.run_cli("push"))
        self.assertTrue(self.db_path.is_file())
        self.assertEqual(["logs", "users"], self.table_names())

    def test_a_second_push_is_a_no_op(self):
        self.assert_ok(self.run_cli("push"))
        payload = self.assert_ok(self.run_cli("push"))
        self.assertFalse(payload["changed"])
        self.assertEqual([], payload["steps"])
        self.assertIsNone(payload["executed"])
        self.assertNotIn("verification", payload)
        self.assertIn("database already matches the schema", self.run_text("push").stdout)

    def test_push_adds_a_new_column(self):
        self.assert_ok(self.run_cli("push"))
        logs = mocks.make_table("logs",
                                columns=[mocks.column("id", "text", nullable=False), mocks.column("level", "text")],
                                primary_key=["id"])
        schema = core_schema("sqlite", [mocks.users_table(), logs])
        schema["tables"][0]["columns"].append(mocks.column("nickname", "text"))
        self.set_schema(schema)
        payload = self.assert_ok(self.run_cli("push"))
        self.assertEqual(1, payload["summary"]["steps"])
        self.assertIn('alter table "users" add column "nickname" text', payload["steps"][0]["sql"])
        self.assertIn(("nickname", "text"),
                      [(name, kind.lower()) for name, kind in self.columns("users")])
        self.assertTrue(payload["verification"]["matches"])

    def test_push_uses_the_schema_files_not_the_migrations(self):
        self.generate("core")  # a migration directory that disagrees with the schema files
        self.assert_ok(self.run_cli("push"))
        self.assertEqual(["logs", "users"], self.table_names())
        self.assertEqual([], self.history_names())

    def test_db_url_targets_another_database(self):
        other = self.path("elsewhere.db")
        payload = self.assert_ok(self.run_cli("push", "--db-url", str(other)))
        self.assertEqual(str(other), payload["connection"]["target"])
        self.assertEqual(["logs", "users"], self.table_names(other))
        self.assertFalse(self.db_path.exists())

    def test_schema_override(self):
        self.write("alt/only.json", core_schema("sqlite", [mocks.make_table("cache",
                                                                           columns=[mocks.column("k", "text",
                                                                                                 nullable=False)],
                                                                           primary_key=["k"])]))
        payload = self.assert_ok(self.run_cli("push", "-s", "alt/only.json"))
        self.assertEqual("alt/only.json", payload["target"])
        self.assertEqual(["cache"], self.table_names())

    def test_no_verify_skips_the_recheck(self):
        introspect = mocks.impl(self.modules, "introspect")
        self.assert_ok(self.run_cli("push", "--no-verify"))
        self.assertEqual(1, introspect.calls)
        self.assertNotIn("verification", self.assert_ok(self.run_cli("push")))

    def test_snapshot_out_records_the_pushed_state(self):
        payload = self.assert_ok(self.run_cli("push", "--snapshot-out", "meta/pushed.json"))
        self.assertEqual(str(self.path("meta", "pushed.json")), payload["snapshotOut"])
        document = self.read_json("meta/pushed.json")
        self.assertEqual({"version", "dialect", "id", "prevId", "data"}, set(document))
        self.assertEqual(["users", "logs"], [table["name"] for table in document["data"]["tables"]])

    def test_dry_run_opens_read_only_and_changes_nothing(self):
        self.assert_ok(self.run_cli("push"))
        schema = core_schema("sqlite", [mocks.users_table()])
        self.set_schema(schema)
        payload = self.assert_ok(self.run_cli("push", "--dry-run"))
        self.assertTrue(payload["dryRun"])
        self.assertTrue(payload["connection"]["readOnly"])
        self.assertIsNone(payload["executed"])
        self.assertEqual(1, payload["summary"]["destructive"])
        self.assertIn('drop table "logs"', payload["steps"][0]["sql"])
        self.assertEqual(["logs", "users"], self.table_names())

    def test_text_output(self):
        result = self.run_text("push")
        self.assertEqual(0, result.code)
        # The database is reported as resolved, the schema target as configured.
        self.assertIn("push %s -> schema" % self.db_path, result.stdout)
        self.assertIn("push: 3 step(s), 3 statement(s), 0 destructive", result.stdout)
        self.assertIn("verified: True", result.stdout)
        self.assertIn("create table", result.stdout)


class PushDestructiveTests(ProjectTestCase):
    schema_tables = [mocks.users_table()]

    def setUp(self):
        super().setUp()
        self.set_schema(core_schema("sqlite", [mocks.users_table(), mocks.orders_table()]))
        self.assert_ok(self.run_cli("push"))
        # Now drop orders from the schema: the next push has to remove a table.
        self.set_schema(core_schema("sqlite", [mocks.users_table()]))

    def test_destructive_changes_are_blocked_by_default(self):
        result = self.run_cli("push")
        self.assertEqual(5, result.code)
        payload = result.payload
        self.assertIn("destructive change(s) blocked", payload["error"])
        self.assertIn("--allow-destructive", payload["hint"])
        self.assertEqual([0], payload["blocked"])
        self.assertEqual(1, payload["summary"]["destructive"])
        self.assertIn('drop table "orders"', payload["steps"][0]["sql"])
        self.assertIsNone(payload["executed"])
        self.assertEqual(["orders", "users"], self.table_names())  # nothing was applied

    def test_blocked_output_explains_itself_on_stderr(self):
        result = self.run_text("push")
        self.assertEqual(5, result.code)
        self.assertIn("destructive change(s) blocked", result.stderr)
        self.assertIn('drop table "orders"', result.stderr)
        self.assertIn("--allow-destructive", result.stderr)
        self.assertEqual("", result.stdout)

    def test_allow_destructive_applies_them(self):
        payload = self.assert_ok(self.run_cli("push", "--allow-destructive"))
        self.assertEqual([], payload["blocked"])
        self.assertEqual(1, payload["executed"]["statements"])
        self.assertEqual(["users"], self.table_names())
        self.assertTrue(payload["verification"]["matches"])

    def test_a_declared_rename_does_not_license_other_destruction(self):
        lean = mocks.users_table()
        lean["columns"] = [col for col in lean["columns"] if col["name"] != "name"]
        self.set_schema(core_schema("sqlite", [lean, mocks.orders_table(name="purchases")]))
        result = self.run_cli("push", "--rename", "orders:purchases")
        self.assertEqual(5, result.code)
        dropped = [step["index"] for step in result.payload["steps"] if step["kind"] == "drop-column"]
        self.assertEqual(result.payload["blocked"], dropped)
        self.assertTrue(dropped)
        self.assertEqual(["orders", "users"], self.table_names())

    def test_the_config_can_allow_them(self):
        config = self.read_json("bloodflow.json")
        config["allowDestructive"] = True
        self.write("bloodflow.json", config)
        self.assert_ok(self.run_cli("push"))
        self.assertEqual(["users"], self.table_names())

    def test_fail_on_destructive_refuses_even_when_allowed(self):
        result = self.run_cli("push", "--allow-destructive", "--fail-on-destructive")
        self.assertEqual(5, result.code)
        self.assertIn("destructive change(s) in the push; nothing was applied", result.payload["error"])
        self.assertIn("--fail-on-destructive", result.payload["hint"])
        self.assertEqual(["orders", "users"], self.table_names())
        self.assertEqual(1, result.payload["summary"]["destructive"])

    def test_dry_run_reports_without_being_blocked(self):
        payload = self.assert_ok(self.run_cli("push", "--dry-run"))
        self.assertTrue(payload["dryRun"])
        self.assertEqual([0], payload["blocked"])
        self.assertIn("dry run: nothing executed", self.run_text("push", "--dry-run").stdout)

    def test_renames_avoid_the_drop(self):
        # Same columns, new name: the only step is the rename, and a declared rename is
        # intent the user already gave, so it does not need --allow-destructive.
        self.set_schema(core_schema("sqlite", [mocks.users_table(), mocks.orders_table(name="purchases")]))
        payload = self.assert_ok(self.run_cli("push", "--rename", "orders:purchases"))
        self.assertEqual(1, payload["summary"]["steps"])
        self.assertIn('alter table "orders" rename to "purchases"', payload["steps"][0]["sql"])
        self.assertTrue(payload["steps"][0]["destructive"])
        self.assertEqual([], payload["blocked"])
        result = self.run_cli("push", "--rename", "orders:purchases", "--allow-destructive")
        self.assertEqual(0, result.code, result.error())
        self.assertEqual(["purchases", "users"], self.table_names())


class PushFailureTests(ProjectTestCase):
    schema_tables = [mocks.users_table()]

    def seeded(self):
        """One clean push, so a rollback is measured against real state, not an empty file."""
        self.assert_ok(self.run_cli("push"))
        self.assertEqual(["users"], self.table_names())

    def test_a_statement_that_does_not_run_rolls_the_transaction_back(self):
        self.seeded()
        self.modules["diff"].plan = lambda before, after, renames=None: [
            {"sql": 'create table "staged" ("id" text)', "reason": "add table staged"},
            {"sql": 'insert into "nope" values (1)', "reason": "seed nope"},
        ]
        result = self.run_cli("push")
        self.assertEqual(1, result.code)
        self.assertIn('push failed on statement \'insert into "nope" values (1)\'', result.payload["error"])
        self.assertIn("Transaction rolled back", result.payload["hint"])
        self.assertEqual(["users"], self.table_names())  # the earlier statement never survived

    def test_introspect_has_to_answer(self):
        modules = dict(self.modules)
        modules.pop("introspect")
        result = self.run_cli("push", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("introspect", result.payload["error"])

    def test_diff_has_to_be_available(self):
        self.seeded()
        modules = dict(self.modules)
        modules.pop("diff")
        result = self.run_cli("push", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("cannot push schema changes", result.payload["error"])
        self.assertIn("scope 13", result.payload["hint"])
        self.assertTrue(self.db_path.exists())  # the connection was opened, nothing was written
        self.assertEqual(["users"], self.table_names())

    def test_a_post_push_verification_failure_is_visible(self):
        self.modules["diff"].plan = lambda before, after, renames=None: (
            [{"sql": 'create table "extra" ("id" text)', "reason": "add table extra"}]
            if (after or {}).get("tables") and not (before or {}).get("tables")
            else [{"sql": 'drop table "extra"', "reason": "remove table extra", "destructive": True}]
        )
        result = self.run_cli("push", "--allow-destructive")
        self.assertEqual(0, result.code, result.error())
        self.assertFalse(result.payload["verification"]["matches"])
        self.assertEqual(1, result.payload["verification"]["remainingSteps"])


if __name__ == "__main__":
    unittest.main()
