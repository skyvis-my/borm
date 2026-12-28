"""Resumable backfills: committed batches, cursor semantics, convergence and timeouts."""

from __future__ import annotations

import migrate
from migrate.errors import BackfillNotConvergedError, StatementTimeoutError, UsageError

from ._sandbox import SQLiteCase, history, history_ids, progress, rows, write_file

KEYS = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]

SEED = (
    "CREATE TABLE tasks (key TEXT PRIMARY KEY, runs INTEGER NOT NULL DEFAULT 0);\n"
    + "".join(f"INSERT INTO tasks (key) VALUES ('{k}');\n" for k in KEYS)
)

# One row per pass. The cursor is the high-water mark of processed keys, so "processed rows
# == cursor position" always holds -- including after a crash or a timeout.
BODY = """UPDATE tasks SET runs = runs + 1
 WHERE key = (SELECT min(key) FROM tasks WHERE key > :cursor AND runs = 0);
UPDATE _bloodflow_backfill_progress
   SET cursor = (SELECT max(key) FROM tasks WHERE runs >= 1)
 WHERE migration_id = :migration_id;
"""

BATCH_BODY = BODY.replace(
    "WHERE key = (SELECT min(key) FROM tasks WHERE key > :cursor AND runs = 0);",
    "WHERE key IN (SELECT key FROM tasks WHERE key > :cursor AND runs = 0 "
    "ORDER BY key LIMIT 2);",
)


def backfill(*directives: str, body: str = BODY) -> str:
    head = "".join(f"-- bloodflow: {d}\n" for d in directives)
    return head + body


ONE = backfill("resumable")

NUMERIC = """-- bloodflow: resumable
UPDATE jobs SET ran = ran + 1
 WHERE id = (SELECT min(id) FROM jobs WHERE id > CAST(:cursor AS INTEGER) AND ran = 0);
UPDATE _bloodflow_backfill_progress
   SET cursor = (SELECT max(id) FROM jobs WHERE ran = 1)
 WHERE migration_id = :migration_id;
"""

# The first pass is cheap and commits; every later pass spins, so a timeout lands between
# two committed batches.
NUMERIC_SLOW = NUMERIC + """WITH RECURSIVE spin(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM spin
 WHERE i < CASE WHEN :cursor = '' THEN 1000 ELSE 60000000 END)
SELECT count(*) FROM spin;
"""


def done(conn) -> list[str]:
    return [k for (k,) in rows(conn, "SELECT key FROM tasks WHERE runs >= 1 ORDER BY key")]


class Convergence(SQLiteCase):
    """A backfill resumed from its cursor, after an earlier run was cut short."""

    def setUp(self):
        super().setUp()
        self.db = self.conn()
        # The queue table is there before the engine sees it, as after a crash.
        raw = self.conn()
        raw.isolation_level = None
        raw.executescript(SEED)
        self.dir = self.new_migration_dir({"0001_backfill.sql": ONE})

    def resume(self, **kwargs):
        return migrate.apply(self.db, self.dir, **kwargs)

    def test_only_the_backfill_is_left_pending(self):
        st = migrate.status(self.db, self.dir)
        self.assertEqual([m.migration_id for m in st.pending], ["0001_backfill"])
        self.assertTrue(st.pending[0].resumable)
        self.assertFalse(st.up_to_date)

    def test_runs_until_the_cursor_stops_moving(self):
        record = self.resume().applied[0]
        self.assertEqual(record.migration_id, "0001_backfill")
        self.assertEqual(record.kind, "resumable")
        self.assertFalse(record.resumed)
        # len(KEYS) passes of work, plus one pass that proves the queue is empty.
        self.assertEqual(record.passes, len(KEYS) + 1)
        self.assertEqual(done(self.db), KEYS)
        self.assertEqual(rows(self.db, "SELECT max(runs) FROM tasks")[0][0], 1)
        # The bookkeeping row belongs to the run, not to the schema.
        self.assertEqual(progress(self.db), [])
        self.assertEqual(history_ids(self.db, "applied"), ["0001_backfill"])
        self.assertEqual([r["kind"] for r in history(self.db)], ["resumable"])
        self.assertTrue(migrate.status(self.db, self.dir).up_to_date)

    def test_replay_after_success_does_not_reprocess(self):
        self.resume()
        self.assertEqual(self.resume().applied, [])
        self.assertEqual(rows(self.db, "SELECT max(runs) FROM tasks")[0][0], 1)

    def test_batches_commit_one_at_a_time(self):
        with self.assertRaises(BackfillNotConvergedError) as ctx:
            self.resume(max_passes=2)
        self.assertEqual(ctx.exception.migration_id, "0001_backfill")
        self.assertEqual(ctx.exception.passes, 2)
        self.assertEqual(ctx.exception.cursor, KEYS[1])
        self.assertIn("did not converge", str(ctx.exception))

        # Everything committed is visible and counted; the pass that ran out of budget is not.
        self.assertEqual(done(self.db), KEYS[:2])
        self.assertEqual(progress(self.db), [("0001_backfill", KEYS[1], 2)])
        self.assertEqual(history(self.db)[-1]["status"], "failed")
        self.assertEqual(history(self.db)[-1]["kind"], "resumable")
        self.assertIn("did not converge", migrate.status(self.db, self.dir).summary())

    def test_a_failed_backfill_resumes_on_the_next_apply(self):
        with self.assertRaises(BackfillNotConvergedError):
            self.resume(max_passes=2)
        record = self.resume().applied[0]
        self.assertTrue(record.resumed)
        self.assertEqual(record.passes, len(KEYS) - 1)  # continues above KEYS[1]
        self.assertEqual(done(self.db), KEYS)
        self.assertEqual(rows(self.db, "SELECT max(runs) FROM tasks")[0][0], 1)
        self.assertEqual(progress(self.db), [])

    def test_many_short_runs_never_process_a_row_twice(self):
        for _ in range(len(KEYS) + 2):
            try:
                self.resume(max_passes=1)
            except BackfillNotConvergedError:
                pass
        self.assertEqual(done(self.db), KEYS)
        self.assertEqual(rows(self.db, "SELECT max(runs) FROM tasks")[0][0], 1)
        self.assertEqual(progress(self.db), [])
        self.assertEqual(history_ids(self.db, "applied")[-1], "0001_backfill")

    def test_the_file_directive_caps_passes_ahead_of_the_call(self):
        write_file(self.dir, "0001_backfill.sql", backfill("resumable", "max_passes=2"))
        with self.assertRaises(BackfillNotConvergedError) as ctx:
            self.resume(max_passes=100)
        self.assertEqual(ctx.exception.passes, 2)

    def test_coarser_batches_do_less_work_per_pass(self):
        write_file(self.dir, "0001_backfill.sql", backfill("resumable", body=BATCH_BODY))
        record = self.resume().applied[0]
        self.assertEqual(record.passes, len(KEYS) // 2 + 1)
        self.assertEqual(done(self.db), KEYS)
        self.assertEqual(rows(self.db, "SELECT max(runs) FROM tasks")[0][0], 1)


class CursorSemantics(SQLiteCase):
    def test_the_engine_never_interprets_the_cursor(self):
        """Text keys sort lexicographically; a numeric cursor would be impossible."""
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_backfill.sql": ONE, "0000_seed.sql": SEED})
        migrate.apply(conn, dir_)
        self.assertEqual(done(conn), KEYS)

    def test_initial_cursor_skips_work_another_tool_already_did(self):
        conn = self.conn()
        pre_done = "".join(f"UPDATE tasks SET runs = 1 WHERE key = '{k}';\n" for k in KEYS[:3])
        dir_ = self.new_migration_dir(
            {
                "0000_seed.sql": SEED + pre_done,
                "0001_backfill.sql": backfill("resumable", "cursor=charlie"),
            }
        )
        result = migrate.apply(conn, dir_)
        self.assertEqual([r.migration_id for r in result.applied], ["0000_seed", "0001_backfill"])
        self.assertEqual(done(conn), KEYS)
        # 'charlie' was already done and sits at the cursor, so the run started above it
        # and never incremented it a second time.
        self.assertEqual(rows(conn, "SELECT runs FROM tasks WHERE key = 'charlie'")[0][0], 1)
        self.assertEqual(rows(conn, "SELECT max(runs) FROM tasks")[0][0], 1)

    def test_a_cursor_that_moves_nothing_converges_in_one_pass(self):
        conn = self.conn()
        raw = self.conn()
        raw.isolation_level = None
        raw.execute("CREATE TABLE t (x INTEGER)")
        dir_ = self.new_migration_dir({"0001_idle.sql": backfill("resumable", body="SELECT 1;\n")})
        record = migrate.apply(conn, dir_).applied[0]
        self.assertEqual(record.passes, 1)
        self.assertEqual(record.kind, "resumable")
        self.assertEqual(progress(conn), [])

    def test_a_file_may_ignore_the_progress_table(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_keyed.sql": backfill("resumable", body="SELECT 1;\n")})
        migrate.apply(conn, dir_)
        self.assertEqual(history(conn)[0]["kind"], "resumable")
        self.assertEqual(history(conn)[0]["status"], "applied")

    def test_an_unknown_binding_is_reported_as_a_statement_failure(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {"0001_bad.sql": backfill("resumable", body="SELECT :unknown_param;\n")}
        )
        with self.assertRaises(migrate.MigrationFailureError) as ctx:
            migrate.apply(conn, dir_)
        self.assertEqual(ctx.exception.statement_index, 0)
        # The progress row was committed by the bootstrap, then the pass rolled back.
        self.assertEqual(progress(conn), [("0001_bad", "", 0)])
        self.assertEqual(history(conn)[0]["status"], "failed")


class BackfillTimeouts(SQLiteCase):
    def test_a_timeout_keeps_committed_batches_and_resumes(self):
        jobs = 25
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_backfill.sql": NUMERIC_SLOW})
        raw = self.conn()
        raw.isolation_level = None
        raw.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, ran INTEGER NOT NULL DEFAULT 0)")
        raw.executescript(
            "".join(f"INSERT INTO jobs (id) VALUES ({i});\n" for i in range(1, jobs + 1))
        )

        with self.assertRaises(StatementTimeoutError):
            migrate.apply(conn, dir_, timeout=0.5)

        migration_id, cursor, passes = progress(conn)[0]
        self.assertEqual(migration_id, "0001_backfill")
        # The pass that timed out rolled back, so the cursor still counts every committed row.
        self.assertEqual(int(cursor), 1)
        self.assertEqual(passes, 1)
        self.assertEqual(rows(conn, "SELECT count(*) FROM jobs WHERE ran = 1")[0][0], 1)
        self.assertEqual(rows(conn, "SELECT max(ran) FROM jobs")[0][0], 1)
        self.assertEqual(history(conn)[0]["status"], "failed")
        self.assertIn("limit", history(conn)[0]["error"])

        write_file(dir_, "0001_backfill.sql", NUMERIC)
        record = next(
            r for r in migrate.apply(conn, dir_).applied if r.migration_id == "0001_backfill"
        )
        self.assertTrue(record.resumed)
        self.assertEqual(rows(conn, "SELECT count(*) FROM jobs WHERE ran = 1")[0][0], jobs)
        self.assertEqual(rows(conn, "SELECT max(ran) FROM jobs")[0][0], 1)
        self.assertEqual(progress(conn), [])

    def test_arguments_are_validated(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": ONE})
        for bad in (0, -3, "many", 1.5, True):
            with self.assertRaises(UsageError):
                migrate.apply(conn, dir_, max_passes=bad)
        for bad in ("3s", True):
            with self.assertRaises(UsageError):
                migrate.apply(conn, dir_, timeout=bad)


if __name__ == "__main__":
    import unittest

    unittest.main()
