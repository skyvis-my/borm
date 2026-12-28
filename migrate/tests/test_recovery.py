"""Recovery from an interrupted run, including hard SIGKILL crashes."""

from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import time
import unittest

import migrate
from migrate.errors import (
    MigrationFailureError,
    RecoveryRequiredError,
    StatementTimeoutError,
    UsageError,
)

from ._sandbox import (
    REPO_ROOT,
    SQLiteCase,
    history,
    history_ids,
    progress,
    rows,
    table_exists,
    write_file,
)

PARTIAL = {
    "0001_partial.sql": (
        "-- bloodflow: non_transactional\n"
        "CREATE TABLE counters (n INTEGER NOT NULL);\n"
        "INSERT INTO counters VALUES (1);\n"
        "SELECT * FROM nope;\n"
    ),
    "0002_next.sql": "CREATE TABLE next (x INTEGER);\n",
}

# One job row per pass, in id order. The cursor is the high-water mark of processed
# ids, so "rows done == cursor" always holds -- including after a crash.
BACKFILL_SLOW = """-- bloodflow: resumable
-- bloodflow: cursor=0
UPDATE jobs SET ran = ran + 1
 WHERE id = (SELECT min(id) FROM jobs WHERE id > CAST(:cursor AS INTEGER) AND ran = 0);
UPDATE _bloodflow_backfill_progress
   SET cursor = (SELECT max(id) FROM jobs WHERE ran = 1)
 WHERE migration_id = :migration_id;
WITH RECURSIVE spin(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM spin WHERE i < %(burn)d)
SELECT count(*) FROM spin;
"""

BACKFILL_FAST = BACKFILL_SLOW.replace(
    """WITH RECURSIVE spin(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM spin WHERE i < %(burn)d)
SELECT count(*) FROM spin;
""",
    "",
)

CHILD = (
    "import os, sqlite3, sys\n"
    "sys.path.insert(0, os.environ['BLOODFLOW_REPO'])\n"
    "import migrate\n"
    "conn = sqlite3.connect(os.environ['BLOODFLOW_DB'], timeout=60)\n"
    "try:\n"
    "    migrate.apply(conn, os.environ['BLOODFLOW_MIGRATIONS'], lock_timeout=60)\n"
    "except Exception as exc:\n"
    "    print(type(exc).__name__, file=sys.stderr)\n"
)

SPIN = (
    "WITH RECURSIVE spin(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM spin "
    "WHERE i < {n}) SELECT count(*) FROM spin;\n"
)


class PartialEffects(SQLiteCase):
    def setUp(self):
        super().setUp()
        self.db = self.conn()
        self.dir = self.new_migration_dir(PARTIAL)

    def test_non_transactional_failure_keeps_effects_and_blocks_apply(self):
        with self.assertRaises(MigrationFailureError):
            migrate.apply(self.db, self.dir)
        # Statements 1 and 2 committed individually, so their effects are visible.
        self.assertTrue(table_exists(self.db, "counters"))
        self.assertEqual(rows(self.db, "SELECT n FROM counters"), [(1,)])
        self.assertEqual(history(self.db)[0]["status"], "failed")

        # A second apply refuses to guess whether the partial work is usable.
        with self.assertRaises(RecoveryRequiredError) as ctx:
            migrate.apply(self.db, self.dir)
        self.assertEqual(ctx.exception.migration_id, "0001_partial")
        self.assertEqual(ctx.exception.state, "failed")
        self.assertFalse(table_exists(self.db, "next"))

    def test_mark_applied_accepts_the_partial_work(self):
        with self.assertRaises(MigrationFailureError):
            migrate.apply(self.db, self.dir)
        self.assertEqual(migrate.recover(self.db, self.dir, action="mark_applied"), ["0001_partial"])
        row = next(r for r in history(self.db) if r["migration_id"] == "0001_partial")
        self.assertEqual(row["status"], "applied")
        self.assertEqual(row["kind"], "versioned")

        result = migrate.apply(self.db, self.dir)
        self.assertEqual([r.migration_id for r in result.applied], ["0002_next"])
        self.assertEqual(rows(self.db, "SELECT count(*) FROM counters")[0][0], 1)

    def test_retry_replays_the_file(self):
        with self.assertRaises(MigrationFailureError):
            migrate.apply(self.db, self.dir)
        write_file(
            self.dir,
            "0001_partial.sql",
            "-- bloodflow: non_transactional\n"
            "CREATE TABLE IF NOT EXISTS counters (n INTEGER NOT NULL);\n"
            "INSERT INTO counters VALUES (1);\n",
        )
        self.assertEqual(migrate.recover(self.db, self.dir, action="retry"), ["0001_partial"])
        self.assertEqual(history(self.db), [])

        result = migrate.apply(self.db, self.dir)
        self.assertEqual([r.migration_id for r in result.applied], ["0001_partial", "0002_next"])
        # Two rows proves the retry re-ran the whole file rather than resuming it:
        # a non-transactional backfill SQL must therefore be idempotent by hand.
        self.assertEqual(rows(self.db, "SELECT count(*) FROM counters")[0][0], 2)

    def test_recover_actions_are_validated(self):
        with self.assertRaises(UsageError):
            migrate.recover(self.db, self.dir, action="yolo")
        with self.assertRaises(UsageError):
            migrate.recover(self.db, self.dir, action="retry", migration_id="never_ran")
        with self.assertRaises(UsageError):
            migrate.recover(self.conn(), self.dir, action="retry")  # no history table

    def test_status_names_the_broken_migration(self):
        with self.assertRaises(MigrationFailureError):
            migrate.apply(self.db, self.dir)
        st = migrate.status(self.db, self.dir)
        self.assertTrue(st.needs_recovery)
        self.assertFalse(st.up_to_date)
        self.assertEqual([r.migration_id for r in st.interrupted + st.failed], ["0001_partial"])
        self.assertIn("recover", st.summary())


class CrashedProcesses(SQLiteCase):
    """SIGKILL a migrating process and prove the database is recoverable."""

    def env(self, directory: str) -> dict:
        merged = dict(os.environ)
        merged.update(
            BLOODFLOW_REPO=REPO_ROOT,
            BLOODFLOW_DB=self.db_path,
            BLOODFLOW_MIGRATIONS=directory,
            PYTHONDONTWRITEBYTECODE="1",
        )
        return merged

    def wait_for_writer(self, proc: subprocess.Popen, limit: float = 30.0) -> bool:
        """True once the child has an open write transaction.

        A transactional unit is invisible to other connections by definition, so the
        rollback journal is the only external signal that it is in progress.
        """
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if os.path.exists(self.db_path + "-journal") or os.path.exists(self.db_path + "-wal"):
                return True
            if proc.poll() is not None:
                return False
            time.sleep(0.002)
        return False

    def wait_for(self, predicate, limit: float = 60.0) -> bool:
        """Poll the database from a second connection until *predicate* holds."""
        deadline = time.monotonic() + limit
        probe = sqlite3.connect(self.db_path, timeout=30)
        try:
            while time.monotonic() < deadline:
                try:
                    if predicate(probe):
                        return True
                except sqlite3.OperationalError:
                    pass  # the child holds the write lock
                time.sleep(0.002)
            return False
        finally:
            probe.close()

    def spawn(self, directory: str) -> subprocess.Popen:
        self.procs = getattr(self, "procs", [])
        proc = subprocess.Popen(
            [sys.executable, "-c", CHILD],
            env=self.env(directory),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.procs.append(proc)
        self.addCleanup(lambda: proc.kill() if proc.poll() is None else None)
        return proc

    def seed_history(self, directory: str) -> str:
        """Apply a small first file so the engine's tables exist before the child runs."""
        write_file(directory, "0000_ready.sql", "CREATE TABLE scratch (x INTEGER);\n")
        seed = self.conn()
        migrate.apply(seed, directory)
        self.assertEqual(history_ids(seed, "applied"), ["0000_ready"])
        return "0000_ready"

    def test_kill_inside_a_transactional_migration_leaves_nothing(self):
        directory = self.new_migration_dir({})
        ready = self.seed_history(directory)
        write_file(
            directory,
            "0001_atomic.sql",
            "CREATE TABLE a (x INTEGER);\n"
            "INSERT INTO a VALUES (1);\n"
            + SPIN.format(n=200000000),
        )
        proc = self.spawn(directory)
        interrupted = self.wait_for_writer(proc)
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=30)
        self.assertTrue(interrupted, "child never opened a write transaction")
        self.assertNotEqual(proc.returncode, 0, "child finished before it was killed")
        write_file(
            directory,
            "0001_atomic.sql",
            "CREATE TABLE a (x INTEGER);\nINSERT INTO a VALUES (1);\n",
        )

        probe = self.conn()
        # The unit was atomic, and the record written inside it rolled back too.
        self.assertFalse(table_exists(probe, "a"))
        self.assertNotIn("0001_atomic", history_ids(probe))
        self.assertEqual(history_ids(probe, "pending"), [])
        st = migrate.status(probe, directory)
        # Nothing is stuck: the transactional unit either finished or left no trace.
        self.assertFalse(st.needs_recovery)
        self.assertEqual([m.migration_id for m in st.pending], ["0001_atomic"])
        self.assertEqual(history_ids(probe, "applied"), [ready])

        result = migrate.apply(probe, directory)
        self.assertEqual([r.migration_id for r in result.applied], ["0001_atomic"])
        self.assertEqual(rows(probe, "SELECT x FROM a"), [(1,)])

    def test_kill_inside_a_non_transactional_migration_needs_recover(self):
        directory = self.new_migration_dir({})
        self.seed_history(directory)
        self.seed_history(directory)
        write_file(
            directory,
            "0001_steps.sql",
            "-- bloodflow: non_transactional\n"
            "CREATE TABLE IF NOT EXISTS t (x INTEGER);\n"
            "INSERT INTO t VALUES (1);\n"
            + SPIN.format(n=20000000)
            + "INSERT INTO t VALUES (2);\n",
        )
        proc = self.spawn(directory)
        interrupted = self.wait_for(lambda c: rows(c, "SELECT count(*) FROM t")[0][0] == 1)
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=30)
        self.assertTrue(interrupted, "child never committed its first statement")
        self.assertNotEqual(proc.returncode, 0, "child finished before it was killed")
        write_file(
            directory,
            "0001_steps.sql",
            "-- bloodflow: non_transactional\n"
            "CREATE TABLE IF NOT EXISTS t (x INTEGER);\n"
            "INSERT INTO t VALUES (1);\n"
            "INSERT INTO t VALUES (2);\n",
        )

        probe = self.conn()
        # Partial effects survived, and the committed 'pending' row makes that visible.
        self.assertEqual(rows(probe, "SELECT x FROM t"), [(1,)])
        self.assertEqual(history_ids(probe, "pending"), ["0001_steps"])
        st = migrate.status(probe, directory)
        self.assertEqual([r.migration_id for r in st.interrupted], ["0001_steps"])
        with self.assertRaises(RecoveryRequiredError):
            migrate.apply(probe, directory)

        self.assertEqual(migrate.recover(probe, directory, action="retry"), ["0001_steps"])
        self.assertEqual(rows(probe, "SELECT x FROM t"), [(1,)])  # recover() runs no SQL
        result = migrate.apply(probe, directory)
        self.assertEqual([r.migration_id for r in result.applied], ["0001_steps"])
        self.assertEqual(
            rows(probe, "SELECT x FROM t ORDER BY x"), [(1,), (1,), (2,)]
        )  # replayed from the top, as a non-atomic retry must be

    def test_kill_during_backfill_resumes_without_double_processing(self):
        jobs = 40
        directory = self.new_migration_dir(
            {
                "0000_jobs.sql": (
                    "CREATE TABLE jobs (id INTEGER PRIMARY KEY, ran INTEGER NOT NULL DEFAULT 0);\n"
                    + "".join(f"INSERT INTO jobs (id) VALUES ({i});\n" for i in range(1, jobs + 1))
                )
            }
        )
        seed = self.conn()
        migrate.apply(seed, directory)
        write_file(directory, "0001_backfill.sql", BACKFILL_SLOW % {"burn": 400000})

        proc = self.spawn(directory)
        interrupted = self.wait_for(
            lambda c: bool(progress(c)) and int(progress(c)[0][1]) >= 3
        )
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=30)
        self.assertTrue(interrupted, "backfill finished before it could be interrupted")
        self.assertNotEqual(proc.returncode, 0, "child finished before it was killed")

        probe = self.conn()
        cursor = int(progress(probe)[0][1])
        self.assertLess(cursor, jobs, "child should not have finished")
        self.assertEqual(history_ids(probe, "applied"), ["0000_jobs"])
        backfill = next(r for r in history(probe) if r["migration_id"] == "0001_backfill")
        self.assertEqual((backfill["status"], backfill["kind"]), ("pending", "resumable"))
        # Every committed batch is accounted for by the cursor: nothing lost, nothing
        # half-applied, nothing counted twice.
        self.assertEqual(rows(probe, "SELECT count(*) FROM jobs WHERE ran = 1")[0][0], cursor)
        self.assertEqual(rows(probe, "SELECT max(ran) FROM jobs")[0][0], 1)

        write_file(directory, "0001_backfill.sql", BACKFILL_FAST % {"burn": 0})
        result = migrate.apply(probe, directory)
        record = next(r for r in result.applied if r.migration_id == "0001_backfill")
        self.assertTrue(record.resumed)
        self.assertEqual(record.kind, "resumable")
        self.assertGreater(record.passes, 0)
        self.assertEqual(rows(probe, "SELECT count(*) FROM jobs WHERE ran = 1")[0][0], jobs)
        self.assertEqual(rows(probe, "SELECT max(ran) FROM jobs")[0][0], 1)
        self.assertEqual(progress(probe), [])
        self.assertEqual(history_ids(probe, "applied"), ["0000_jobs", "0001_backfill"])


class TimeoutInterrupt(SQLiteCase):
    def test_timeout_rolls_back_the_whole_unit(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {
                "0001_a.sql": "CREATE TABLE t (x INTEGER);\nINSERT INTO t VALUES (1);\n"
                + SPIN.format(n=40000000)
            }
        )
        started = time.monotonic()
        with self.assertRaises(StatementTimeoutError):
            migrate.apply(conn, dir_, timeout=0.3)
        self.assertLess(time.monotonic() - started, 30)
        self.assertFalse(table_exists(conn, "t"))
        self.assertEqual(history(conn)[0]["status"], "failed")
        self.assertIn("limit", history(conn)[0]["error"])

    def test_timeout_does_not_block_later_migrations_once_fixed(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": SPIN.format(n=40000000)})
        with self.assertRaises(StatementTimeoutError):
            migrate.apply(conn, dir_, timeout=0.2)
        write_file(dir_, "0001_a.sql", "CREATE TABLE quick (x INTEGER);\n")
        result = migrate.apply(conn, dir_)
        self.assertEqual([r.migration_id for r in result.applied], ["0001_a"])

    def test_a_file_sets_its_own_limit(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {"0001_a.sql": "-- bloodflow: timeout=300ms\n" + SPIN.format(n=40000000)}
        )
        with self.assertRaises(StatementTimeoutError) as ctx:
            migrate.apply(conn, dir_)  # no timeout= argument
        self.assertIn("0.3s", str(ctx.exception))

    def test_a_file_limit_wins_over_the_run_default(self):
        """Precedence matters: a caller's tight default must not veto a slow migration's own need."""
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {"0001_a.sql": "-- bloodflow: timeout=30s\n" + SPIN.format(n=3000000)}
        )
        result = migrate.apply(conn, dir_, timeout=0.01)
        self.assertEqual([r.migration_id for r in result.applied], ["0001_a"])

    def test_a_file_lock_limit_wins_over_the_run_default(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {
                "0001_a.sql": "-- bloodflow: lock_timeout=30s\nCREATE TABLE a (x INTEGER);\n",
                "0002_b.sql": "-- bloodflow: transactional=false\n"
                "-- bloodflow: lock_timeout=30s\nCREATE TABLE b (x INTEGER);\n",
            }
        )
        result = migrate.apply(conn, dir_, lock_timeout=0.05)
        self.assertEqual([r.migration_id for r in result.applied], ["0001_a", "0002_b"])

    def test_invalid_timeout_is_rejected(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": "SELECT 1;"})
        for kwargs in ({"timeout": 0}, {"timeout": -1}, {"lock_timeout": 0}):
            with self.assertRaises(UsageError):
                migrate.apply(conn, dir_, **kwargs)


if __name__ == "__main__":
    unittest.main()
