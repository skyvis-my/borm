#!/usr/bin/env python3
"""Tests for the dialect certification matrix harness.

`FakeRunner` replaces subprocess, so no make target is ever invoked here. Run from the workspace root:

    python3 -m unittest discover -s testing/scripts -p "test_*.py"
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import dialect_matrix as dm  # noqa: E402


def all_pass(exits=None, **kw):
    return dm.FakeRunner(exits=exits or {}, **kw)


def verdicts(report):
    return {(r.dialect, r.capability): r.verdict for r in report["_results"]}


class PlanMode(unittest.TestCase):
    def test_plan_invokes_no_make_target(self):
        runner = all_pass()
        report = dm.build(runner, dm.DIALECTS, tuple(dm.MATRIX), plan=True)
        self.assertEqual([c for c in runner.calls if c[0] == "make"], [])
        self.assertEqual(report["mode"], "plan")
        self.assertEqual(report["counts"][dm.PASS], 0)
        self.assertEqual(report["counts"][dm.FAIL], 0)
        self.assertEqual(report["counts"][dm.UNVERIFIED] + report["counts"][dm.NA], len(report["_results"]))

    def test_plan_covers_every_cell(self):
        expected = sum(len(row) for row in dm.MATRIX.values())
        report = dm.build(all_pass(), dm.DIALECTS, tuple(dm.MATRIX), plan=True)
        self.assertEqual(len(report["_results"]), expected)


class StandinAndUnmapped(unittest.TestCase):
    def setUp(self):
        self.report = dm.build(all_pass(), dm.DIALECTS, tuple(dm.MATRIX))
        self.by = verdicts(self.report)

    def test_applicability_is_explicit_and_only_excludes_runtime_mismatches(self):
        expected = {(d, c) for d in ("postgres", "sqlite", "mysql")
                    for c in ("worker_binding", "wasm_build")} | {("d1", "native_example")}
        self.assertEqual(len(self.by), 72)
        self.assertEqual({k for k, v in self.by.items() if v == dm.NA}, expected)
        for r in self.report["_results"]:
            if r.basis == dm.NA:
                self.assertFalse(r.invocations)
                self.assertTrue(r.reasons)
            else:
                self.assertEqual(r.verdict, dm.PASS)

    def test_unmapped_and_standin_do_not_invoke_make(self):
        runner = all_pass()
        for basis in (dm.STANDIN, dm.UNMAPPED):
            cell = dm.Cell("x", "subject", ("native",), basis)
            verdict, _, calls = dm.certify(cell, runner, {"native"}, plan=False)
            self.assertEqual((verdict, calls), (dm.UNVERIFIED, []))
        self.assertFalse(runner.calls)


class LiveEvidence(unittest.TestCase):
    def test_live_cells_pass_with_recorded_exit_zero(self):
        report = dm.build(all_pass(), dm.DIALECTS, tuple(dm.MATRIX))
        live = [r for r in report["_results"] if r.basis == dm.LIVE]
        self.assertTrue(live)
        for res in live:
            self.assertEqual(res.verdict, dm.PASS, f"{res.dialect}:{res.capability}")
            self.assertTrue(all(i.returncode == 0 for i in res.invocations))
            self.assertTrue(all("make" in " ".join(i.argv) for i in res.invocations))

    def test_shared_target_is_recorded_once_per_cell(self):
        runner = all_pass()
        report = dm.build(runner, dm.DIALECTS, tuple(dm.MATRIX))
        for res in report["_results"]:
            names = [" ".join(i.argv) for i in res.invocations]
            self.assertEqual(len(names), len(set(names)), f"{res.dialect}:{res.capability} repeats a target")
        evidenced = [r for r in report["_results"]
                     if any("make -C <root> native" in " ".join(i.argv) for i in r.invocations)]
        self.assertGreater(len(evidenced), 1, "`native` should evidence more than one cell")

    def test_make_runner_invokes_a_target_once(self):
        spawned = []
        runner = dm.MakeRunner(Path("."))
        runner._spawn = lambda argv, env: (spawned.append(argv),
                                           dm.Invocation(argv, returncode=0, stdout="ok"))[1]
        first = runner.target("native")
        second = runner.target("native")
        self.assertEqual(len(spawned), 1, "the same make target was started twice")
        self.assertIs(first, second)

    def test_nonzero_exit_fails_every_cell_that_cited_it(self):
        runner = all_pass({"ddl": 2})
        report = dm.build(runner, dm.DIALECTS, tuple(dm.MATRIX))
        by = verdicts(report)
        self.assertEqual(by[("postgres", "ddl_render")], dm.FAIL)
        self.assertEqual(by[("sqlite", "ddl_render")], dm.FAIL)
        self.assertEqual(report["counts"][dm.FAIL], 2)
        self.assertEqual(report["self_check"], "ok")
        failed = next(r for r in report["_results"] if (r.dialect, r.capability) == ("postgres", "ddl_render"))
        self.assertTrue(any("exit 2" in reason for reason in failed.reasons))

    def test_missing_make_binary_leaves_cells_unverified(self):
        runner = dm.FakeRunner(available=False)
        report = dm.build(runner, dm.DIALECTS, tuple(dm.MATRIX))
        self.assertEqual([c for c in runner.calls if c[0] == "make"], [])
        self.assertEqual(report["counts"][dm.PASS], 0)
        self.assertEqual(report["counts"][dm.UNVERIFIED] + report["counts"][dm.NA], len(report["_results"]))
        self.assertTrue(all("PATH" in " ".join(r.reasons) for r in report["_results"]
                            if r.basis == dm.LIVE))


class CertifyUnit(unittest.TestCase):
    def test_target_absent_from_makefile_is_unverified(self):
        cell = dm.live("x", "subject", ("no-such-target",))
        verdict, reasons, invocations = dm.certify(cell, all_pass(), {"native"}, plan=False)
        self.assertEqual(verdict, dm.UNVERIFIED)
        self.assertEqual(len(invocations), 0)
        self.assertTrue(any("no-such-target" in reason for reason in reasons))

    def test_command_that_never_ran_is_not_a_pass(self):
        cell = dm.live("x", "subject", ("native",))
        stuck = dm.Invocation(("make", "native"), returncode=None, stderr="OSError: no make")
        verdict, _, _ = dm.certify(cell, FakeOnce(stuck), {"native"}, plan=False)
        self.assertEqual(verdict, dm.UNVERIFIED)


class FakeOnce:
    def __init__(self, invocation):
        self.invocation = invocation

    def available(self):
        return True

    def toolchain(self):
        return dm.Invocation(("blood", "--version"), returncode=0, stdout=dm.REQUIRED_TOOLCHAIN)

    def target(self, name, env=None):
        return self.invocation


class SelfCheck(unittest.TestCase):
    def test_partial_evidence_is_refused(self):
        res = dm.Result("d1", "version_probe", "subject", ("first", "second"), dm.ENGINE, "",
                        verdict=dm.PASS, invocations=[dm.Invocation(("make", "first"), returncode=0)])
        self.assertTrue(dm.self_check([res]))

    def test_fabricated_pass_is_refused(self):
        res = dm.Result("sqlite", "ordered_binds", "subject", ("native",), dm.LIVE, "",
                        verdict=dm.PASS)
        self.assertTrue(any("without a recorded exit 0" in p for p in dm.self_check([res])))

    def test_standin_pass_is_refused(self):
        res = dm.Result("d1", "migrations", "subject", ("d1-admin",), dm.STANDIN, "",
                        verdict=dm.PASS,
                        invocations=[dm.Invocation(("make", "d1-admin"), returncode=0)])
        self.assertTrue(dm.self_check([res]))

    def test_unmapped_pass_is_refused(self):
        res = dm.Result("mysql", "migrations", "subject", ("mysql-migrations",), dm.UNMAPPED, "",
                        verdict=dm.PASS,
                        invocations=[dm.Invocation(("make", "mysql-migrations"), returncode=0)])
        self.assertTrue(any("unmapped basis" in p for p in dm.self_check([res])))

    def test_honest_report_passes_self_check(self):
        report = dm.build(all_pass({"pg-matrix": 1}), dm.DIALECTS, tuple(dm.MATRIX))
        self.assertEqual(report["self_check"], "ok")


class Toolchain(unittest.TestCase):
    def test_reported_version_is_recorded_not_inferred(self):
        runner = all_pass(toolchain="blood 0.0.24")
        report = dm.build(runner, ("sqlite",), ("ordered_binds",), plan=True)
        self.assertFalse(report["toolchain"]["matches"])
        self.assertEqual(report["toolchain"]["reported"], "blood 0.0.24")

    def test_required_version_matches_the_makefile_gate(self):
        makefile = (dm.ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn(f'"{dm.REQUIRED_TOOLCHAIN}"', makefile)


class MakefileTargets(unittest.TestCase):
    def test_every_live_cell_names_a_declared_target(self):
        known = dm.make_targets(dm.ROOT / "Makefile")
        self.assertTrue(known)
        for capability, row in dm.MATRIX.items():
            for dialect, cell in row.items():
                for target in cell.targets:
                    self.assertIn(target, known, f"{dialect}:{capability} cites `{target}`")

    def test_makefile_without_targets_yields_no_names(self):
        self.assertEqual(dm.make_targets(Path(tempfile.mkdtemp()) / "Makefile"), set())


class Output(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = Path(self.tmp) / "matrix"

    def run_main(self, runner, extra=()):
        code = dm.main(["--out-dir", str(self.out), *extra], runner=runner)
        return code, (self.out / "dialect-matrix.json").read_text(encoding="utf-8"), \
            (self.out / "dialect-matrix.md").read_text(encoding="utf-8")

    def test_json_and_markdown_are_written_for_both_modes(self):
        for plan in (True, False):
            with self.subTest(plan=plan):
                code, raw, md = self.run_main(all_pass(), ["--plan"] if plan else [])
                self.assertEqual(code, 0)
                payload = json.loads(raw)
                self.assertEqual(payload["mode"], "plan" if plan else "run")
                self.assertEqual(len(payload["cells"]), payload["counts"][dm.PASS]
                                 + payload["counts"][dm.FAIL] + payload["counts"][dm.UNVERIFIED] + payload["counts"][dm.NA])
                self.assertNotIn("_results", payload)
                for cell in payload["cells"]:
                    self.assertIn(cell["verdict"], (dm.PASS, dm.FAIL, dm.UNVERIFIED, dm.NA))
                    self.assertIn(cell["evidence_basis"], (dm.LIVE, dm.ENGINE, dm.NA, dm.STANDIN, dm.UNMAPPED))
                self.assertIn("| capability |", md)
                self.assertIn("## Not claimed", md)

    def test_d1_row_never_prints_pass_from_a_stand_in(self):
        _, _, md = self.run_main(all_pass())
        payload = json.loads((self.out / "dialect-matrix.json").read_text(encoding="utf-8"))
        d1 = [c for c in payload["cells"] if c["dialect"] == "d1"]
        self.assertTrue(d1)
        for cell in d1:
            if cell["evidence_basis"] in (dm.STANDIN, dm.UNMAPPED):
                self.assertEqual(cell["verdict"], dm.UNVERIFIED, cell["capability"])
                self.assertNotIn(f"d1 / `{cell['capability']}`", md.split("## Not claimed")[0])
        self.assertNotIn("sqlite-standin] pass", md.replace("-", ""))

    def test_fail_exit_code_and_evidence_section(self):
        code, raw, md = self.run_main(all_pass({"snapshots": 1}))
        self.assertEqual(code, 1)
        self.assertIn("### sqlite / roundtrip_snapshots - fail", md)
        self.assertIn("exit 1", md)
        self.assertIn('"snapshots"', raw)

    def test_toolchain_prefix_collision_fails_even_when_all_targets_pass(self):
        code, raw, _ = self.run_main(all_pass(toolchain="blood 0.0.250"))
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(raw)["toolchain"]["matches"])

    def test_engine_only_evidence_stays_separate(self):
        code, raw, md = self.run_main(all_pass(), ["--only", "sqlite:version_probe"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(raw)["passed_by_basis"], {dm.LIVE: 0, dm.ENGINE: 1})
        self.assertIn("pass (engine-only)", md)

    def test_only_flag_narrows_the_invoked_targets(self):
        runner = all_pass()
        code, _, _ = self.run_main(runner, ["--only", "mysql:schema_diff"])
        self.assertEqual(code, 0)
        make_calls = [c[-1] for c in runner.calls if c[0] == "make"]
        self.assertEqual(make_calls, ["mysql-migrations"])
        payload = json.loads((self.out / "dialect-matrix.json").read_text(encoding="utf-8"))
        self.assertEqual([(c["dialect"], c["capability"]) for c in payload["cells"]],
                         [("mysql", "schema_diff")])

    def test_unknown_dialect_is_refused(self):
        with self.assertRaises(SystemExit):
            dm.main(["--dialect", "duckdb", "--out-dir", str(self.out)], runner=all_pass())

    def test_default_evidence_lands_under_the_ignored_build_dir(self):
        default = dm.ROOT / "build" / "dialect-matrix"
        self.assertEqual(default.relative_to(dm.ROOT).as_posix(), "build/dialect-matrix")
        self.assertIn("/build/", (dm.ROOT / ".gitignore").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
