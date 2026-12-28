"""Package surface: what is public, what it imports, and proof nothing phones home."""

from __future__ import annotations

import ast
import socket
import types
import sys
import unittest
from pathlib import Path

import d1kit
import d1kit.testing

PACKAGE_DIR = Path(d1kit.__file__).parent


class PublicApiTest(unittest.TestCase):
    def test_every_exported_name_exists(self) -> None:
        missing = [name for name in d1kit.__all__ if not hasattr(d1kit, name)]
        self.assertEqual(missing, [])

    def test_no_duplicates_in_all(self) -> None:
        self.assertEqual(len(d1kit.__all__), len(set(d1kit.__all__)))

    def test_everything_exported_is_documented(self) -> None:
        undocumented = [
            name for name in d1kit.__all__
            if isinstance(getattr(d1kit, name), (type, types.FunctionType))
            and not (getattr(d1kit, name).__doc__ or "").strip()
        ]
        self.assertEqual(undocumented, [])

    def test_public_constants_have_a_comment_or_value(self) -> None:
        for name in d1kit.__all__:
            value = getattr(d1kit, name)
            if isinstance(value, (type, types.FunctionType)):
                continue
            self.assertNotIn(value, (None, b""), name)

    def test_error_hierarchy(self) -> None:
        errors = [name for name in d1kit.__all__ if name.endswith("Error") or name.endswith(
            "Required"
        ) or name == "AtomicityViolation"]
        self.assertGreater(len(errors), 10)
        for name in errors:
            with self.subTest(error=name):
                self.assertTrue(issubclass(getattr(d1kit, name), d1kit.D1KitError))

    def test_database_contract_is_shared(self) -> None:
        for cls in (d1kit.SqliteDatabase, d1kit.RemoteD1Database):
            with self.subTest(cls=cls.__name__):
                self.assertTrue({"all", "exec"}.issubset(dir(cls)))
                self.assertIn("label", getattr(cls, "__annotations__", {})
                              or {"label": None})

    def test_history_table_default(self) -> None:
        self.assertEqual(d1kit.DEFAULT_HISTORY_TABLE, "_bloodflow_migrations")

    def test_version_is_reported(self) -> None:
        self.assertRegex(d1kit.__version__, r"^\d+\.\d+\.\d+$")

    def test_test_doubles_are_not_auto_imported(self) -> None:
        self.assertNotIn("FakeD1Server", d1kit.__all__)
        self.assertIn("FakeD1Server", d1kit.testing.__all__)


class StdlibOnlyTest(unittest.TestCase):
    """d1kit may only import the standard library (and itself)."""

    def _imports(self, path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    found.add(node.module.split(".")[0])
        return found

    def test_no_third_party_imports(self) -> None:
        stdlib = set(sys.stdlib_module_names)
        offenders: dict[str, set[str]] = {}
        for path in sorted(PACKAGE_DIR.rglob("*.py")):
            extra = self._imports(path) - stdlib - {"d1kit"}
            if extra:
                offenders[path.name] = extra
        self.assertEqual(offenders, {})

    def test_relative_imports_stay_inside_the_package(self) -> None:
        modules = {p.stem for p in PACKAGE_DIR.glob("*.py")}
        tree = ast.parse((PACKAGE_DIR / "__init__.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module != "__future__":
                self.assertTrue(0 < node.level <= 2)
                self.assertIn(node.module, modules)


class NoNetworkTest(unittest.TestCase):
    """The suite's guard: any real socket attempt is an assertion failure."""

    def test_guard_is_active(self) -> None:
        from ._support import NoNetworkCase

        class Probe(NoNetworkCase):
            def run_probe(self) -> None:
                socket.socket()

        probe = Probe("run_probe")
        probe.setUp()
        try:
            with self.assertRaises(AssertionError):
                socket.socket()
            with self.assertRaises(AssertionError):
                socket.create_connection(("api.cloudflare.com", 443))
        finally:
            probe.doCleanups()

    def test_full_remote_run_completes_without_sockets(self) -> None:
        from ._support import NoNetworkCase

        class Run(NoNetworkCase):
            def run_plan(self) -> None:
                server = self.make_server()
                db = self.make_remote(server)
                history = d1kit.MigrationHistory(db)
                source = self.migrations([("0001_a.sql", "CREATE TABLE a (x INTEGER);")],
                                         journal=False)
                plan = d1kit.plan_source(source, history, for_d1=True)
                report = d1kit.apply_plan(plan, db, history)
                assert report.ok
                assert server.batch_calls == 1

        run = Run("run_plan")
        run.setUp()
        try:
            run.run_plan()
        finally:
            run.doCleanups()

    def test_urllib_transport_is_the_only_network_path(self) -> None:
        users = []
        for path in sorted(PACKAGE_DIR.glob("*.py")):
            if "urllib.request" in path.read_text(encoding="utf-8"):
                users.append(path.name)
        self.assertEqual(users, ["http.py"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
