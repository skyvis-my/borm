"""Dispatcher, command registry and exit-code mapping for `bloodflow`."""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from cli import __version__
from cli import main as main_module
from cli.commands import BY_NAME, COMMAND_MODULES, COMMAND_ORDER
from cli.context import Context
from cli.errors import (CliError, ConfigError, ConfirmationError, DriftError, EXIT_INTERRUPTED, InvalidError,
                        SchemaError, UsageError)

PLAN_SCOPE_17_COMMANDS = ["init", "generate", "plan", "migrate", "status", "check", "pull", "push", "diff", "drift",
                          "baseline", "verify", "export", "explain", "benchmark", "studio"]


def _flags(parser) -> set:
    flags = set()
    for action in parser._actions:
        flags.update(action.option_strings)
    return flags


def _dispatch(run, *, json_mode: bool = False, quiet: bool = False, verbose: bool = False) -> dict:
    """Run a stand-in command module through main() and capture the outcome."""
    module = mock.Mock(NAME="plan", HELP="", DESCRIPTION="", add_arguments=lambda parser: None, run=run)
    out, err = io.StringIO(), io.StringIO()
    argv = ["plan"] + (["--json"] if json_mode else []) + (["--quiet"] if quiet else []) + (["--verbose"] if verbose else [])
    with mock.patch.dict(main_module.BY_NAME, {"plan": module}):
        with redirect_stdout(out), redirect_stderr(err):
            code = main_module.main(argv)
    return {
        "code": code,
        "stdout": out.getvalue(),
        "stderr": err.getvalue(),
        "payload": json.loads(out.getvalue()) if json_mode and out.getvalue().strip() else None,
    }


class RegistryTests(unittest.TestCase):
    def test_scope_17_commands_are_all_registered(self):
        self.assertEqual(PLAN_SCOPE_17_COMMANDS, COMMAND_ORDER)
        self.assertEqual(set(PLAN_SCOPE_17_COMMANDS), set(BY_NAME))
        self.assertEqual(len(COMMAND_ORDER), len(COMMAND_MODULES))

    def test_every_module_is_a_complete_command(self):
        for module in COMMAND_MODULES:
            with self.subTest(command=module.NAME):
                self.assertEqual(module.NAME, module.__name__.rsplit(".", 1)[-1])
                self.assertTrue(module.HELP, "missing HELP")
                self.assertTrue(module.DESCRIPTION.strip(), "missing DESCRIPTION")
                self.assertFalse(module.HELP.endswith("\n"))
                self.assertTrue(getattr(module, "__doc__", "").strip(), "missing module docstring")
                self.assertTrue(callable(module.add_arguments))
                self.assertTrue(callable(module.run))

    def test_global_options_reach_every_subcommand(self):
        subparsers = _subparsers()
        for name in COMMAND_ORDER:
            with self.subTest(command=name):
                flags = _flags(subparsers[name])
                self.assertIn("--json", flags)
                self.assertIn("--config", flags)
                self.assertIn("--quiet", flags)
                self.assertIn("--verbose", flags)
                self.assertIn("-h", flags)

    def test_command_help_documents_every_command(self):
        for name in COMMAND_ORDER:
            with self.subTest(command=name):
                out = io.StringIO()
                with self.assertRaises(SystemExit) as caught:
                    with redirect_stdout(out):
                        main_module.build_parser().parse_args([name, "--help"])
                self.assertEqual(0, caught.exception.code)
                text = out.getvalue()
                self.assertIn("usage: bloodflow %s" % name, text)
                self.assertIn(BY_NAME[name].DESCRIPTION.splitlines()[0], text)

    def test_top_level_help_lists_the_commands(self):
        out = io.StringIO()
        with self.assertRaises(SystemExit):
            with redirect_stdout(out):
                main_module.build_parser().parse_args(["--help"])
        text = out.getvalue()
        for name in COMMAND_ORDER:
            self.assertIn(name, text)
        self.assertIn("bloodflow init --dialect sqlite", text)


def _subparsers() -> dict:
    action = next(action for action in main_module.build_parser()._actions
                  if isinstance(action, argparse._SubParsersAction))
    return action.choices


class DispatchTests(unittest.TestCase):
    def test_no_command_prints_help_and_exits_usage(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(2, main_module.main([]))
        self.assertIn("usage: bloodflow", err.getvalue())
        self.assertIn("generate", err.getvalue())

    def test_unknown_command_and_flag_are_usage_errors(self):
        err = io.StringIO()
        for argv in (["nope"], ["status", "--nope"]):
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit) as caught:
                    with redirect_stderr(err):
                        main_module.main(argv)
                self.assertEqual(2, caught.exception.code)
        self.assertIn("invalid choice", err.getvalue())

    def test_global_options_work_before_and_after_the_command(self):
        cases = [
            (["--config", "a.json", "status", "--json"], ("a.json", True, False, False)),
            (["status", "--config", "b.json"], ("b.json", False, False, False)),
            (["-q", "--json", "plan", "-v"], (None, True, True, True)),
            (["plan", "--sql-only"], (None, False, False, False)),
            (["--json", "diff"], (None, True, False, False)),
        ]
        for argv, expected in cases:
            with self.subTest(argv=argv):
                args = vars(main_module.build_parser().parse_args(argv))
                self.assertEqual(expected, (args["config"], args["json_mode"], args["quiet"], args["verbose"]))

    def test_version_flag(self):
        out = io.StringIO()
        with self.assertRaises(SystemExit) as caught:
            with redirect_stdout(out):
                main_module.main(["--version"])
        self.assertEqual(0, caught.exception.code)
        self.assertIn(__version__, out.getvalue())

    def test_error_classes_map_to_documented_exit_codes(self):
        cases = [
            (CliError("boom"), 1),
            (UsageError("boom"), 2),
            (ConfigError("boom"), 3),
            (InvalidError("boom"), 3),
            (SchemaError("boom"), 3),
            (DriftError("boom"), 4),
            (ConfirmationError("boom"), 5),
        ]
        for error, code in cases:
            with self.subTest(error=type(error).__name__):
                result = _dispatch(lambda *a, error=error: (_ for _ in ()).throw(error))
                self.assertEqual(code, result["code"], result["stdout"] + result["stderr"])

    def test_explicit_exit_code_override(self):
        result = _dispatch(lambda *a: (_ for _ in ()).throw(CliError("boom", exit_code=6)))
        self.assertEqual(6, result["code"])

    def test_json_error_payload(self):
        result = _dispatch(lambda *a: (_ for _ in ()).throw(CliError("bad thing", hint="try this")), json_mode=True)
        self.assertEqual(1, result["code"])
        self.assertEqual({"ok": False, "command": "plan", "error": "bad thing", "hint": "try this", "exitCode": 1},
                         result["payload"])
        self.assertEqual("", result["stderr"].strip())

    def test_error_payload_carries_the_command_report(self):
        error = CliError("apply failed", hint="inspect status", data={"ok": True, "command": "migrate",
                                                                    "applied": ["0000_a.sql"], "files": 1})
        result = _dispatch(lambda *a: (_ for _ in ()).throw(error), json_mode=True)
        payload = result["payload"]
        self.assertEqual(1, result["code"])
        # The error fields win over the carried payload, and the report survives.
        self.assertFalse(payload["ok"])
        self.assertEqual("apply failed", payload["error"])
        self.assertEqual(["0000_a.sql"], payload["applied"])
        self.assertEqual(1, payload["files"])
        self.assertEqual(["ok", "command", "error", "applied", "files", "hint", "exitCode"], list(payload))

    def test_error_detail_lines_go_to_stderr(self):
        error = ConfirmationError("blocked", hint="use --allow-destructive", detail=["0001_a.sql: drop-table"])
        result = _dispatch(lambda *a: (_ for _ in ()).throw(error))
        self.assertEqual(5, result["code"])
        self.assertEqual("error: blocked\n  0001_a.sql: drop-table\nhint: use --allow-destructive",
                         result["stderr"].strip())
        self.assertEqual("", result["stdout"])

    def test_text_error_goes_to_stderr(self):
        result = _dispatch(lambda *a: (_ for _ in ()).throw(InvalidError("bad thing", hint="try this")))
        self.assertEqual(3, result["code"])
        self.assertEqual("error: bad thing\nhint: try this", result["stderr"].strip())
        self.assertEqual("", result["stdout"])

    def test_quiet_suppresses_the_hint(self):
        result = _dispatch(lambda *a: (_ for _ in ()).throw(InvalidError("bad thing", hint="try this")), quiet=True)
        self.assertEqual("error: bad thing", result["stderr"].strip())

    def test_unexpected_exception_is_wrapped(self):
        result = _dispatch(lambda *a: (_ for _ in ()).throw(RuntimeError("kaboom")))
        self.assertEqual(1, result["code"])
        self.assertIn("error: RuntimeError: kaboom", result["stderr"])
        self.assertIn("--verbose", result["stderr"])
        self.assertNotIn("Traceback", result["stderr"] + result["stdout"])

    def test_verbose_prints_the_traceback(self):
        result = _dispatch(lambda *a: (_ for _ in ()).throw(RuntimeError("kaboom")), verbose=True)
        self.assertEqual(1, result["code"])
        self.assertIn("Traceback (most recent call last)", result["stderr"])
        self.assertIn("RuntimeError: kaboom", result["stderr"])

    def test_run_return_value_is_the_exit_code(self):
        self.assertEqual(4, _dispatch(lambda *a: 4)["code"])
        self.assertEqual(0, _dispatch(lambda *a: None)["code"])

    def test_keyboard_interrupt_exit_code(self):
        result = _dispatch(lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
        self.assertEqual(EXIT_INTERRUPTED, result["code"])
        self.assertIn("interrupted", result["stderr"])

    def test_connections_close_even_when_the_command_fails(self):
        def run(args, ctx):
            ctx._connections.append(mock.Mock(close=lambda: closed.append(True)))
            raise CliError("boom")

        closed = []
        self.assertEqual(1, _dispatch(run)["code"])
        self.assertEqual([True], closed)

    def test_missing_config_is_an_invalid_exit(self):
        with tempfile.TemporaryDirectory(prefix="bloodflow-nocfg-") as tmp:
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main_module.main(["--config", str(Path(tmp) / "nowhere.json"), "status", "--json"])
            self.assertEqual(3, code)
            payload = json.loads(out.getvalue())
            self.assertFalse(payload["ok"])
            self.assertIn("config file not found", payload["error"])
            self.assertEqual(3, payload["exitCode"])
            self.assertEqual("", err.getvalue().strip())

    def test_config_discovery_failure_is_an_invalid_exit(self):
        original = os.getcwd()
        with tempfile.TemporaryDirectory(prefix="bloodflow-nocfg-") as tmp:
            os.chdir(tmp)
            try:
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = main_module.main(["status", "--json"])
            finally:
                os.chdir(original)
            self.assertEqual(3, code)
            self.assertIn("no bloodflow.json found", json.loads(out.getvalue())["error"])


class ModuleEntryPointTests(unittest.TestCase):
    def test_python_dash_m_cli(self):
        root = Path(__file__).resolve().parents[2]
        env = dict(os.environ, PYTHONPATH=str(root))
        version = subprocess.run([sys.executable, "-m", "cli", "--version"], cwd=str(root), env=env,
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(0, version.returncode, version.stderr)
        self.assertIn(__version__, version.stdout)

        bare = subprocess.run([sys.executable, "-m", "cli"], cwd=str(root), env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(2, bare.returncode)
        self.assertIn("usage:", bare.stderr)

    def test_context_defaults(self):
        context = Context()
        self.addCleanup(context.close)
        self.assertIs(sys.stdout, context.stdout)
        self.assertEqual(str(Path.cwd()), context.cwd)
        self.assertFalse(context.json_mode)


if __name__ == "__main__":
    unittest.main()
