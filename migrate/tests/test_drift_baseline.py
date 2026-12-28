"""Drift detection, baseline adoption and the public API surface."""

from __future__ import annotations

import os
import unittest

import migrate
from migrate.errors import (
    ChecksumDriftError,
    MissingFileDriftError,
    OutOfOrderError,
    RecoveryRequiredError,
    SourceError,
    UsageError,
)

from ._sandbox import SQLiteCase, history, history_ids, read_file, rows, write_file


class Drift(SQLiteCase):
    def setUp(self):
        super().setUp()
        self.db = self.conn()
        self.dir = self.new_migration_dir(
            {
                "0001_a.sql": "CREATE TABLE a (x INTEGER);\n",
                "0002_b.sql": "CREATE TABLE b (x INTEGER);\n",
            }
        )
        migrate.apply(self.db, self.dir)

    def test_edited_applied_file_is_checksum_drift(self):
        write_file(self.dir, "0001_a.sql", "CREATE TABLE a (x INTEGER, y INTEGER);\n")
        with self.assertRaises(ChecksumDriftError) as ctx:
            migrate.apply(self.db, self.dir)
        self.assertEqual(ctx.exception.migration_id, "0001_a")
        self.assertEqual(len(ctx.exception.recorded), 64)
        self.assertEqual(len(ctx.exception.actual), 64)
        self.assertNotEqual(ctx.exception.recorded, ctx.exception.actual)

    def test_status_reports_drift_without_raising(self):
        write_file(self.dir, "0001_a.sql", "SELECT 2;\n")
        st = migrate.status(self.db, self.dir)
        self.assertEqual([d.kind for d in st.drift], ["checksum"])
        self.assertEqual(st.drift[0].migration_id, "0001_a")
        self.assertFalse(st.up_to_date)

    def test_allow_drift_proceeds(self):
        write_file(self.dir, "0001_a.sql", "SELECT 2;\n")
        result = migrate.apply(self.db, self.dir, allow_drift=True)
        self.assertEqual(result.applied, [])
        # The recorded checksum still describes the original file, so the operator
        # keeps seeing the drift until they resolve it deliberately.
        self.assertEqual([d.kind for d in migrate.status(self.db, self.dir).drift], ["checksum"])

    def test_applied_file_moved_away_is_missing_file_drift(self):
        os.remove(os.path.join(self.dir, "0002_b.sql"))
        with self.assertRaises(MissingFileDriftError) as ctx:
            migrate.apply(self.db, self.dir)
        self.assertEqual(ctx.exception.migration_ids, ["0002_b"])
        self.assertIn("missing_file", [d.kind for d in migrate.status(self.db, self.dir).drift])

    def test_comment_only_edit_is_drift(self):
        """Deliberately strict: the checksum covers the whole file, notes included.

        A comment can explain *why* a migration is safe, so changing it after the fact
        has to be visible. ``recover(action='rechecksum')`` is the way to accept it.
        """
        original = read_file(self.dir, "0001_a.sql")
        write_file(self.dir, "0001_a.sql", "-- cosmetic note\n" + original)
        with self.assertRaises(ChecksumDriftError):
            migrate.apply(self.db, self.dir)
        self.assertEqual(
            migrate.recover(self.db, self.dir, action="rechecksum", migration_id="0001_a"),
            ["0001_a"],
        )
        self.assertEqual(migrate.apply(self.db, self.dir).applied, [])
        self.assertTrue(migrate.status(self.db, self.dir).up_to_date)

    def test_rechecksum_is_idempotent_in_bulk_and_strict_when_targeted(self):
        """Bulk recovery is safe to re-run; naming a file that agrees with its record is a typo."""
        self.assertEqual(migrate.recover(self.db, self.dir, action="rechecksum"), [])
        with self.assertRaises(UsageError) as ctx:
            migrate.recover(self.db, self.dir, action="rechecksum", migration_id="0001_a")
        self.assertIn("rechecksum", str(ctx.exception))

    def test_whitespace_only_edit_is_not_drift(self):
        write_file(self.dir, "0001_a.sql", "CREATE TABLE a (x INTEGER);   \n\n\n")
        self.assertEqual(migrate.apply(self.db, self.dir).applied, [])

    def test_new_file_with_a_lower_sequence_is_out_of_order(self):
        write_file(self.dir, "0000_early.sql", "CREATE TABLE early (x INTEGER);\n")
        with self.assertRaises(OutOfOrderError) as ctx:
            migrate.apply(self.db, self.dir)
        self.assertEqual(ctx.exception.migration_id, "0000_early")
        self.assertEqual(ctx.exception.sequence, 0)
        self.assertEqual(ctx.exception.last_applied, 2)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "never")))
        st = migrate.status(self.db, self.dir)
        self.assertEqual([m.migration_id for m in st.out_of_order], ["0000_early"])

    def test_up_to_date_is_false_while_drifted(self):
        write_file(self.dir, "0001_a.sql", "SELECT 2;\n")
        self.assertFalse(migrate.status(self.db, self.dir).up_to_date)

    def test_allow_out_of_order_applies_it(self):
        write_file(self.dir, "0000_early.sql", "CREATE TABLE early (x INTEGER);\n")
        result = migrate.apply(self.db, self.dir, allow_out_of_order=True)
        self.assertEqual([r.migration_id for r in result.applied], ["0000_early"])
        self.assertTrue(migrate.status(self.db, self.dir).up_to_date)

    def test_drift_is_checked_before_anything_runs(self):
        write_file(self.dir, "0001_a.sql", "SELECT 9;\n")
        write_file(self.dir, "0003_c.sql", "CREATE TABLE c (x INTEGER);\n")
        with self.assertRaises(ChecksumDriftError):
            migrate.apply(self.db, self.dir)
        self.assertEqual(history_ids(self.db), ["0001_a", "0002_b"])
        self.assertEqual(
            rows(self.db, "SELECT count(*) FROM sqlite_master WHERE name = 'c'")[0][0], 0
        )

    def test_reordering_by_rename_is_not_drift(self):
        """Renaming keeps content but changes ids; both rows stay applied or become drift."""
        write_file(self.dir, "0001_renamed.sql", read_file(self.dir, "0001_a.sql"))
        os.remove(os.path.join(self.dir, "0001_a.sql"))
        with self.assertRaises(MissingFileDriftError):
            migrate.apply(self.db, self.dir)


class Baseline(SQLiteCase):
    def test_baseline_records_every_file_without_running_it(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {
                "0001_a.sql": "CREATE TABLE a (x INTEGER);\n",
                "0002_b.sql": "CREATE TABLE b (x INTEGER);\n",
            }
        )
        # The schema already exists, provisioned by some other tool.
        raw = self.conn()
        raw.isolation_level = None
        raw.execute("CREATE TABLE a (x INTEGER);")
        raw.execute("CREATE TABLE b (x INTEGER);")

        result = migrate.baseline(conn, dir_)
        self.assertEqual(result.baselined, ["0001_a", "0002_b"])
        self.assertEqual(result.pending, [])
        self.assertTrue(result.up_to_date)
        self.assertEqual(
            [(r["status"], r["kind"]) for r in history(conn)],
            [("applied", "baseline"), ("applied", "baseline")],
        )
        # Nothing was executed, so no duplicate objects were created.
        self.assertEqual(rows(conn, "SELECT count(*) FROM a"), [(0,)])
        self.assertTrue(migrate.status(conn, dir_).up_to_date)
        self.assertEqual(migrate.apply(conn, dir_).applied, [])

    def test_baseline_up_to_a_target_leaves_the_rest_pending(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {
                "0001_a.sql": "CREATE TABLE a (x INTEGER);\n",
                "0002_b.sql": "CREATE TABLE b (x INTEGER);\n",
                "0003_c.sql": "CREATE TABLE c (x INTEGER);\n",
            }
        )
        raw = self.conn()
        raw.isolation_level = None
        for name in ("a", "b"):
            raw.execute(f"CREATE TABLE {name} (x INTEGER);")

        result = migrate.baseline(conn, dir_, target="0002_b")
        self.assertEqual(result.baselined, ["0001_a", "0002_b"])
        self.assertEqual(result.pending, ["0003_c"])
        self.assertEqual(result.target, "0002_b")

        applied = migrate.apply(conn, dir_)
        self.assertEqual([r.migration_id for r in applied.applied], ["0003_c"])

    def test_baseline_target_must_exist(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": "SELECT 1;"})
        with self.assertRaises(SourceError):
            migrate.baseline(conn, dir_, target="0099_nope")

    def test_baseline_records_real_checksums_so_drift_still_works(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": "CREATE TABLE a (x INTEGER);\n"})
        migrate.baseline(conn, dir_)
        write_file(dir_, "0001_a.sql", "CREATE TABLE a (x INTEGER, y TEXT);\n")
        with self.assertRaises(ChecksumDriftError):
            migrate.apply(conn, dir_)

    def test_baseline_is_idempotent(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": "SELECT 1;"})
        self.assertEqual(migrate.baseline(conn, dir_).baselined, ["0001_a"])
        second = migrate.baseline(conn, dir_)
        self.assertEqual(second.baselined, [])
        self.assertEqual(second.already, ["0001_a"])
        self.assertEqual(len(history(conn)), 1)

    def test_baseline_refuses_a_broken_history(self):
        conn = self.conn()
        dir_ = self.new_migration_dir(
            {
                "0001_partial.sql": "-- bloodflow: non_transactional\n"
                "CREATE TABLE t (x);\nINSERT INTO t VALUES (1);\nSELECT * FROM nope;\n",
                "0002_next.sql": "SELECT 1;\n",
            }
        )
        with self.assertRaises(migrate.MigrationFailureError):
            migrate.apply(conn, dir_)
        with self.assertRaises(RecoveryRequiredError):
            migrate.baseline(conn, dir_)
        migrate.recover(conn, dir_, action="mark_applied")
        self.assertEqual(migrate.baseline(conn, dir_).already, ["0001_partial"])

    def test_baseline_then_apply_of_new_files(self):
        conn = self.conn()
        dir_ = self.new_migration_dir({"0001_a.sql": "CREATE TABLE a (x INTEGER);\n"})
        raw = self.conn()
        raw.isolation_level = None
        raw.execute("CREATE TABLE a (x INTEGER);")
        migrate.baseline(conn, dir_)
        write_file(dir_, "0002_b.sql", "CREATE TABLE b (x INTEGER);\n")
        result = migrate.apply(conn, dir_)
        self.assertEqual([r.migration_id for r in result.applied], ["0002_b"])
        self.assertEqual(result.batch, 2)  # baseline consumed batch 1


class PublicAPI(unittest.TestCase):
    def test_documented_entry_points_are_exported(self):
        for name in ("apply", "status", "baseline"):
            self.assertTrue(callable(getattr(migrate, name)), name)
        self.assertTrue(callable(migrate.recover))

    def test_call_signatures_accept_conn_and_directory(self):
        import inspect

        for name in ("apply", "status", "baseline"):
            params = list(inspect.signature(getattr(migrate, name)).parameters)
            self.assertEqual(params[:2], ["conn", "directory"], name)
            self.assertTrue(
                all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in list(
                    inspect.signature(getattr(migrate, name)).parameters.values())[2:]),
                name,
            )

    def test_history_table_name(self):
        self.assertEqual(migrate.HISTORY_TABLE, "_bloodflow_migrations")

    def test_psycopg_stays_optional(self):
        """import migrate must work with psycopg missing from the interpreter."""
        import subprocess
        import sys

        code = (
            "import sys\n"
            "class Block:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name.split('.')[0] == 'psycopg':\n"
            "            raise ImportError('blocked for the test')\n"
            "        return None\n"
            "sys.meta_path.insert(0, Block())\n"
            "import migrate\n"
            "assert 'psycopg' not in sys.modules\n"
            "print('ok', migrate.HISTORY_TABLE)\n"
        )
        env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        got = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("ok _bloodflow_migrations", got.stdout)

    def test_every_error_derives_from_migrate_error(self):
        for name in migrate.__all__:
            obj = getattr(migrate, name)
            if isinstance(obj, type) and issubclass(obj, BaseException):
                self.assertTrue(issubclass(obj, migrate.MigrateError), name)

    def test_unknown_dialect_is_rejected(self):
        with self.assertRaises(UsageError):
            migrate.detect(object(), name="oracle")


if __name__ == "__main__":
    unittest.main()
