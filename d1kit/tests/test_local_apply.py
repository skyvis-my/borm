"""Local apply against a disposable SQLite file: what survives a failing migration.

The contract under test is that a migration and its ``_bloodflow_migrations`` row
commit in the *same* transaction, so any mid-file failure leaves neither behind.
"""

from __future__ import annotations

import unittest

from d1kit import (
    ApplyReport,
    DEFAULT_HISTORY_TABLE,
    MigrationApplier,
    MigrationHistory,
    PlanValidationError,
    apply_plan,
    build_plan,
    describe_plan,
    detect_inconsistencies,
    plan_source,
    table_names,
)
from d1kit.database import BatchResult, Statement, TransactionFailed
from d1kit.errors import AtomicityViolation, MigrationApplyError
from d1kit.testing import migration

from ._support import NoNetworkCase

GOOD = """CREATE TABLE users (
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL
);
INSERT INTO users (email) VALUES ('a@example.com');
"""

BROKEN = """CREATE TABLE orders (id INTEGER PRIMARY KEY);
INSERTZ INTO orders VALUES (1);
CREATE INDEX orders_id ON orders (id);
"""

IDEMPOTENT = """-- d1kit: idempotent
CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY);
"""

NON_ATOMIC = """-- d1kit: no-transaction
CREATE TABLE first (x INTEGER);
INSERTZ INTO first VALUES (1);
"""


class HappyPathTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = self.local()
        self.history = MigrationHistory(self.db, clock=lambda: "2026-01-01T00:00:00+00:00")

    def test_apply_creates_objects_and_history_rows(self) -> None:
        source = self.migrations(
            [("0001_users.sql", GOOD), ("0002_notes.sql", IDEMPOTENT)], journal=False
        )
        plan = plan_source(source, self.history)
        self.assertEqual(len(plan.steps), 2)
        report = apply_plan(plan, self.db, self.history)
        self.assertIsInstance(report, ApplyReport)
        self.assertTrue(report.ok)
        self.assertEqual(report.applied_names, ("0001_users", "0002_notes"))
        self.assertEqual(report.target, self.db.label)
        self.assertEqual(report.history_table, DEFAULT_HISTORY_TABLE)
        self.assertEqual(table_names(self.db), {DEFAULT_HISTORY_TABLE, "users", "notes"})
        self.assertEqual(self.db.all("SELECT email FROM users")[0]["email"], "a@example.com")
        rows = self.history.records()
        self.assertEqual([r.name for r in rows], ["0001_users", "0002_notes"])
        self.assertEqual([r.order_no for r in rows], [1, 2])
        self.assertEqual(rows[0].statements, 2)

    def test_second_run_is_a_no_op(self) -> None:
        source = self.migrations([("0001_users.sql", GOOD)], journal=False)
        apply_plan(plan_source(source, self.history), self.db, self.history)
        plan = plan_source(source, self.history)
        self.assertTrue(plan.is_empty)
        self.assertEqual(plan.pending_names, ())
        report = apply_plan(plan, self.db, self.history)
        self.assertEqual(report.applied_names, ())
        self.assertEqual(len(self.history.records()), 1)
        self.assertIn("nothing to apply", describe_plan(plan))

    def test_dry_run_writes_nothing(self) -> None:
        source = self.migrations([("0001_users.sql", GOOD)], journal=False)
        plan = plan_source(source, self.history)
        report = apply_plan(plan, self.db, self.history, dry_run=True)
        self.assertEqual(report.planned_names, ("0001_users",))
        self.assertEqual(report.applied_names, ())
        self.assertEqual(table_names(self.db), set())

    def test_step_is_one_batch_containing_migration_and_history_row(self) -> None:
        source = self.migrations([("0001_users.sql", GOOD)], journal=False)
        plan = plan_source(source, self.history)
        statements = plan.steps[0].statements
        self.assertEqual(len(statements), 4)  # CREATE TABLE, INSERT, INSERT history…
        self.assertEqual(statements[-1][0].split()[0], "INSERT")
        self.assertIn(DEFAULT_HISTORY_TABLE, statements[-1][0])
        # the managed history table is created in the same first batch
        self.assertEqual(statements[0][0].split()[0:4], ["CREATE", "TABLE", "IF", "NOT"])

    def test_group_directive_makes_two_files_one_transaction(self) -> None:
        source = self.migrations(
            [("0001_a.sql", "-- d1kit: group=g\nCREATE TABLE a (x INTEGER);"),
             ("0002_b.sql", "-- d1kit: group=g\nCREATE TABLE b (x INTEGER);")],
            journal=False,
        )
        plan = plan_source(source, self.history)
        self.assertEqual(len(plan.steps), 1)
        self.assertEqual(plan.steps[0].key, "g")
        report = apply_plan(plan, self.db, self.history)
        self.assertEqual(report.applied_names, ("0001_a", "0002_b"))
        self.assertEqual(table_names(self.db), {DEFAULT_HISTORY_TABLE, "a", "b"})


class FailureRollbackTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = self.local()
        self.history = MigrationHistory(self.db)

    def test_mid_file_failure_leaves_nothing_behind(self) -> None:
        source = self.migrations(
            [("0001_users.sql", GOOD), ("0002_orders.sql", BROKEN)], journal=False
        )
        with self.assertRaises(MigrationApplyError) as caught:
            apply_plan(plan_source(source, self.history), self.db, self.history)
        error = caught.exception
        self.assertEqual(error.outcome, "not_applied")
        self.assertEqual(error.statement_index, 1)  # INSERTZ is the second statement
        self.assertIn("0002_orders", str(error))
        # first migration survived, the broken one left no trace at all
        self.assertEqual(table_names(self.db), {DEFAULT_HISTORY_TABLE, "users"})
        self.assertEqual([r.name for r in self.history.records()], ["0001_users"])
        self.assertEqual(detect_inconsistencies(self.db, self.history, source.migrations), [])

    def test_report_describes_the_failure(self) -> None:
        source = self.migrations([("0001_orders.sql", BROKEN)], journal=False)
        report = MigrationApplier(self.db, self.history).apply(
            plan_source(source, self.history), raise_on_error=False
        )
        self.assertFalse(report.ok)
        self.assertTrue(report.stopped)
        failed = report.failed
        self.assertEqual(failed.names, ("0001_orders",))
        self.assertEqual(failed.status, "failed")
        self.assertTrue(failed.verified_not_applied)
        self.assertIn("FAIL", report.summary())
        # even CREATE TABLE IF NOT EXISTS _bloodflow_migrations rode in the failed
        # batch, so the whole step — history table included — rolled back
        self.assertEqual(table_names(self.db), set())

    def test_history_row_never_appears_without_its_migration(self) -> None:
        # Same statement list, reversed: the INSERT for history runs first, so a
        # later failure would leave a row without a table if they were separate.
        one = migration("0001_x", "CREATE TABLE x (a INTEGER);")
        statements = (
            self.history.ensure_table_statements()
            + self.history.insert_statements(one)
            + [("CREATE TABLE x (a INTEGER);", ()), ("INSERTZ INTO x VALUES (1);", ())]
        )
        with self.assertRaises(TransactionFailed):
            self.db.exec(statements)
        self.assertEqual(self.history.records(), ())
        self.assertNotIn("x", table_names(self.db))

    def test_in_transaction_guard_after_failure(self) -> None:
        with self.assertRaises(TransactionFailed):
            self.db.exec([("CREATE TABLE t (a INTEGER);", ()), ("BROKENZ;", ())])
        self.assertFalse(self.db.in_transaction())

    def test_transaction_control_statements_are_refused_locally(self) -> None:
        from d1kit import D1KitError

        with self.assertRaises(D1KitError) as caught:
            self.db.exec([("BEGIN;", ())])
        self.assertIn("transaction control", str(caught.exception))


class NonAtomicTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = self.local()
        self.history = MigrationHistory(self.db)

    def test_no_transaction_leaves_partial_state_and_no_history_row(self) -> None:
        source = self.migrations([("0001_partial.sql", NON_ATOMIC)], journal=False)
        plan = plan_source(source, self.history)
        self.assertFalse(plan.steps[0].atomic)
        self.assertIn("no_transaction", [i.code for i in plan.warnings])
        report = MigrationApplier(self.db, self.history).apply(
            plan, raise_on_error=False
        )
        failed = report.failed
        self.assertEqual(failed.status, "failed")
        self.assertFalse(failed.atomic)
        statements = list(plan.steps[0].statements)
        self.assertTrue(statements[failed.failed_index][0].startswith("INSERTZ"))
        # the point of the directive: no rollback, so `first` exists…
        self.assertIn("first", table_names(self.db))
        # …but it is *not* recorded, so detect_inconsistencies must see it
        problems = detect_inconsistencies(self.db, self.history, source.migrations)
        self.assertTrue(any("without a history row" in p for p in problems), problems)

    def test_partial_run_is_not_reported_as_clean(self) -> None:
        source = self.migrations([("0001_partial.sql", NON_ATOMIC)], journal=False)
        plan = plan_source(source, self.history)
        report = MigrationApplier(self.db, self.history).apply(plan, raise_on_error=False)
        self.assertIn("[non-atomic]", report.summary())


class BlockedPlanTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = self.local()
        self.history = MigrationHistory(self.db)

    def test_edited_applied_file_blocks_the_run(self) -> None:
        original = migration("0001_users", "CREATE TABLE users (id INTEGER);")
        self.db.exec(
            self.history.ensure_table_statements() + self.history.insert_statements(original)
        )
        tampered = migration("0001_users", "CREATE TABLE users (id INTEGER, extra TEXT);")
        plan = build_plan([tampered], self.history.records(),
                          history_table=DEFAULT_HISTORY_TABLE,
                          insert_statements={"0001_users": self.history.insert_statements(tampered)})
        self.assertEqual([i.code for i in plan.errors], ["checksum_mismatch"])
        with self.assertRaises(PlanValidationError) as caught:
            apply_plan(plan, self.db, self.history)
        self.assertIn("checksum_mismatch", str(caught.exception))
        self.assertEqual(self.db.all("SELECT name FROM sqlite_master WHERE type='table'"),
                         [{"name": DEFAULT_HISTORY_TABLE}])

    def test_history_row_without_file_blocks_by_default(self) -> None:
        ghost = migration("0009_ghost", "SELECT 1;")
        self.db.exec(
            self.history.ensure_table_statements() + self.history.insert_statements(ghost)
        )
        source = self.migrations([("0001_users.sql", GOOD)], journal=False)
        plan = plan_source(source, self.history)
        self.assertEqual([i.code for i in plan.errors], ["history_drift"])
        with self.assertRaises(PlanValidationError):
            apply_plan(plan, self.db, self.history)
        permissive = plan_source(source, self.history, allow_drift=True)
        self.assertEqual([i.code for i in permissive.errors], [])
        self.assertEqual([i.code for i in permissive.warnings], ["history_drift"])
        self.assertTrue(apply_plan(permissive, self.db, self.history).ok)

    def test_out_of_order_new_file_blocks(self) -> None:
        # 0005 is already applied; someone adds a file numbered 0003 behind it.
        later = migration("0005_later", "CREATE TABLE later (x INTEGER);")
        self.db.exec(
            self.history.ensure_table_statements() + self.history.insert_statements(later)
        )
        source = self.migrations(
            [("0002_early.sql", "CREATE TABLE early (x INTEGER);"),
             ("0005_later.sql", "CREATE TABLE later (x INTEGER);")],
            journal=False,
        )
        plan = plan_source(source, self.history)
        self.assertEqual([i.code for i in plan.errors], ["out_of_order"])
        with self.assertRaises(PlanValidationError):
            apply_plan(plan, self.db, self.history)
        allowed = plan_source(source, self.history, allow_out_of_order=True)
        self.assertEqual(allowed.errors, ())
        apply_plan(allowed, self.db, self.history)
        self.assertIn("early", table_names(self.db))


class VerifyHistoryTest(NoNetworkCase):
    """A database that claims success without writing history must be caught."""

    def test_false_success_raises_atomicity_violation(self) -> None:
        db = self.local()

        class Lying:
            label = "lying"
            transaction_mode = "batch"

            def __init__(self) -> None:
                self.inner = db

            def all(self, sql, params=()):
                return self.inner.all(sql, params)

            def exec(self, statements) -> BatchResult:
                return BatchResult("applied", len(statements))

            def exec_non_atomic(self, statements):
                return self.exec(statements)

        history = MigrationHistory(Lying())
        source = self.migrations([("0001_users.sql", GOOD)], journal=False)
        plan = plan_source(source, history)
        with self.assertRaises(AtomicityViolation):
            MigrationApplier(Lying(), history).apply(plan)

    def test_verify_can_be_disabled(self) -> None:
        db = self.local()

        class Silent:
            label = "silent"

            def all(self, sql, params=()):
                return db.all(sql, params)

            def exec(self, statements):
                return BatchResult("applied", len(statements))

        history = MigrationHistory(Silent())
        plan = plan_source(self.migrations([("0001_u.sql", GOOD)], journal=False), history)
        report = MigrationApplier(Silent(), history, verify_after=False).apply(plan)
        self.assertTrue(report.ok)


class StatementLimitTest(NoNetworkCase):
    def test_oversized_batch_is_blocked(self) -> None:
        db = self.local()
        history = MigrationHistory(db)
        body = "\n".join(f"CREATE TABLE t{i} (x INTEGER);" for i in range(10))
        source = self.migrations([("0001_many.sql", body + "\n-- trailing comment\n")],
                                 journal=False)
        plan = plan_source(source, history, max_statements_per_batch=6)
        self.assertEqual([i.code for i in plan.errors], ["batch_too_large"])
        with self.assertRaises(PlanValidationError):
            apply_plan(plan, db, history)
        self.assertEqual(table_names(db), set())


class NonAtomicStatementGuardTest(NoNetworkCase):
    def test_empty_statement_list_is_a_no_op(self) -> None:
        db = self.local()
        self.assertEqual(db.exec([]).outcome, "applied")
        self.assertEqual(db.exec_non_atomic([]).outcome, "applied")

    def test_statements_type_is_a_pair(self) -> None:
        from d1kit import stmt

        pair: Statement = stmt("SELECT ?", (1,))
        self.assertEqual(pair, ("SELECT ?", (1,)))


if __name__ == "__main__":
    unittest.main()
