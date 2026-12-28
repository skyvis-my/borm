"""`bloodflow pull` - introspect a live database into a schema file."""

from __future__ import annotations

import json
import sqlite3
import unittest

from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


class PullTests(ProjectTestCase):
    def setUp(self):
        super().setUp()
        self.generate("core")
        self.assert_ok(self.run_cli("migrate"))

    def test_pull_writes_the_default_schema_file(self):
        payload = self.assert_ok(self.run_cli("pull"))
        self.assertEqual("pull", payload["command"])
        self.assertEqual(str(self.path("schema", "introspected.sqlite.json")), payload["out"])
        document = self.read_json("schema/introspected.sqlite.json")
        self.assertEqual({"dialect", "tables"}, set(document))
        self.assertEqual("sqlite", document["dialect"])
        self.assertEqual(["bloodflow_migrations", "orders", "users"], self.table_names())
        self.assertEqual(["orders", "users"], [table["name"] for table in document["tables"]])
        # No foreign key: diff.plan() owns FK DDL and the test double does not emit any.
        self.assertEqual({"dialect": "sqlite", "tables": 2, "columns": 6, "indexes": 2, "foreignKeys": 0,
                          "primaryKeys": 2}, {key: payload["summary"][key] for key in
                                              ("dialect", "tables", "columns", "indexes", "foreignKeys",
                                               "primaryKeys")})
        self.assertEqual([], payload["filtered"])
        self.assertEqual(["bloodflow_migrations"], payload["excluded"])
        self.assertTrue(payload["connection"]["readOnly"])
        self.assertEqual(str(self.db_path), payload["connection"]["target"])

    def test_the_pulled_columns_keep_the_database_types(self):
        self.assert_ok(self.run_cli("pull", "--print"))
        users = next(table for table in self.assert_ok(self.run_cli("pull"))["schema"]["tables"]
                     if table["name"] == "users")
        self.assertEqual({"name", "columns", "primaryKey", "indexes", "foreignKeys"}, set(users))
        self.assertEqual([("id", "text"), ("email", "text"), ("name", "text")],
                         [(column["name"], column["type"]) for column in users["columns"]])
        self.assertEqual([False, False, True], [column["nullable"] for column in users["columns"]])
        self.assertEqual(["id"], users["primaryKey"]["columns"])
        self.assertEqual(["users_email_unique"], [index["name"] for index in users["indexes"]])

    def test_print_does_not_write_anything(self):
        payload = self.assert_ok(self.run_cli("pull", "--print"))
        self.assertIsNone(payload["out"])
        self.assertFalse(self.exists("schema/introspected.sqlite.json"))
        self.assertEqual(2, len(payload["schema"]["tables"]))
        text = self.run_text("pull", "--print").stdout
        self.assertIn("pulled 2 table(s), 6 column(s) from %s" % self.db_path, text)
        self.assertIn("  users(id, email, name)", text)
        self.assertNotIn("wrote ", text)

    def test_an_existing_file_needs_force(self):
        self.assert_ok(self.run_cli("pull"))
        result = self.run_cli("pull")
        self.assertEqual(3, result.code)
        self.assertIn("introspected.sqlite.json already exists", result.payload["error"])
        self.assertIn("--force", result.payload["hint"])
        self.assertEqual(0, self.run_cli("pull", "--force").code)

    def test_output_path_is_project_relative(self):
        payload = self.assert_ok(self.run_cli("pull", "-o", "out/live/schema.json"))
        self.assertEqual(str(self.path("out", "live", "schema.json")), payload["out"])
        self.assertTrue(self.exists("out/live/schema.json"))

    def test_a_single_file_schema_entry_gets_a_sibling_output(self):
        config = self.read_json("bloodflow.json")
        config["schema"] = ["schema/0001_core.json"]
        self.write("bloodflow.json", config)
        payload = self.assert_ok(self.run_cli("pull"))
        self.assertEqual(str(self.path("schema", "0001_core.introspected.json")), payload["out"])
        self.assertTrue(self.exists("schema/0001_core.introspected.json"))

    def test_include_and_exclude_globs(self):
        payload = self.assert_ok(self.run_cli("pull", "--include", "u*", "--print"))
        self.assertEqual(["users"], [table["name"] for table in payload["schema"]["tables"]])
        self.assertEqual(["orders"], payload["filtered"])
        payload = self.assert_ok(self.run_cli("pull", "--exclude", "u*", "--print"))
        self.assertEqual(["orders"], [table["name"] for table in payload["schema"]["tables"]])
        self.assertEqual(["users"], payload["filtered"])
        self.assertIn("filtered out: orders", self.run_text("pull", "--include", "u*", "--print").stdout)

    def test_a_filter_that_matches_nothing_still_writes_a_valid_schema(self):
        payload = self.assert_ok(self.run_cli("pull", "--include", "nope*"))
        self.assertEqual([], payload["schema"]["tables"])
        self.assertEqual(0, payload["summary"]["tables"])
        self.assertEqual(["orders", "users"], payload["filtered"])

    def test_the_history_table_can_be_kept(self):
        payload = self.assert_ok(self.run_cli("pull", "--with-history-table", "--print"))
        self.assertEqual([], payload["excluded"])
        self.assertEqual(["bloodflow_migrations", "orders", "users"],
                         [table["name"] for table in payload["schema"]["tables"]])

    def test_the_history_table_name_comes_from_the_config(self):
        config = self.read_json("bloodflow.json")
        config["historyTable"] = "applied_migrations"
        self.write("bloodflow.json", config)
        self.exec_sql('create table "applied_migrations" ("name" text primary key, "checksum" text)')
        payload = self.assert_ok(self.run_cli("pull", "--print"))
        self.assertEqual(["applied_migrations"], payload["excluded"])
        # bloodflow_migrations is just a table now: the config renamed the bookkeeping table.
        self.assertEqual(["bloodflow_migrations", "orders", "users"],
                         [table["name"] for table in payload["schema"]["tables"]])

    def test_extra_tables_can_be_ignored(self):
        config = self.read_json("bloodflow.json")
        config["ignoreTables"] = ["audit_log"]
        self.write("bloodflow.json", config)
        self.exec_sql('create table "audit_log" ("id" text)')
        payload = self.assert_ok(self.run_cli("pull", "--print"))
        self.assertEqual(["audit_log", "bloodflow_migrations"], payload["excluded"])

    def test_snapshot_out_records_a_snapshot(self):
        payload = self.assert_ok(self.run_cli("pull", "--snapshot-out", "meta/live.json"))
        self.assertEqual(str(self.path("meta", "live.json")), payload["snapshotOut"])
        document = self.read_json("meta/live.json")
        self.assertEqual({"version", "dialect", "id", "prevId", "data"}, set(document))
        self.assertEqual(["orders", "users"], [table["name"] for table in document["data"]["tables"]])
        # The first dumps() call belongs to `generate`; this one carries the pulled schema.
        self.assertEqual(2, len(mocks.impl(self.modules, "snapshots").dumps_calls))
        self.assertEqual(["orders", "users"],
                         [table["name"] for table in mocks.impl(self.modules, "snapshots").dumps_calls[-1]["tables"]])

    def test_compare_reports_what_the_database_has_too_much_of(self):
        self.exec_sql('create table "extra" ("id" text)', 'alter table "users" add column "nickname" text')
        payload = self.assert_ok(self.run_cli("pull", "--compare", "--print"))
        self.assertFalse(payload["comparison"]["matchesProject"])
        self.assertIn("- table extra", payload["comparison"]["changes"])
        self.assertIn("users: -nickname", payload["comparison"]["changes"])
        self.assertIn("project match: no", self.run_text("pull", "--compare", "--print").stdout)

    def test_compare_survives_a_broken_project_schema(self):
        self.write("schema/0002_broken.json", "{ nope")
        payload = self.assert_ok(self.run_cli("pull", "--compare", "--print"))
        self.assertNotIn("comparison", payload)
        self.assertEqual(2, len(payload["schema"]["tables"]))
        self.assertIn("project schema unavailable for comparison",
                      self.run_text("pull", "--compare", "--print").stderr)

    def test_a_missing_database_is_an_error(self):
        self.db_path.unlink()
        result = self.run_cli("pull")
        self.assertEqual(1, result.code)
        self.assertIn("database file not found", result.payload["error"])
        self.assertFalse(self.exists("schema/introspected.sqlite.json"))

    def test_an_empty_database_pulls_nothing(self):
        empty = self.path("empty.db")
        sqlite3.connect(str(empty)).close()
        payload = self.assert_ok(self.run_cli("pull", "--db-url", str(empty)))
        self.assertEqual([], payload["schema"]["tables"])
        self.assertEqual(0, payload["summary"]["tables"])

    def test_a_silent_introspect_is_an_error(self):
        self.modules["introspect"].pull = lambda conn: None
        result = self.run_cli("pull")
        self.assertEqual(3, result.code)
        self.assertIn("introspect.pull() returned nothing", result.payload["error"])

    def test_introspect_has_to_be_available(self):
        modules = dict(self.modules)
        modules.pop("introspect")
        result = self.run_cli("pull", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("introspect", result.payload["error"])
        self.assertFalse(self.exists("schema/introspected.sqlite.json"))

    def test_other_dialect_urls_are_refused(self):
        result = self.run_cli("pull", "--db-url", "postgresql://user@localhost/db")
        self.assertEqual(1, result.code)
        self.assertIn("project dialect", result.payload["error"])

    def test_d1_pulls_a_local_stand_in_and_says_so(self):
        config = self.read_json("bloodflow.json")
        config["dialect"] = "d1"
        self.write("bloodflow.json", config)
        payload = self.assert_ok(self.run_cli("pull"))
        self.assertEqual("sqlite", payload["dialect"])
        self.assertTrue(any("never connects to live D1" in note for note in payload["notes"]), payload["notes"])

    def test_d1_has_no_live_connection(self):
        config = self.read_json("bloodflow.json")
        config["dialect"] = "d1"
        self.write("bloodflow.json", config)
        result = self.run_cli("pull", "--db-url", "postgresql://user@localhost/db")
        self.assertEqual(1, result.code)
        self.assertIn("D1 has no local CLI connection", result.payload["error"])
        self.assertIn("scopes 10", result.payload["hint"])

    def test_text_output_lists_tables_and_the_written_file(self):
        result = self.run_text("pull")
        self.assertEqual(0, result.code)
        self.assertIn("wrote %s" % self.path("schema", "introspected.sqlite.json"), result.stdout)
        self.assertIn("  orders(id, userId, total)", result.stdout)
        self.assertIn("excluded: bloodflow_migrations (migration bookkeeping)", result.stdout)


class PullCompareTests(ProjectTestCase):
    """`--compare` needs a schema whose DDL the migrations actually emit.

    The double for diff.plan() (scope 13) creates tables, columns and indexes but no foreign
    keys, so the FK-free shape is the one that round-trips.
    """

    schema_tables = [mocks.users_table()]

    def setUp(self):
        super().setUp()
        self.generate("users")
        self.assert_ok(self.run_cli("migrate"))

    def test_an_up_to_date_database_matches_the_project(self):
        payload = self.assert_ok(self.run_cli("pull", "--compare", "--print"))
        self.assertTrue(payload["comparison"]["matchesProject"], payload["comparison"]["changes"])
        self.assertEqual([], payload["comparison"]["changes"])
        self.assertIn("project match: yes", self.run_text("pull", "--compare", "--print").stdout)

    def test_an_index_the_database_lacks_is_reported_as_work_to_do(self):
        self.exec_sql('drop index "users_email_unique"')
        payload = self.assert_ok(self.run_cli("pull", "--compare", "--print"))
        self.assertFalse(payload["comparison"]["matchesProject"])
        # Changes read database -> project, so a missing index shows up as something to add.
        self.assertEqual(["users: +index users_email_unique"], payload["comparison"]["changes"])

    def test_a_table_the_schema_does_not_have_is_reported(self):
        self.exec_sql('create table "audit" ("id" text)')
        payload = self.assert_ok(self.run_cli("pull", "--compare", "--print"))
        self.assertFalse(payload["comparison"]["matchesProject"])
        self.assertEqual(["- table audit"], payload["comparison"]["changes"])


class PullWideSchemaTests(ProjectTestCase):
    def test_many_columns_are_truncated_in_the_text_report(self):
        table = mocks.make_table("wide", columns=[mocks.column("c%d" % i) for i in range(9)], primary_key=["c0"])
        self.set_schema(core_schema("sqlite", [table]))
        self.generate("wide")
        self.assert_ok(self.run_cli("migrate"))
        text = self.run_text("pull", "--print").stdout
        self.assertIn("  wide(c0, c1, c2, c3, c4, c5, +3)", text)


if __name__ == "__main__":
    unittest.main()
