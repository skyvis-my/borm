"""bloodflow.json discovery, resolution and validation."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cli import config as config_module
from cli.errors import ConfigError


class ConfigTestCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="bloodflow-config-")
        self.root = Path(holder.name).resolve()
        self.addCleanup(holder.cleanup)

    def write(self, relative, document):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document) if isinstance(document, (dict, list)) else str(document),
                        encoding="utf-8")
        return path


class DiscoveryTests(ConfigTestCase):
    def test_finds_the_file_in_a_parent_directory(self):
        self.write("bloodflow.json", {"dialect": "sqlite"})
        nested = self.root / "a" / "b" / "c"
        nested.mkdir(parents=True)
        found = config_module.discover(str(nested))
        self.assertEqual(self.root / "bloodflow.json", found)

    def test_alternate_filename(self):
        self.write("bloodflow.config.json", {"dialect": "sqlite"})
        self.assertEqual(self.root / "bloodflow.config.json", config_module.discover(str(self.root)))

    def test_nothing_found(self):
        self.assertIsNone(config_module.discover(str(self.root)))

    def test_load_without_a_file_yields_an_empty_config(self):
        config = config_module.Config.load(None, start=str(self.root))
        self.assertFalse(config.exists)
        self.assertEqual({}, config.data)
        with self.assertRaises(ConfigError) as caught:
            config.require()
        self.assertIn("no bloodflow.json found", str(caught.exception))

    def test_load_accepts_a_directory(self):
        self.write("proj/bloodflow.json", {"dialect": "sqlite"})
        config = config_module.Config.load(str(self.root / "proj"))
        self.assertTrue(config.exists)
        self.assertEqual(self.root / "proj", config.root)
        with self.assertRaises(ConfigError):
            config_module.Config.load(str(self.root / "missing"))

    def test_invalid_json_or_type(self):
        self.write("bad.json", "{ nope")
        with self.assertRaises(ConfigError) as caught:
            config_module.Config.load(str(self.root / "bad.json"))
        self.assertIn("invalid JSON", str(caught.exception))
        self.write("list.json", [1, 2])
        with self.assertRaises(ConfigError):
            config_module.Config.load(str(self.root / "list.json"))


class AccessorTests(ConfigTestCase):
    def config(self, document):
        path = self.write("bloodflow.json", document)
        return config_module.Config.load(str(path))

    def test_paths_resolve_against_the_config_directory(self):
        config = self.config({"dialect": "sqlite", "out": "db/migrations", "meta": "db/meta", "schema": "db/schema"})
        self.assertEqual(self.root / "db" / "migrations", config.migrations_dir)
        self.assertEqual(self.root / "db" / "meta", config.meta_dir)
        self.assertEqual(["db/schema"], config.schema_entries)
        self.assertEqual(self.root / "abs" / "x", config.resolve("abs/x"))
        self.assertEqual(Path("/abs/x"), config.resolve("/abs/x"))

    def test_defaults(self):
        config = self.config({"dialect": "sqlite"})
        self.assertEqual(self.root / "migrations", config.migrations_dir)
        self.assertEqual(self.root / "migrations" / "meta", config.meta_dir)
        self.assertEqual(["schema"], config.schema_entries)
        self.assertEqual(7, config.snapshot_version)
        self.assertFalse(config.strict)
        self.assertFalse(config.allow_destructive)
        self.assertEqual({"host": "127.0.0.1", "port": 4929, "readOnly": True}, config.studio)

    def test_dialect_normalization_and_inference(self):
        self.assertEqual("postgresql", self.config({"dialect": "postgres"}).dialect)
        self.assertEqual("", self.config({}).dialect)
        self.assertEqual("sqlite", self.config({"db": "file:./dev.sqlite"}).dialect)
        self.assertEqual("postgresql", self.config({"db": "postgresql://localhost/x"}).dialect)
        with self.assertRaises(Exception):
            self.config({"dialect": "mysql"}).dialect

    def test_schema_entries_must_be_string_or_list(self):
        self.assertEqual(["a", "b"], self.config({"schema": ["a", "b"]}).schema_entries)
        with self.assertRaises(ConfigError):
            self.config({"schema": {"a": 1}}).schema_entries

    def test_snapshot_version_must_be_an_integer(self):
        with self.assertRaises(ConfigError):
            self.config({"snapshotVersion": "seven"}).snapshot_version

    def test_studio_validation(self):
        config = self.config({"studio": {"host": "0.0.0.0", "port": "8123", "readOnly": False}})
        self.assertEqual({"host": "0.0.0.0", "port": 8123, "readOnly": False}, config.studio)
        with self.assertRaises(ConfigError):
            self.config({"studio": "on"}).studio
        with self.assertRaises(ConfigError):
            self.config({"studio": {"port": "now"}}).studio

    def test_db_url_precedence_flag_env_file(self):
        config = self.config({"db": "from-file.db", "dbEnv": "BLOODFLOW_TEST_URL"})
        self.assertEqual("from-file.db", config.db_url())
        with mock.patch.dict(os.environ, {"BLOODFLOW_TEST_URL": "from-env.db"}):
            self.assertEqual("from-env.db", config.db_url())
            self.assertEqual("from-flag.db", config.db_url("from-flag.db"))

    def test_db_url_accepts_snake_and_camel_keys(self):
        self.assertEqual("a.db", self.config({"dbUrl": "a.db"}).db_url())
        self.assertEqual("b.db", self.config({"db_url": "b.db"}).db_url())

    def test_to_dict_reports_resolved_paths(self):
        config = self.config({"dialect": "sqlite", "out": "m"})
        document = config.to_dict()
        self.assertEqual(str(self.root / "m"), document["resolved"]["migrationsDir"])
        self.assertEqual("sqlite", document["resolved"]["dialect"])
        self.assertEqual(["sqlite", "postgresql", "d1"], document["resolved"]["supportedDialects"])


class IssuesTests(ConfigTestCase):
    def config(self, document):
        path = self.write("bloodflow.json", document)
        return config_module.Config.load(str(path))

    def test_missing_file_is_an_error(self):
        config = config_module.Config.load(None, start=str(self.root))
        self.assertEqual([("error", "config file not found")],
                         [(item["severity"], item["message"]) for item in config.issues()])

    def test_unknown_key_and_missing_defaults(self):
        config = self.config({"dialect": "sqlite", "mystery": 1, "another": 2})
        findings = config.issues()
        self.assertTrue(any("unknown config key" in item["message"] for item in findings))
        self.assertEqual(2, sum(1 for item in findings if "unknown config key" in item["message"]))
        self.assertTrue(any("no schema paths configured" in item["message"] for item in findings))
        self.assertTrue(any("no connection URL configured" in item["message"] for item in findings))

    def test_bad_dialect_is_an_error(self):
        config = self.config({"dialect": "oracle"})
        self.assertTrue(any(item["severity"] == "error" and "unsupported dialect" in item["message"]
                            for item in config.issues()))

    def test_a_complete_project_has_only_clean_findings(self):
        config = self.config({"dialect": "sqlite", "schema": ["schema"], "db": "dev.db"})
        self.assertEqual([], [item for item in config.issues() if item["severity"] == "error"])
        self.assertEqual([], [item for item in config.issues() if item["severity"] == "warning"])

    def test_default_document_is_self_consistent(self):
        document = config_module.default_document(dialect="d1", db_url="x", project_name="p")
        self.write("bloodflow.json", document)
        config = config_module.Config.load(str(self.root / "bloodflow.json"))
        self.assertEqual("d1", config.dialect)
        self.assertEqual([], [item for item in config.issues() if item["severity"] == "error"])


if __name__ == "__main__":
    unittest.main()
