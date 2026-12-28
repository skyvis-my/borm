"""Shared scaffolding for the CLI tests: a temp project plus a `bloodflow` runner."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cli import main as cli_main

from . import mocks
from .mocks import core_schema  # noqa: F401 - re-exported for command tests


class Result:
    def __init__(self, code: int, stdout: str, stderr: str, argv):
        self.code = code
        self.stdout = stdout
        self.stderr = stderr
        self.argv = argv

    @property
    def payload(self) -> dict:
        if not self.stdout.strip():
            raise AssertionError("no JSON output for %s (stderr: %s)" % (" ".join(self.argv), self.stderr.strip()))
        return json.loads(self.stdout)

    @property
    def lines(self) -> list:
        return self.stdout.splitlines()

    def error(self) -> str:
        return (self.stderr or self.stdout).strip()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<Result code=%d argv=%r out=%r>" % (self.code, self.argv, self.stdout[:400])


class ProjectTestCase(unittest.TestCase):
    """Base class: temp project on disk, mocked siblings injected, no cwd changes."""

    dialect = "sqlite"
    write_schema = True
    schema_tables = None

    def setUp(self) -> None:
        super().setUp()
        holder = tempfile.TemporaryDirectory(prefix="bloodflow-test-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.db_path = self.root / "dev.db"
        self.config_path = self.root / "bloodflow.json"
        self.modules = mocks.default_modules()
        self.write("bloodflow.json", self.config_document())
        if self.write_schema:
            self.write("schema/0001_core.json", core_schema(self.dialect, self.schema_tables))
        self.write("migrations/meta/_journal.json", {"version": "7", "dialect": self.dialect, "entries": []})

    def config_document(self) -> dict:
        return {
            "dialect": self.dialect,
            "schema": ["schema"],
            "out": "migrations",
            "db": str(self.db_path),
            "projectName": "test-project",
            "allowDestructive": False,
            "studio": {"host": "127.0.0.1", "port": 0},
        }

    # ------------------------------------------------------------------ io
    def path(self, *parts) -> Path:
        return self.root.joinpath(*parts)

    def write(self, relative, document) -> Path:
        target = self.path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(document, (dict, list)):
            target.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        else:
            target.write_text(str(document), encoding="utf-8")
        return target

    def read(self, relative) -> str:
        return self.path(relative).read_text(encoding="utf-8")

    def read_json(self, relative) -> dict:
        return json.loads(self.read(relative))

    def exists(self, relative) -> bool:
        return self.path(relative).exists()

    def journal_entries(self) -> list:
        return self.read_json("migrations/meta/_journal.json").get("entries", [])

    def migration_files(self) -> list:
        return sorted(p.name for p in self.path("migrations").glob("*.sql"))

    def set_schema(self, schema: dict) -> None:
        self.write("schema/0001_core.json", schema)

    # ----------------------------------------------------------------- run
    def run_cli(self, *argv, modules="same", env=None) -> Result:
        injected = self.modules if modules == "same" else modules
        args = ["--config", str(self.config_path)] + [str(item) for item in argv] + ["--json"]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            # Explicitly hide omitted modules even when the whole checkout is installed.
            modules_for_test = dict.fromkeys(("diff", "migrate", "snapshots", "introspect"))
            modules_for_test.update(injected or {})
            stack.enter_context(mock.patch.dict(sys.modules, modules_for_test))
            if env:
                stack.enter_context(mock.patch.dict(os.environ, env))
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            code = cli_main.main(args)
        return Result(code, stdout.getvalue(), stderr.getvalue(), args)

    def run_text(self, *argv, modules="same") -> Result:
        """Same invocation without --json, for the human renderer."""
        injected = self.modules if modules == "same" else modules
        args = ["--config", str(self.config_path)] + [str(item) for item in argv]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            # Explicitly hide omitted modules even when the whole checkout is installed.
            modules_for_test = dict.fromkeys(("diff", "migrate", "snapshots", "introspect"))
            modules_for_test.update(injected or {})
            stack.enter_context(mock.patch.dict(sys.modules, modules_for_test))
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            code = cli_main.main(args)
        return Result(code, stdout.getvalue(), stderr.getvalue(), args)

    # ----------------------------------------------------------------- db
    def exec_sql(self, *statements) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            for statement in statements:
                conn.execute(statement)
            conn.commit()
        finally:
            conn.close()

    def seed_db(self, *tables: str) -> None:
        """Create tables directly in the project database file."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        try:
            for statement in tables:
                conn.execute(statement)
            conn.commit()
        finally:
            conn.close()

    def table_names(self, db_path: Path = None) -> list:
        target = db_path or self.db_path
        if not Path(target).exists():
            return []
        conn = sqlite3.connect(str(target))
        try:
            return [row[0] for row in conn.execute(
                "select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name")]
        finally:
            conn.close()

    def columns(self, table: str, db_path: Path = None) -> list:
        conn = sqlite3.connect(str(db_path or self.db_path))
        try:
            return [(row[1], row[2]) for row in conn.execute('pragma table_info("%s")' % table)]
        finally:
            conn.close()

    def history_names(self, db_path: Path = None) -> list:
        conn = sqlite3.connect(str(db_path or self.db_path))
        try:
            return [row[0] for row in conn.execute("select name from bloodflow_migrations order by name")]
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

    # ------------------------------------------------------------- helpers
    def generate(self, name: str = "step", *argv) -> Result:
        result = self.run_cli("generate", "--name", name, *argv)
        self.assertEqual(0, result.code, result.error())
        return result

    def assert_ok(self, result: Result) -> dict:
        self.assertEqual(0, result.code, "expected success, got %d: %s" % (result.code, result.error()))
        return result.payload

    def use_siblings_from_sys_modules(self) -> None:
        """The fakes behave the same when the CLI imports them instead of injection."""
        for name, module in self.modules.items():
            sys.modules[name] = module
            self.addCleanup(sys.modules.pop, name, None)
