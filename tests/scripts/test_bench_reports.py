"""Exercise the multi-version gate without running PostgreSQL."""
import json
import runpy
import subprocess
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[2] / "benchmarks/scripts/bench-reports"


class BenchmarkGate(unittest.TestCase):
    def check_gate(self, verdicts, seeds):
        def analyze(args, **kwargs):
            path = args[-1]
            major = int(path.parent.name.split("-")[-1])
            verdict = verdicts.get(major, "PASS")
            identity = {"postgres": f"{major}.0", "seed": seeds.get(major, 42)}
            path.write_text(json.dumps({"identity": identity, "verdict": verdict}))
            code = {"PASS": 0, "GAP": 0, "FAIL": 1, "INCONCLUSIVE": 2}[verdict]
            return subprocess.CompletedProcess(args, code, stdout=verdict)

        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            for major in (17, 18, 19):
                Path(f"build/bench-{major}").mkdir(parents=True)
            with patch("subprocess.run", analyze), patch("sys.argv", [str(SCRIPT), "--gate"]), redirect_stdout(StringIO()):
                try:
                    runpy.run_path(str(SCRIPT), run_name="__main__")
                except SystemExit as error:
                    result = error.code
                else:
                    result = 0
            self.assertEqual(len(list(Path("build").glob("bench-*/report.txt"))), 3)
            return result

    def test_only_version_may_differ(self):
        self.assertEqual(self.check_gate({}, {}), 0)
        self.assertIn("seed", self.check_gate({}, {19: 43}))

    def test_failure_takes_precedence_and_all_reports_are_written(self):
        self.assertEqual(self.check_gate({17: "GAP", 18: "FAIL"}, {}), 1)
        for verdict in ("GAP", "INCONCLUSIVE"):
            self.assertEqual(self.check_gate({17: verdict}, {}), 2)
