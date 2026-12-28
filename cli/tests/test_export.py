"""`bloodflow export` - schema, snapshot, SQL, markdown and bundle output."""

from __future__ import annotations

import json
from pathlib import Path

import unittest
from cli.commands import export as export_module
from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


class ExportJsonTests(ProjectTestCase):
    def test_json_to_stdout(self):
        result = self.run_text("export", "--format", "json")
        self.assertEqual(0, result.code, result.error())
        document = json.loads(result.stdout)
        self.assertEqual("sqlite", document["dialect"])
        self.assertEqual(["users", "orders"], [table["name"] for table in document["tables"]])
        self.assertEqual({"name", "columns", "primaryKey", "indexes", "foreignKeys"},
                         set(document["tables"][0]))

    def test_json_mode_wraps_the_artifact(self):
        payload = self.assert_ok(self.run_cli("export", "--format", "json"))
        self.assertEqual("json", payload["format"])
        self.assertEqual("sqlite", payload["dialect"])
        self.assertIsNone(payload["out"])
        self.assertEqual(len(payload["text"].encode("utf-8")), payload["bytes"])
        self.assertTrue(payload["text"].endswith("\n"))
        self.assertEqual({"dialect": "sqlite", "tables": 2, "columns": 6},
                         {key: payload["summary"][key] for key in ("dialect", "tables", "columns")})

    def test_default_format_is_json(self):
        self.assertEqual(json.loads(self.run_cli("export").payload["text"]),
                         json.loads(self.run_cli("export", "--format", "json").payload["text"]))

    def test_output_file(self):
        payload = self.assert_ok(self.run_cli("export", "--format", "json", "-o", "dist/schema.json"))
        self.assertEqual(str(self.path("dist", "schema.json")), payload["out"])
        # The artifact went to the file, so stdout only carries the report.
        self.assertNotIn("text", payload)
        self.assertEqual(payload["bytes"], len(self.read("dist/schema.json").encode("utf-8")))
        self.assertEqual(2, json.loads(self.read("dist/schema.json"))["tables"].__len__())
        self.assertIn("exported schema.json", self.run_text("export", "-o", "dist/other.json").stdout)

    def test_existing_output_needs_force(self):
        self.write("dist/schema.json", "keep me")
        result = self.run_cli("export", "-o", "dist/schema.json")
        self.assertEqual(3, result.code)
        self.assertIn("already exists", result.payload["error"])
        self.assertIn("--force", result.payload["hint"])
        self.assertEqual("keep me", self.read("dist/schema.json"))
        self.assertEqual(0, self.run_cli("export", "-o", "dist/schema.json", "--force").code)
        self.assertNotEqual("keep me", self.read("dist/schema.json"))

    def test_schema_override(self):
        self.write("alt/small.json", core_schema("sqlite", [mocks.make_table("logs",
                                                                          columns=[mocks.column("id")],
                                                                          primary_key=["id"])]))
        payload = self.assert_ok(self.run_cli("export", "--schema", "alt/small.json"))
        self.assertEqual(1, payload["summary"]["tables"])
        self.assertEqual(["logs"], [table["name"] for table in json.loads(payload["text"])["tables"]])


class ExportSqlTests(ProjectTestCase):
    def test_sql_artifact_is_a_migration_ready_script(self):
        payload = self.assert_ok(self.run_cli("export", "--format", "sql"))
        text = payload["text"]
        self.assertTrue(text.startswith("-- bloodflow schema export\n-- dialect: sqlite\n\n"))
        self.assertIn('create table "users" (', text)
        self.assertIn('create unique index "users_email_unique"', text)
        self.assertEqual(3, text.count("--> statement-breakpoint"))
        self.assertEqual(4, len(payload["text"].split("--> statement-breakpoint")))

    def test_sql_needs_the_diff_scope(self):
        modules = dict(self.modules)
        modules.pop("diff")
        result = self.run_cli("export", "--format", "sql", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("cannot export schema changes", result.payload["error"])
        self.assertIn("scope 13", result.payload["hint"])


class ExportSnapshotTests(ProjectTestCase):
    def test_snapshot_envelope(self):
        payload = self.assert_ok(self.run_cli("export", "--format", "snapshot"))
        document = json.loads(payload["text"])
        self.assertEqual({"version", "dialect", "id", "prevId", "data"}, set(document))
        self.assertEqual("7", document["version"])
        self.assertEqual(["users", "orders"], [table["name"] for table in document["data"]["tables"]])
        self.assertEqual(1, len(mocks.impl(self.modules, "snapshots").dumps_calls))
        self.assertEqual(6, sum(len(table["columns"]) for table in document["data"]["tables"]))

    def test_non_string_snapshot_is_rejected(self):
        self.modules["snapshots"].dumps = lambda schema, **kwargs: {"version": "7"}
        result = self.run_cli("export", "--format", "snapshot")
        self.assertEqual(3, result.code)
        self.assertIn("expected str", result.payload["error"])

    def test_bytes_snapshot_is_decoded(self):
        payload = self.assert_ok(self.run_cli("export", "--format", "snapshot", "-o", "snap.json"))
        self.assertIn('"version": "7"', self.read("snap.json"))

    def test_missing_snapshots_scope(self):
        modules = dict(self.modules)
        modules.pop("snapshots")
        result = self.run_cli("export", "--format", "snapshot", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("snapshots is not available", result.payload["error"])


class ExportMarkdownTests(ProjectTestCase):
    def markdown(self):
        return self.assert_ok(self.run_cli("export", "--format", "markdown"))["text"]

    def test_document_structure(self):
        text = self.markdown()
        lines = text.splitlines()
        self.assertEqual("# test-project", lines[0])
        self.assertEqual("", lines[1])
        self.assertIn("Dialect `sqlite` - 2 table(s), 6 column(s), 2 index(es), 1 foreign key(s).", text)
        self.assertIn("## users", text)
        self.assertIn("## orders", text)
        self.assertIn("| column | type | null | default | keys |", text)
        self.assertIn("| `id` | `text` | no | - | PK |", text)
        self.assertIn("| `name` | `text` | yes | - | - |", text)
        self.assertIn("| `total` | `numeric` | no | `0` | - |", text)
        self.assertIn("| `userId` | `text` | no | - | FK |", text)
        self.assertIn("- unique `users_email_unique` (email)", text)
        self.assertIn("- index `orders_user_idx` (userId)", text)
        self.assertIn("- foreign key `orders_user_fk`: (userId) -> users(id) on delete CASCADE", text)
        self.assertTrue(text.endswith("\n"))

    def test_title_option(self):
        text = self.assert_ok(self.run_cli("export", "--format", "markdown", "--title", "Team DB"))["text"]
        self.assertEqual("# Team DB", text.splitlines()[0])

    def test_markdown_for_an_empty_schema(self):
        self.path("schema", "0001_core.json").unlink()
        self.write("schema/0001_core.json", core_schema("sqlite", []))
        text = self.markdown()
        self.assertIn("0 table(s), 0 column(s)", text)
        self.assertNotIn("## ", text)

    def test_build_rejects_an_unknown_format(self):
        with self.assertRaises(Exception) as caught:
            export_module.build(None, "yaml", core_schema("sqlite", []), "sqlite", "t")
        self.assertIn("unknown export format", str(caught.exception))


class ExportBundleTests(ProjectTestCase):
    def test_all_needs_a_directory(self):
        result = self.run_cli("export", "--format", "all")
        self.assertEqual(2, result.code)
        self.assertIn("--format all needs --out DIR", result.payload["error"])

    def test_bundle_writes_every_artifact_plus_a_manifest(self):
        payload = self.assert_ok(self.run_cli("export", "--format", "all", "--out", "dist"))
        self.assertEqual("all", payload["format"])
        self.assertEqual(str(self.path("dist")), payload["directory"])
        names = sorted(path.name for path in self.path("dist").iterdir())
        self.assertEqual(["manifest.json", "schema.json", "schema.md", "schema.snapshot.json", "schema.sql"], names)
        self.assertEqual(names, sorted(Path(item).name for item in payload["written"]))
        manifest = self.read_json("dist/manifest.json")
        self.assertEqual(1, manifest["version"])
        self.assertEqual("bloodflow-cli 0.1.0", manifest["generator"])
        self.assertEqual("sqlite", manifest["dialect"])
        self.assertEqual(2, manifest["summary"]["tables"])
        self.assertEqual(["schema.json", "schema.md", "schema.snapshot.json", "schema.sql"],
                         sorted(manifest["files"]))
        self.assertIn("exported 5 file(s)", self.run_text("export", "--format", "all", "--out", "dist2").stdout)

    def test_non_empty_directory_needs_force(self):
        self.write("dist/keep.txt", "x")
        result = self.run_cli("export", "--format", "all", "--out", "dist")
        self.assertEqual(3, result.code)
        self.assertIn("is not empty", result.payload["error"])
        self.assertIn("--force", result.payload["hint"])
        self.assertEqual(0, self.run_cli("export", "--format", "all", "--out", "dist", "--force").code)

    def test_a_missing_sibling_only_skips_its_artifact(self):
        modules = dict(self.modules)
        modules.pop("snapshots")
        payload = self.assert_ok(self.run_cli("export", "--format", "all", "--out", "dist", modules=modules))
        names = sorted(path.name for path in self.path("dist").iterdir())
        self.assertEqual(["manifest.json", "schema.json", "schema.md", "schema.sql"], names)
        self.assertEqual(4, len(payload["written"]))
        self.assertEqual(3, len(self.read_json("dist/manifest.json")["files"]))

    def test_bundle_output_is_project_relative(self):
        payload = self.assert_ok(self.run_cli("export", "--format", "all", "--out", "nested/dist"))
        self.assertTrue(self.path("nested", "dist", "schema.sql").is_file())
        self.assertEqual(str(self.path("nested", "dist")), payload["directory"])


if __name__ == "__main__":
    unittest.main()
