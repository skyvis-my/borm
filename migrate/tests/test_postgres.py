"""PostgreSQL behaviour: transactional DDL, advisory locking, timeouts and concurrent indexes.

Skipped when this interpreter has no psycopg 3 or the machine has no server binaries; see
:mod:`migrate.tests._pgcluster` for how a throwaway postmaster is brought up. Only
:class:`ClusterSelection` runs regardless, since it tests binary discovery, not a server.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
import unittest

import migrate
from migrate.errors import (
    ChecksumDriftError,
    LockTimeoutError,
    MigrationFailureError,
    RecoveryRequiredError,
    StatementTimeoutError,
    UsageError,
)
from migrate.runner import LOCK_NAMESPACE

from . import _pgcluster
from ._pgcluster import shared, unsupported_reason

try:  # only needed to name the driver error a manual build raises
    import psycopg
except ImportError:  # pragma: no cover - the whole module skips in that case
    psycopg = None
from ._sandbox import migration_dir, write_file

SKIP = unsupported_reason()

LOGS = {
    "0001_logs.sql": "CREATE TABLE logs (msg text NOT NULL);\n",
    "0002_broken.sql": (
        "CREATE TABLE never (id integer PRIMARY KEY);\n"
        "INSERT INTO logs (msg) VALUES ('half way');\n"
        "SELECT * FROM missing_table;\n"
    ),
    "0003_after.sql": "CREATE TABLE never_ran (id integer);\n",
}

PARTIAL = {
    "0001_partial.sql": (
        "-- bloodflow: non_transactional\n"
        "CREATE TABLE counters (n integer NOT NULL);\n"
        "INSERT INTO counters VALUES (1);\n"
        "SELECT * FROM nope;\n"
    ),
    "0002_next.sql": "CREATE TABLE next_t (x integer);\n",
}

# 'COALESCE(NULLIF(...))' keeps the empty initial cursor usable, and proves the engine leaves
# PostgreSQL's :: cast operator alone while binding :cursor.
BACKFILL = """-- bloodflow: resumable
UPDATE jobs SET ran = ran + 1
 WHERE id = (SELECT min(id) FROM jobs
             WHERE id > COALESCE(NULLIF(:cursor, '')::bigint, 0) AND ran = 0);
UPDATE _bloodflow_backfill_progress
   SET cursor = COALESCE((SELECT max(id)::text FROM jobs WHERE ran = 1), :cursor)
 WHERE migration_id = :migration_id;
"""


def q(conn, sql, params=None):
    return conn.execute(sql, params).fetchall()


def run(conn, sql, params=None):
    """Execute without fetching: psycopg refuses records from DDL and DML."""
    conn.execute(sql, params)


def q1(conn, sql, params=None):
    return q(conn, sql, params)[0][0]


@unittest.skipIf(SKIP, SKIP)
class PostgresCase(unittest.TestCase):
    """One throwaway database per test, inside one throwaway cluster."""

    def setUp(self) -> None:
        self.cluster = shared()
        self.dbname = self.cluster.new_database()
        self.addCleanup(self.cluster.drop_database, self.dbname)
        self.conn = self.cluster.connect(self.dbname)
        self.conn.autocommit = True  # the engine takes over transaction control itself
        self.addCleanup(self.conn.close)
        self.dir = migration_dir({})
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))

    def extra(self, **files: str) -> str:
        for name, body in files.items():
            write_file(self.dir, name, body)
        return self.dir

    def session(self):
        conn = self.cluster.connect(self.dbname)
        conn.autocommit = True
        self.addCleanup(conn.close)
        return conn

    def tables(self) -> set[str]:
        return {
            r[0]
            for r in q(
                self.conn,
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                "AND tablename NOT LIKE '_bloodflow%'",
            )
        }

    def history(self) -> list[dict]:
        cols = ("migration_id", "checksum", "status", "kind", "started_at", "applied_at",
                "duration_ms", "attempts", "batch", "error")
        if q1(self.conn, "SELECT to_regclass('_bloodflow_migrations') IS NULL"):
            return []
        return [
            dict(zip(cols, row))
            for row in q(
                self.conn,
                "SELECT " + ", ".join(cols) + " FROM _bloodflow_migrations ORDER BY started_at",
            )
        ]

    def index_state(self, name: str):
        return q(
            self.conn,
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = %s",
            (name,),
        )

    def wait_for(self, predicate, limit: float = 60.0) -> bool:
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            try:
                if predicate():
                    return True
            except Exception:
                pass
            time.sleep(0.01)
        return False


class TransactionalPolicy(PostgresCase):
    def test_a_failing_migration_rolls_back_its_ddl_and_dml(self):
        self.extra(**LOGS)
        with self.assertRaises(MigrationFailureError) as ctx:
            migrate.apply(self.conn, self.dir)

        err = ctx.exception
        self.assertEqual(err.migration_id, "0002_broken")
        self.assertEqual(err.statement_index, 2)
        self.assertEqual(err.line, 3)
        self.assertIn("missing_table", str(err.cause))

        # PostgreSQL rolls DDL back, so the failed file left no trace at all.
        self.assertEqual(self.tables(), {"logs"})
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM logs"), 0)
        rows_ = self.history()
        self.assertEqual([(r["migration_id"], r["status"]) for r in rows_],
                         [("0001_logs", "applied"), ("0002_broken", "failed")])
        # The pending row was written inside the unit, so it rolled back with it.
        self.assertEqual([r for r in rows_ if r["status"] == "pending"], [])
        self.assertIn('relation "missing_table" does not exist', rows_[1]["error"])

    def test_the_next_apply_retries_a_failed_transactional_file(self):
        self.extra(**LOGS)
        with self.assertRaises(MigrationFailureError):
            migrate.apply(self.conn, self.dir)
        run(self.conn, "CREATE TABLE missing_table (id integer)")
        result = migrate.apply(self.conn, self.dir)
        self.assertEqual(
            [r.migration_id for r in result.applied], ["0002_broken", "0003_after"]
        )
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM logs"), 1)
        row = next(r for r in self.history() if r["migration_id"] == "0002_broken")
        self.assertEqual((row["status"], row["attempts"]), ("applied", 2))
        self.assertIsNone(row["error"])
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM _bloodflow_migrations"), 3)

    def test_replay_is_a_no_op(self):
        self.extra(**LOGS)
        write_file(self.dir, "0002_broken.sql", "INSERT INTO logs (msg) VALUES ('ok');\n")
        migrate.apply(self.conn, self.dir)
        self.assertEqual(migrate.apply(self.conn, self.dir).applied, [])
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM logs"), 1)

    def test_a_non_transactional_failure_keeps_its_effects(self):
        self.extra(**PARTIAL)
        with self.assertRaises(MigrationFailureError):
            migrate.apply(self.conn, self.dir)
        # Each statement committed on its own, so DDL and DML both survived.
        self.assertEqual(self.tables(), {"counters"})
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM counters"), 1)
        self.assertEqual(self.history()[-1]["status"], "failed")
        self.assertEqual([r["migration_id"] for r in migrate.status(self.conn, self.dir).interrupted],
                         [])
        with self.assertRaises(RecoveryRequiredError):
            migrate.apply(self.conn, self.dir)
        self.assertNotIn("next_t", self.tables())

        self.assertEqual(
            migrate.recover(self.conn, self.dir, action="mark_applied"), ["0001_partial"]
        )
        result = migrate.apply(self.conn, self.dir)
        self.assertEqual([r.migration_id for r in result.applied], ["0002_next"])
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM counters"), 1)

    def test_status_reports_the_postgres_identity(self):
        self.extra(**{"0001_a.sql": "CREATE TABLE a (x integer);\n"})
        st = migrate.status(self.conn, self.dir)
        self.assertEqual(st.dialect, "postgres")
        self.assertIn(self.dbname, st.database)
        self.assertFalse(st.initialized)
        self.assertEqual([m.migration_id for m in st.pending], ["0001_a"])
        migrate.apply(self.conn, self.dir)
        st = migrate.status(self.conn, self.dir)
        self.assertTrue(st.initialized)
        self.assertTrue(st.up_to_date)
        self.assertEqual([r["kind"] for r in self.history()], ["versioned"])


class Timeouts(PostgresCase):
    def test_statement_timeout_cancels_and_rolls_back_the_unit(self):
        self.extra(
            **{
                "0001_a.sql": "CREATE TABLE slept (x integer);\n"
                "INSERT INTO slept VALUES (1);\n"
                "SELECT pg_sleep(5);\n"
            }
        )
        started = time.monotonic()
        with self.assertRaises(StatementTimeoutError) as ctx:
            migrate.apply(self.conn, self.dir, timeout=0.5)
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn("statement timeout", str(ctx.exception))
        self.assertEqual(self.tables(), set())
        row = self.history()[0]
        self.assertEqual(row["status"], "failed")
        self.assertIn("limit", row["error"])
        self.assertEqual(q1(self.conn, "SHOW statement_timeout"), "0")

    def test_a_file_level_timeout_directive_is_used(self):
        self.extra(
            **{
                "0001_a.sql": "-- bloodflow: timeout=400ms\nSELECT pg_sleep(5);\n"
            }
        )
        started = time.monotonic()
        with self.assertRaises(StatementTimeoutError):
            migrate.apply(self.conn, self.dir)
        self.assertLess(time.monotonic() - started, 10)

    def test_a_table_lock_wait_gives_up_at_lock_timeout(self):
        holder = self.session()
        run(holder, "CREATE TABLE widgets (id integer)")
        holder.execute("BEGIN")
        holder.execute("LOCK TABLE widgets IN ACCESS EXCLUSIVE MODE")
        self.addCleanup(lambda: holder.execute("ROLLBACK"))
        self.extra(**{"0001_widen.sql": "ALTER TABLE widgets ADD COLUMN note text;\n"})

        with self.assertRaises(LockTimeoutError) as ctx:
            migrate.apply(self.conn, self.dir, lock_timeout=0.4)
        self.assertIn("lock timeout", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, MigrationFailureError)
        columns = {r[0] for r in q(
            self.conn,
            "SELECT attname FROM pg_attribute WHERE attrelid = 'widgets'::regclass "
            "AND attnum > 0",
        )}
        self.assertNotIn("note", columns)
        # The unit had begun, so the attempt is recorded for the operator to read.
        row = self.history()[0]
        self.assertEqual(row["status"], "failed")
        self.assertIn("lock timeout", row["error"])

        holder.execute("ROLLBACK")
        self.assertEqual(
            [r.migration_id for r in migrate.apply(self.conn, self.dir).applied], ["0001_widen"]
        )


class AdvisoryLock(PostgresCase):
    def test_a_run_that_cannot_take_the_lock_does_not_touch_the_database(self):
        holder = self.session()
        holder.execute("SELECT pg_advisory_lock(%s)", (migrate.lock_key(LOCK_NAMESPACE),))
        self.addCleanup(lambda: holder.execute("SELECT pg_advisory_unlock(%s)", (migrate.lock_key(LOCK_NAMESPACE),)))
        self.extra(**{"0001_a.sql": "CREATE TABLE a (x integer);\n"})

        with self.assertRaises(LockTimeoutError) as ctx:
            migrate.apply(self.conn, self.dir, lock_timeout=0.3)
        self.assertIn("migration lock", str(ctx.exception))
        # It gave up before bootstrapping, so there is no history and no half-done attempt.
        self.assertTrue(q1(self.conn, "SELECT to_regclass('_bloodflow_migrations') IS NULL"))
        self.assertEqual(self.tables(), set())

        holder.execute("SELECT pg_advisory_unlock(%s)", (migrate.lock_key(LOCK_NAMESPACE),))
        migrate.apply(self.conn, self.dir, lock_timeout=10)
        self.assertEqual(self.tables(), {"a"})

    def test_two_applies_serialize_and_run_the_files_once(self):
        self.extra(
            **{
                "0001_marks.sql": "CREATE TABLE visits (tag text NOT NULL);\n",
                "0002_slow.sql": "INSERT INTO visits (tag) VALUES ('slow');\n"
                "SELECT pg_sleep(1.5);\n",
            }
        )
        outcome: dict = {}

        def worker():
            conn = self.cluster.connect(self.dbname)
            conn.autocommit = True
            try:
                outcome["result"] = migrate.apply(conn, self.dir)
            except BaseException as exc:  # surfaced by the assertion below
                outcome["error"] = exc
            finally:
                conn.close()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 120)
        self.assertTrue(
            self.wait_for(
                lambda: q1(
                    self.conn,
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                    "AND pid <> pg_backend_pid()",
                )
                == 1
            ),
            "the first worker never took the migration lock",
        )

        later = migrate.apply(self.conn, self.dir, lock_timeout=60)
        thread.join(timeout=120)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", outcome, outcome.get("error"))
        # One of the two ran each file; the other queued behind the advisory lock and stood down.
        first, second = outcome["result"], later
        ran = [r.migration_id for r in first.applied] + [r.migration_id for r in second.applied]
        self.assertEqual(sorted(ran), ["0001_marks", "0002_slow"])
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM visits"), 1)
        self.assertEqual([r["attempts"] for r in self.history()], [1, 1])
        self.assertTrue(migrate.status(self.conn, self.dir).up_to_date)

    def test_the_lock_namespace_key_is_a_stable_signed_bigint(self):
        key = migrate.lock_key(LOCK_NAMESPACE)
        self.assertIsInstance(key, int)
        self.assertTrue(-(2**63) <= key < 2**63)
        self.assertEqual(key, migrate.lock_key(LOCK_NAMESPACE))
        self.assertNotEqual(key, migrate.lock_key("bloodflow:other"))

    def test_the_session_is_left_as_it_was_found(self):
        self.extra(**{"0001_a.sql": "CREATE TABLE a (x integer);\n"})
        migrate.apply(self.conn, self.dir, timeout=30, lock_timeout=30)
        self.assertTrue(self.conn.autocommit)
        self.assertEqual(q1(self.conn, "SHOW statement_timeout"), "0")
        self.assertEqual(q1(self.conn, "SHOW lock_timeout"), "0")
        self.assertEqual(
            q1(
                self.conn,
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                "AND pid = pg_backend_pid()",
            ),
            0,
        )
        if psycopg is not None:
            self.assertEqual(
                self.conn.info.transaction_status, psycopg.pq.TransactionStatus.IDLE
            )


class ConcurrentIndex(PostgresCase):
    SEED = (
        "CREATE TABLE people (id integer PRIMARY KEY, email text NOT NULL);\n"
        "INSERT INTO people (id, email) VALUES (1, 'a@x.dev'), (2, 'b@x.dev');\n"
    )
    INDEX = (
        "-- bloodflow: concurrent_index\n"
        "CREATE UNIQUE INDEX CONCURRENTLY people_email_key ON people (email);\n"
    )

    def test_a_concurrent_index_builds_outside_a_transaction(self):
        self.extra(**{"0001_people.sql": self.SEED, "0002_email.sql": self.INDEX})
        result = migrate.apply(self.conn, self.dir)
        self.assertEqual([r.migration_id for r in result.applied], ["0001_people", "0002_email"])
        self.assertEqual(self.index_state("people_email_key"), [(True,)])
        # The build is visible to other sessions while it runs, which is the whole point:
        # an index built in a transaction would not exist as a committed row at all.
        self.assertEqual(
            q1(
                self.conn,
                "SELECT indisready FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = 'people_email_key'",
            ),
            True,
        )

    def test_a_failed_concurrent_build_is_not_silently_retried_as_valid(self):
        """A duplicate key leaves an invalid index behind; the engine clears it and rebuilds."""
        self.extra(
            **{
                "0001_people.sql": self.SEED.replace(
                    "(2, 'b@x.dev')", "(2, 'a@x.dev')"
                ),  # two rows share an email
            }
        )
        migrate.apply(self.conn, self.dir)
        # A build that fails on data leaves an invalid index behind, which is what the engine
        # has to notice and clear before it can try again.
        with self.assertRaises(psycopg.errors.UniqueViolation if psycopg else Exception):
            run(self.conn, "CREATE UNIQUE INDEX CONCURRENTLY people_email_key ON people (email)")
        self.assertEqual(self.index_state("people_email_key"), [(False,)])

        write_file(
            self.dir,
            "0002_email.sql",
            "-- bloodflow: concurrent_index\n"
            "DELETE FROM people WHERE id = 2;\n" + self.INDEX.split("\n", 1)[1],
        )
        result = migrate.apply(self.conn, self.dir)
        self.assertEqual([r.migration_id for r in result.applied], ["0002_email"])
        self.assertEqual(self.index_state("people_email_key"), [(True,)])
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM people"), 1)

    def test_recover_retry_clears_the_invalid_index(self):
        """An interrupted build blocks the retry until the stale index is dropped."""
        self.extra(
            **{
                "0001_people.sql": self.SEED.replace("(2, 'b@x.dev')", "(2, 'a@x.dev')"),
                "0002_email.sql": self.INDEX,
            }
        )
        with self.assertRaises(MigrationFailureError):
            migrate.apply(self.conn, self.dir)
        self.assertEqual(self.index_state("people_email_key"), [(False,)])
        self.assertEqual(self.history()[-1]["status"], "failed")

        self.assertEqual(migrate.recover(self.conn, self.dir, action="retry"), ["0002_email"])
        self.assertEqual(self.index_state("people_email_key"), [])
        self.assertEqual([r["migration_id"] for r in self.history()], ["0001_people"])

        # Only the never-applied file is edited, so there is no drift to explain.
        write_file(
            self.dir,
            "0002_email.sql",
            "-- bloodflow: concurrent_index\n"
            "DELETE FROM people WHERE id = 2;\n" + self.INDEX.split("\n", 1)[1],
        )
        result = migrate.apply(self.conn, self.dir)
        self.assertEqual([r.migration_id for r in result.applied], ["0002_email"])
        self.assertEqual(self.index_state("people_email_key"), [(True,)])
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM people"), 1)

    def test_a_concurrent_index_file_is_recorded_as_versioned(self):
        self.extra(**{"0001_people.sql": self.SEED, "0002_email.sql": self.INDEX})
        migrate.apply(self.conn, self.dir)
        self.assertEqual([r["kind"] for r in self.history()], ["versioned", "versioned"])
        self.assertTrue(all(r["applied_at"] for r in self.history()))


class HistoryOnPostgres(PostgresCase):
    def test_baseline_adopts_a_schema_that_already_exists(self):
        run(self.conn, "CREATE TABLE a (x integer)")
        self.extra(**{"0001_a.sql": "CREATE TABLE a (x integer);\n"})
        result = migrate.baseline(self.conn, self.dir)
        self.assertEqual(result.baselined, ["0001_a"])
        self.assertTrue(result.up_to_date)
        row = self.history()[0]
        self.assertEqual((row["status"], row["kind"]), ("applied", "baseline"))
        self.assertEqual(row["checksum"], migrate.discover(self.dir)[0].checksum)
        self.assertEqual(migrate.apply(self.conn, self.dir).applied, [])
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM a"), 0)

    def test_edited_applied_file_is_checksum_drift(self):
        self.extra(**{"0001_a.sql": "CREATE TABLE a (x integer);\n"})
        migrate.apply(self.conn, self.dir)
        write_file(self.dir, "0001_a.sql", "CREATE TABLE a (x integer, y text);\n")
        with self.assertRaises(ChecksumDriftError) as ctx:
            migrate.apply(self.conn, self.dir)
        self.assertEqual(ctx.exception.migration_id, "0001_a")
        st = migrate.status(self.conn, self.dir)
        self.assertEqual([d.kind for d in st.drift], ["checksum"])
        self.assertFalse(st.up_to_date)
        self.assertEqual(migrate.recover(self.conn, self.dir, action="rechecksum"), ["0001_a"])
        self.assertTrue(migrate.status(self.conn, self.dir).up_to_date)

    def test_resumable_backfill_binds_named_placeholders(self):
        jobs = 12
        self.extra(
            **{
                "0001_jobs.sql": "CREATE TABLE jobs (id bigint PRIMARY KEY, "
                "ran integer NOT NULL DEFAULT 0);\n"
                f"INSERT INTO jobs (id) SELECT g FROM generate_series(1, {jobs}) g;\n"
            }
        )
        migrate.apply(self.conn, self.dir)
        self.extra(**{"0002_backfill.sql": BACKFILL})

        with self.assertRaises(migrate.BackfillNotConvergedError) as ctx:
            migrate.apply(self.conn, self.dir, max_passes=5)
        self.assertEqual(ctx.exception.cursor, "5")
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM jobs WHERE ran = 1"), 5)
        self.assertEqual(
            q(self.conn, "SELECT migration_id, cursor, passes FROM _bloodflow_backfill_progress"),
            [("0002_backfill", "5", 5)],
        )

        record = migrate.apply(self.conn, self.dir).applied[0]
        self.assertTrue(record.resumed)
        self.assertEqual(q1(self.conn, "SELECT count(*) FROM jobs WHERE ran = 1"), jobs)
        self.assertEqual(q1(self.conn, "SELECT max(ran) FROM jobs"), 1)
        self.assertEqual(q(self.conn, "SELECT * FROM _bloodflow_backfill_progress"), [])

    def test_timestamps_are_the_same_fixed_width_format_as_sqlite(self):
        import re

        self.extra(**{"0001_a.sql": "CREATE TABLE a (x integer);\n"})
        migrate.apply(self.conn, self.dir)
        row = self.history()[0]
        self.assertRegex(
            row["started_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+00:00$"
        )
        self.assertLessEqual(row["started_at"], row["applied_at"])
        self.assertIsInstance(row["duration_ms"], int)

    def test_an_unsupported_connection_type_is_reported(self):
        with self.assertRaises(UsageError):
            migrate.detect(object())


class ClusterSelection(unittest.TestCase):
    """How the throwaway cluster locates its server binaries (no server needed)."""

    def use(self, value: str | None) -> None:
        previous = os.environ.get(_pgcluster.BIN_ENV)
        self.addCleanup(_restore, _pgcluster.BIN_ENV, previous)
        if value is None:
            os.environ.pop(_pgcluster.BIN_ENV, None)
        else:
            os.environ[_pgcluster.BIN_ENV] = value

    def candidates(self) -> list[str]:
        """Every bin directory the default search would consider, newest install first."""
        found: list[str] = []
        for root in _pgcluster.SEARCH_DIRS:
            if not os.path.isdir(root):
                continue
            entries = sorted(os.listdir(root), reverse=True)
            for path in [root, *(os.path.join(root, e, "bin") for e in entries)]:
                if path not in found and all(
                    os.path.exists(os.path.join(path, t)) for t in _pgcluster.TOOLS
                ):
                    found.append(path)
        return found

    def test_the_default_search_finds_a_usable_directory(self):
        self.use(None)
        found = _pgcluster.find_bin_dir()
        candidates = self.candidates()
        if found is None:
            self.assertEqual(candidates, [], f"{found} but {candidates} look usable")
            self.assertIsNotNone(_pgcluster.unsupported_reason())
            return
        self.assertTrue(all(os.path.exists(os.path.join(found, t)) for t in _pgcluster.TOOLS))
        if candidates:
            self.assertIn(found, candidates)

    def test_the_override_pins_one_version_and_an_unusable_one_refuses(self):
        candidates = self.candidates()
        if not candidates:
            self.skipTest("no PostgreSQL server binaries on this machine")
        usable = candidates[-1]  # the least preferred one, so the override is provably used
        self.use(usable)
        self.assertEqual(_pgcluster.find_bin_dir(), usable)
        # A reason here can only be about the driver: discovery found the server binaries.
        reason = _pgcluster.unsupported_reason()
        self.assertTrue(reason is None or "psycopg" in reason, reason)

        empty = tempfile.mkdtemp(prefix="bfpg.none.")
        self.addCleanup(shutil.rmtree, empty, True)
        self.use(empty)
        self.assertIsNone(_pgcluster.find_bin_dir())
        reason = _pgcluster.unsupported_reason()
        self.assertIsNotNone(reason)
        self.assertIn(_pgcluster.BIN_ENV, reason)
        self.assertIn(empty, reason)

    def test_clearing_the_override_restores_the_default_search(self):
        candidates = self.candidates()
        if not candidates:
            self.skipTest("no PostgreSQL server binaries on this machine")
        self.use(os.path.join(candidates[0], "not-a-cluster"))
        self.assertIsNone(_pgcluster.find_bin_dir())
        self.use(None)
        self.assertIn(_pgcluster.find_bin_dir(), candidates)


def _restore(key: str, value: str | None) -> None:
    if value is None:
        os.environ.pop(key, None)
    else:
        os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
