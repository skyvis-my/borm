"""Run the actual checkout command outside the repository."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/bloodflow"


class CheckoutCLI(unittest.TestCase):
    def exercise(self, dialect, url):
        with tempfile.TemporaryDirectory() as project:
            def run(*args):
                result = subprocess.run(
                    [str(CLI), "--json", *args], cwd=project, text=True, capture_output=True,
                    env={**os.environ, "BLOODFLOW_DB_URL": url},
                )
                self.assertEqual(result.returncode, 0, (result.stdout + result.stderr).replace(url, "<test database>"))
                return json.loads(result.stdout)

            run("init", "--dialect", dialect)
            run("check")
            run("plan")
            self.assertTrue(run("generate")["changed"])
            self.assertEqual(run("migrate")["remaining"], [])
            run("status")
            run("migrate")
            self.assertFalse(run("generate")["changed"])
            self.assertFalse(run("drift")["drift"])
            if dialect == "sqlite":
                run("verify")
            else:
                run("verify", "--scratch-url", os.environ["BF_CLI_REPLAY"])
            run("studio", "--print")
            run("studio", "--query", "SELECT 1 AS probe")
            self.assertEqual(len(list(Path(project, "migrations").glob("*.sql"))), 1)

    def test_sqlite(self):
        self.exercise("sqlite", "dev.db")

    def test_postgres(self):
        if not os.environ.get("BLOODFLOW_TEST_DSN", "").startswith("host=/tmp/bloodflow-pg."):
            self.fail("Use tools/with-postgres --tcp")
        self.exercise("postgresql", os.environ["BLOODFLOW_TEST_URL"])
