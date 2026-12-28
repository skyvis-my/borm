"""`bloodflow init` scaffolds a project the rest of the CLI can read."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from cli import config as config_module
from cli import main as cli_main
from cli import schema as schema_module
from cli.commands import init as init_command


class InitTestCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="bloodflow-init-")
        self.root = Path(holder.name).resolve()
        self.addCleanup(holder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())

    def run_init(self, *argv, json_mode=True, cwd=None) -> tuple:
        args = ["init"] + [str(item) for item in argv] + (["--json"] if json_mode else [])
        out, err = io.StringIO(), io.StringIO()
        original = os.getcwd()
        if cwd is not None:
            os.chdir(str(cwd))
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cli_main.main(args + ([] if cwd is None else []))
        finally:
            if cwd is not None:
                os.chdir(original)
        payload = json.loads(out.getvalue()) if json_mode and out.getvalue().strip() else None
        return code, payload, out.getvalue(), err.getvalue()

    def init(self, *argv, **kwargs) -> dict:
        code, payload, out, err = self.run_init(*argv, **kwargs)
        return {"code": code, "payload": payload, "stdout": out, "stderr": err}

    def created(self, relative) -> Path:
        return self.root / relative

    def read_json(self, relative) -> dict:
        return json.loads(self.created(relative).read_text(encoding="utf-8"))


class ScaffoldTests(InitTestCase):
    def test_default_project_layout(self):
        result = self.init("--dir", self.root, "--name", "demo", "--db-url", "dev.db")
        self.assertEqual(0, result["code"], result["stderr"])
        payload = result["payload"]
        self.assertEqual(True, payload["ok"])
        self.assertEqual("init", payload["command"])
        self.assertEqual(str(self.root / "bloodflow.json"), payload["config"])
        self.assertEqual("sqlite", payload["dialect"])
        self.assertTrue(self.created("bloodflow.json").is_file())
        self.assertTrue(self.created("schema/0001_core.json").is_file())
        self.assertTrue(self.created("migrations").is_dir())
        self.assertTrue(self.created("migrations/meta/_journal.json").is_file())
        self.assertTrue(self.created("migrations/meta/README").is_file())
        self.assertEqual(
            [str(self.created(name)) for name in ("bloodflow.json", "schema/0001_core.json",
                                                  "migrations/meta/_journal.json", "migrations/meta/README")],
            payload["created"])
        self.assertEqual([], payload["skipped"])
        self.assertIn("bloodflow generate", payload["next"][0])

    def test_written_files_are_valid(self):
        self.init("--dir", self.root, "--name", "demo")
        config = self.read_json("bloodflow.json")
        self.assertEqual({"dialect": "sqlite", "out": "migrations", "schema": ["schema"], "projectName": "demo"},
                         {key: config[key] for key in ("dialect", "out", "schema", "projectName")})
        self.assertEqual({"version": "7", "dialect": "sqlite", "entries": []},
                         self.read_json("migrations/meta/_journal.json"))
        schema = self.read_json("schema/0001_core.json")
        self.assertEqual([], schema_module.iter_issues(schema, "schema/0001_core.json"))
        self.assertEqual(["users", "orders"], [table["name"] for table in schema["tables"]])
        orders = schema["tables"][1]
        self.assertEqual("users", schema["tables"][0]["name"])
        self.assertEqual({"name": "orders_user_fk", "columns": ["userId"],
                          "references": {"table": "users", "columns": ["id"]}, "onDelete": "cascade"},
                         orders["foreignKeys"][0])

    def test_the_scaffold_loads_back_through_the_cli_layers(self):
        self.init("--dir", self.root, "--name", "demo")
        loaded = config_module.Config.load(str(self.root))
        self.assertEqual("sqlite", loaded.dialect)
        self.assertEqual(self.created("migrations"), loaded.migrations_dir)
        self.assertEqual(self.created("migrations/meta"), loaded.meta_dir)
        merged = schema_module.load_paths(loaded.root, loaded.schema_entries, dialect=loaded.dialect)
        counts = schema_module.summarize(merged)
        self.assertEqual(["sqlite", 2, 7, 2, 1, 2],
                         [merged["dialect"]] + [counts[key] for key in
                                                ("tables", "columns", "indexes", "foreignKeys", "primaryKeys")])

    def test_dialect_changes_column_types(self):
        for dialect, created_at in (("sqlite", "text"), ("postgresql", "timestamp with time zone"),
                                    ("d1", "text")):
            with self.subTest(dialect=dialect):
                holder = tempfile.TemporaryDirectory(prefix="bloodflow-init-")
                self.addCleanup(holder.cleanup)
                target = Path(holder.name).resolve()
                self.assertEqual(0, self.init("--dir", target, "--dialect", dialect)["code"])
                schema = json.loads((target / "schema/0001_core.json").read_text(encoding="utf-8"))
                self.assertEqual(dialect, schema["dialect"])
                users = {column["name"]: column for column in schema["tables"][0]["columns"]}
                self.assertEqual(created_at, users["createdAt"]["type"])
                self.assertEqual(dialect, json.loads((target / "bloodflow.json").read_text())["dialect"])

    def test_project_name_defaults_to_the_directory(self):
        holder = tempfile.TemporaryDirectory(prefix="bloodflow-named-")
        self.addCleanup(holder.cleanup)
        target = Path(holder.name).resolve()
        self.assertEqual(0, self.init("--dir", target)["code"])
        self.assertEqual(target.name, json.loads((target / "bloodflow.json").read_text())["projectName"])

    def test_current_directory_is_the_default(self):
        os.chdir(str(self.root))
        code, payload, out, err = self.run_init()
        self.assertEqual(0, code, err)
        self.assertEqual(str(self.root), payload["root"])
        self.assertTrue(self.created("bloodflow.json").is_file())

    def test_custom_directories(self):
        self.init("--dir", self.root, "--schema-dir", "drizzle", "--directory", "db/migrations")
        config = self.read_json("bloodflow.json")
        self.assertEqual(["drizzle"], config["schema"])
        self.assertEqual("db/migrations", config["out"])
        self.assertTrue(self.created("drizzle/0001_core.json").is_file())
        self.assertTrue(self.created("db/migrations/meta/_journal.json").is_file())

    def test_no_example_skips_the_schema_file(self):
        result = self.init("--dir", self.root, "--no-example")
        self.assertEqual(0, result["code"])
        self.assertFalse(self.created("schema").exists())
        self.assertIsNone(result["payload"]["schemaFile"])
        self.assertNotIn(str(self.created("schema/0001_core.json")), result["payload"]["created"])

    def test_db_url_is_recorded(self):
        self.init("--dir", self.root, "--db-url", "postgresql://localhost/app")
        self.assertEqual("postgresql://localhost/app", self.read_json("bloodflow.json")["db"])


class IdempotenceTests(InitTestCase):
    def test_existing_config_needs_force(self):
        self.init("--dir", self.root)
        self.created("bloodflow.json").write_text('{"dialect": "sqlite", "out": "keepme"}\n', encoding="utf-8")
        result = self.init("--dir", self.root)
        self.assertEqual(5, result["code"])
        self.assertIn("already exists", result["payload"]["error"])
        self.assertIn("--force", result["payload"]["hint"])
        self.assertEqual('{"dialect": "sqlite", "out": "keepme"}\n',
                         self.created("bloodflow.json").read_text(encoding="utf-8"))

    def test_force_replaces_only_the_config(self):
        self.init("--dir", self.root)
        self.created("schema/0001_core.json").write_text('{"dialect": "sqlite", "tables": []}\n', encoding="utf-8")
        result = self.init("--dir", self.root, "--force", "--dialect", "postgresql")
        self.assertEqual(0, result["code"], result["stderr"])
        self.assertEqual("postgresql", self.read_json("bloodflow.json")["dialect"])
        # The example schema file is kept, so local edits survive a forced re-init.
        self.assertEqual('{"dialect": "sqlite", "tables": []}\n',
                         self.created("schema/0001_core.json").read_text(encoding="utf-8"))
        self.assertIn(str(self.created("schema/0001_core.json")), result["payload"]["skipped"])
        self.assertIn(str(self.created("migrations/meta/_journal.json")), result["payload"]["skipped"])

    def test_second_run_is_a_no_op_then_force(self):
        first = self.init("--dir", self.root)
        self.assertEqual(0, first["code"])
        second = self.init("--dir", self.root, "--force")
        self.assertEqual(0, second["code"])
        self.assertEqual(4, len(first["payload"]["created"]))
        self.assertEqual(["bloodflow.json"],
                         [Path(path).name for path in second["payload"]["created"]])
        self.assertEqual(3, len(second["payload"]["skipped"]))


class DryRunTests(InitTestCase):
    def test_dry_run_writes_nothing(self):
        result = self.init("--dir", self.root, "--dry-run")
        self.assertEqual(0, result["code"], result["stderr"])
        self.assertEqual([], list(self.root.iterdir()))
        payload = result["payload"]
        self.assertTrue(payload["dryRun"])
        self.assertEqual([], payload["created"])
        self.assertEqual([str(self.created("bloodflow.json")), str(self.created("schema/0001_core.json")),
                          str(self.created("migrations")) + "/", str(self.created("migrations/meta")) + "/"],
                         payload["wouldWrite"])

    def test_dry_run_with_no_example(self):
        result = self.init("--dir", self.root, "--dry-run", "--no-example")
        self.assertNotIn(str(self.created("schema/0001_core.json")), result["payload"]["wouldWrite"])


class ValidationTests(InitTestCase):
    def test_unknown_dialect_is_rejected(self):
        result = self.init("--dir", self.root, "--dialect", "mysql")
        self.assertEqual(3, result["code"])
        self.assertIn("mysql", result["payload"]["error"])
        self.assertEqual([], list(self.root.iterdir()))

    def test_dialect_aliases_are_normalized(self):
        result = self.init("--dir", self.root, "--dialect", "postgres")
        self.assertEqual(0, result["code"], result["stderr"])
        self.assertEqual("postgresql", result["payload"]["dialect"])

    def test_text_output(self):
        code, payload, out, err = self.run_init("--dir", self.root, json_mode=False)
        self.assertEqual(0, code, err)
        self.assertIsNone(payload)
        lines = out.splitlines()
        self.assertEqual("initialized %s (sqlite)" % self.root, lines[0])
        self.assertTrue(any(line.startswith("  created ") for line in lines))
        self.assertTrue(any(line.startswith("  next:") for line in lines))
        self.assertIn("`bloodflow init`", self.created("migrations/meta/README").read_text(encoding="utf-8"))


class ExampleSchemaTests(unittest.TestCase):
    def test_example_schema_passes_validation_for_every_dialect(self):
        for dialect in ("sqlite", "postgresql", "d1"):
            with self.subTest(dialect=dialect):
                schema = init_command.example_schema(dialect)
                self.assertEqual([], schema_module.iter_issues(schema, dialect))
                counts = schema_module.summarize(schema)
                self.assertEqual([2, 7, 2, 1, 2],
                                 [counts[key] for key in ("tables", "columns", "indexes", "foreignKeys", "primaryKeys")])

    def test_normalize_dialect_errors(self):
        self.assertEqual("postgresql", schema_module.normalize_dialect("PG", "--dialect"))
        with self.assertRaises(Exception) as caught:
            schema_module.normalize_dialect("mysql", "--dialect")
        self.assertIn("mysql", str(caught.exception))
        self.assertEqual("sqlite", init_command.example_schema("sqlite")["dialect"])


if __name__ == "__main__":
    unittest.main()
