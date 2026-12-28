"""Concurrent applies: threads, separate processes, and a blocked writer.

Every test here runs against one real database file on disk, because the point is what
two OS-level writers see while the other one is mid-transaction.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import unittest

import migrate
from migrate.errors import LockTimeoutError

from ._sandbox import REPO_ROOT, SQLiteCase, history, history_ids, progress, rows, write_file

# 'slow' takes long enough that the other workers are guaranteed to queue behind it.
TREE = {
    "0001_base.sql": (
        "CREATE TABLE marks (tag TEXT PRIMARY KEY);\n"
        "CREATE TABLE visits (tag TEXT NOT NULL);\n"
    ),
    "0002_slow.sql": (
        "INSERT INTO marks (tag) VALUES ('slow');\n"
        "WITH RECURSIVE spin(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM spin WHERE i < 900000)\n"
        "SELECT count(*) FROM spin;\n"
        "INSERT INTO visits (tag) VALUES ('slow');\n"
    ),
    "0003_fast.sql": "INSERT INTO marks (tag) VALUES ('fast');\n",
}

IDS = [name[:-4] for name in TREE]

CHILD = """
import json, os, sqlite3, sys, time
sys.path.insert(0, os.environ["BLOODFLOW_REPO"])
import migrate

gate = os.path.join(os.environ["BLOODFLOW_GATE"], "ready." + os.environ["WORKER"])
open(gate, "w").close()
while not os.path.exists(os.path.join(os.environ["BLOODFLOW_GATE"], "GO")):
    time.sleep(0.002)

out = {"applied": [], "lost": [], "skipped": [], "batch": None, "error": None}
try:
    conn = sqlite3.connect(os.environ["BLOODFLOW_DB"])
except Exception as exc:  # pragma: no cover - sandbox problem, not engine behaviour
    conn = None
    out["error"] = "connect:" + type(exc).__name__
if conn is not None:
    try:
        result = migrate.apply(
            conn,
            os.environ["BLOODFLOW_MIGRATIONS"],
            lock_timeout=float(os.environ.get("LOCK_TIMEOUT", "60")),
        )
        out["batch"] = result.batch
        out["applied"] = [r.migration_id for r in result.applied]
        out["lost"] = list(result.lost)
        out["skipped"] = list(result.skipped)
    except Exception as exc:
        out["error"] = type(exc).__name__
json.dump(out, sys.stdout)
"""

CURSOR_ONLY = """-- bloodflow: resumable
UPDATE tasks SET runs = runs + 1
 WHERE key = (SELECT key FROM tasks WHERE key > :cursor ORDER BY key LIMIT 1);
UPDATE _bloodflow_backfill_progress
   SET cursor = COALESCE((SELECT max(key) FROM tasks WHERE runs >= 1), :cursor)
 WHERE migration_id = :migration_id;
"""

# The first batch is quick, the rest stall, so a second worker can only ever join while the
# first one holds a cursor that has genuinely advanced.
CURSOR_ONLY_SLOW = CURSOR_ONLY + (
    "WITH RECURSIVE spin(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM spin\n"
    " WHERE i < CASE WHEN :cursor = '' THEN 1000 ELSE 3000000 END)\n"
    "SELECT count(*) FROM spin;\n"
)

HOLDER = """
import os, sqlite3, time
conn = sqlite3.connect(os.environ["BLOODFLOW_DB"], timeout=60)
conn.isolation_level = None
conn.execute("CREATE TABLE IF NOT EXISTS scratch (x INTEGER)")
conn.execute("BEGIN IMMEDIATE")
conn.execute("INSERT INTO scratch VALUES (1)")
open(os.path.join(os.environ["BLOODFLOW_GATE"], "held"), "w").close()
while not os.path.exists(os.path.join(os.environ["BLOODFLOW_GATE"], "STOP")):
    time.sleep(0.01)
conn.rollback()
"""

KEYS = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]
TASKS = (
    "CREATE TABLE tasks (key TEXT PRIMARY KEY, runs INTEGER NOT NULL DEFAULT 0);\n"
    + "".join(f"INSERT INTO tasks (key) VALUES ('{k}');\n" for k in KEYS)
)


class Concurrent(SQLiteCase):
    # -- helpers ---------------------------------------------------------------
    def env(self, directory: str, worker: str, lock_timeout: float = 60.0) -> dict:
        merged = dict(os.environ)
        merged.update(
            BLOODFLOW_REPO=REPO_ROOT,
            BLOODFLOW_DB=self.db_path,
            BLOODFLOW_MIGRATIONS=directory,
            BLOODFLOW_GATE=self.tmp,
            WORKER=worker,
            LOCK_TIMEOUT=str(lock_timeout),
            PYTHONDONTWRITEBYTECODE="1",
        )
        return merged

    def spawn(self, directory: str, worker: str, lock_timeout: float = 60.0) -> subprocess.Popen:
        proc = subprocess.Popen(
            [sys.executable, "-c", CHILD],
            env=self.env(directory, worker, lock_timeout),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: self.reap(proc))
        return proc

    @staticmethod
    def reap(proc: subprocess.Popen) -> None:
        proc.kill()
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()

    def release(self, procs: list[subprocess.Popen], workers: int, limit: float = 30.0):
        """Start the workers together, then collect what each one reported."""
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if all(os.path.exists(os.path.join(self.tmp, f"ready.{i}")) for i in range(workers)):
                break
            for proc in procs:
                if proc.poll() is not None:
                    self.fail(f"worker exited before its barrier: {proc.stderr.read()!r}")
            time.sleep(0.005)
        else:
            self.fail("workers never reached the barrier")
        open(os.path.join(self.tmp, "GO"), "w").close()
        out = []
        for proc in procs:
            stdout, stderr = proc.communicate(timeout=120)
            self.assertEqual(proc.returncode, 0, stderr)
            out.append(json.loads(stdout))
        return out

    def wait_for_write_lock(self, limit: float = 30.0) -> bool:
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if os.path.exists(self.db_path + "-journal") or os.path.exists(self.db_path + "-wal"):
                return True
            time.sleep(0.002)
        return False

    def wait_for(self, predicate, limit: float = 60.0) -> bool:
        probe = sqlite3.connect(self.db_path, timeout=30)
        try:
            deadline = time.monotonic() + limit
            while time.monotonic() < deadline:
                try:
                    if predicate(probe):
                        return True
                except sqlite3.OperationalError:
                    pass
                time.sleep(0.005)
            return False
        finally:
            probe.close()

    # -- separate processes ----------------------------------------------------
    def test_four_processes_race_and_each_file_runs_once(self):
        """0001 is applied first so the workers really do queue on 0002's write lock.

        Creating the history tables is itself a write, so from an empty database the
        followers wait there instead and simply find the whole run already finished.
        """
        seed_dir = self.new_migration_dir({"0001_base.sql": TREE["0001_base.sql"]})
        migrate.apply(self.conn(), seed_dir)
        directory = self.new_migration_dir(TREE)
        procs = [self.spawn(directory, str(i)) for i in range(4)]
        reports = self.release(procs, 4)

        for report in reports:
            self.assertIsNone(report["error"], report)
            self.assertEqual(report["skipped"], ["0001_base"], report)
        ran = [mid for r in reports for mid in r["applied"]]
        self.assertEqual(sorted(ran), ["0002_slow", "0003_fast"])
        self.assertEqual(len(ran), len(set(ran)), f"a file ran twice: {ran}")
        # The winner holds the write lock across the spin, so the others have to watch it
        # apply the file and stand down instead of running it again.
        self.assertGreater(sum(len(r["lost"]) for r in reports), 0, reports)

        conn = self.conn()
        self.assertEqual(history_ids(conn), IDS)
        self.assertEqual(history_ids(conn, "applied"), IDS)
        self.assertEqual([r["attempts"] for r in history(conn)], [1, 1, 1])
        self.assertEqual(rows(conn, "SELECT tag FROM marks ORDER BY tag"), [("fast",), ("slow",)])
        # One row proves the spin block executed exactly once across four processes.
        self.assertEqual(rows(conn, "SELECT count(*) FROM visits")[0][0], 1)
        self.assertTrue(migrate.status(conn, directory).up_to_date)

    def test_a_worker_that_cannot_get_the_lock_leaves_no_trace(self):
        """The child holds an open write transaction until the test tells it to stop."""
        directory = self.new_migration_dir({"0001_a.sql": "CREATE TABLE a (x INTEGER);\n"})
        proc = subprocess.Popen(
            [sys.executable, "-c", HOLDER],
            env=self.env(directory, "holder"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: self.reap(proc))
        held = os.path.join(self.tmp, "held")
        deadline = time.monotonic() + 60
        while not os.path.exists(held):
            if proc.poll() is not None:
                self.fail(f"holder exited: {proc.stderr.read()!r}")
            self.assertLess(time.monotonic(), deadline, "holder never took the write lock")
            time.sleep(0.005)

        probe = self.conn()
        started = time.monotonic()
        with self.assertRaises(LockTimeoutError) as ctx:
            migrate.apply(probe, directory, lock_timeout=0.2)
        self.assertLess(time.monotonic() - started, 15)
        self.assertIn("another writer", str(ctx.exception))
        # A lost lock wait is not an attempt, so the history stays clean and retryable.
        self.assertEqual(history_ids(probe), [])
        self.assertEqual(
            rows(probe, "SELECT count(*) FROM sqlite_master WHERE name = 'a'")[0][0], 0
        )

        open(os.path.join(self.tmp, "STOP"), "w").close()
        proc.wait(timeout=60)
        result = migrate.apply(probe, directory, lock_timeout=10)
        self.assertEqual([r.migration_id for r in result.applied], ["0001_a"])
        self.assertEqual([r["attempts"] for r in history(probe)], [1])

    # -- threads ---------------------------------------------------------------
    def thread(self, fn):
        """Run *fn* in its own thread with its own connection; hand back its outcome."""
        holder: dict = {}

        def body() -> None:
            conn = sqlite3.connect(self.db_path, timeout=60)
            try:
                holder["result"] = fn(conn)
            except BaseException as exc:  # reported by the assertions in the test
                holder["error"] = exc
            finally:
                conn.close()

        started = threading.Thread(target=body, daemon=True)
        started.start()
        self.addCleanup(started.join, 240)
        return started, holder

    def gather_threads(self, directory: str, workers: int, **kwargs):
        gate = threading.Barrier(workers)

        def body(conn) -> migrate.ApplyResult:
            gate.wait(timeout=60)
            return migrate.apply(conn, directory, **kwargs)

        handles = [self.thread(body) for _ in range(workers)]
        for started, _ in handles:
            started.join(timeout=240)
            self.assertFalse(started.is_alive(), "a worker deadlocked")
        results = [h.get("result") for _, h in handles]
        errors = [h.get("error") for _, h in handles]
        return results, errors

    def test_four_threads_apply_each_file_once(self):
        directory = self.new_migration_dir(TREE)
        results, errors = self.gather_threads(directory, 4)
        self.assertEqual([e for e in errors if e], [], errors)

        ran = [r.migration_id for res in results for r in res.applied]
        self.assertEqual(sorted(ran), IDS)
        conn = self.conn()
        self.assertEqual(history_ids(conn, "applied"), IDS)
        self.assertEqual([r["attempts"] for r in history(conn)], [1, 1, 1])
        self.assertEqual(rows(conn, "SELECT count(*) FROM visits")[0][0], 1)

    def test_two_threads_share_one_backfill_without_reprocessing(self):
        """A cursor-only backfill trusts the engine, so the engine must not hand it a stale cursor."""
        raw = self.conn()
        raw.isolation_level = None
        raw.executescript(TASKS)
        directory = self.new_migration_dir({"0001_backfill.sql": CURSOR_ONLY_SLOW})

        # Generous lock budget: the point is the shared cursor, not the wait limit.
        first, out = self.thread(lambda conn: migrate.apply(conn, directory, lock_timeout=120))
        # Join in only after the first committed a batch, while it is stalled inside the next.
        self.assertTrue(
            self.wait_for(lambda c: progress(c) and progress(c)[0][1] == "alpha"),
            "the first worker never committed a batch",
        )
        second, other = self.thread(lambda conn: migrate.apply(conn, directory, lock_timeout=120))
        first.join(timeout=240)
        second.join(timeout=240)
        self.assertNotIn("error", out, out.get("error"))
        self.assertNotIn("error", other, other.get("error"))

        conn = self.conn()
        counts = [r[0] for r in rows(conn, "SELECT runs FROM tasks ORDER BY key")]
        self.assertEqual(counts, [1] * len(KEYS), "a task was processed twice or skipped")
        self.assertEqual(progress(conn), [])
        self.assertEqual(history_ids(conn, "applied"), ["0001_backfill"])
        self.assertEqual(len(history(conn)), 1)
        self.assertTrue(migrate.status(conn, directory).up_to_date)

    def test_an_external_writer_blocks_the_engine(self):
        directory = self.new_migration_dir({"0001_a.sql": "CREATE TABLE a (x INTEGER);\n"})
        holder = self.conn()
        holder.isolation_level = None
        holder.execute("BEGIN IMMEDIATE")
        holder.execute("CREATE TABLE held (x INTEGER)")
        self.addCleanup(holder.rollback)

        probe = self.conn()
        with self.assertRaises(LockTimeoutError):
            migrate.apply(probe, directory, lock_timeout=0.2)
        self.assertEqual(history_ids(probe), [])
        holder.commit()

        migrate.apply(probe, directory, lock_timeout=5)
        self.assertEqual(history_ids(probe, "applied"), ["0001_a"])
        self.assertTrue(migrate.status(probe, directory).up_to_date)


if __name__ == "__main__":
    unittest.main()
