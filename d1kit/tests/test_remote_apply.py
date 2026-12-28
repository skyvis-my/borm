"""Applying a plan over mock HTTP: one atomic batch per migration step."""

from __future__ import annotations

from d1kit import (
    DEFAULT_HISTORY_TABLE,
    MigrationApplier,
    MigrationHistory,
    PlanValidationError,
    apply_plan,
    plan_source,
)
from d1kit import PlanStep, stmt
from d1kit.testing import migration

from ._support import NoNetworkCase

USERS = "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL);"
SEED = "INSERT INTO users (email) VALUES ('a@example.com');"
BROKEN = "CREATE TABLE orders (id INTEGER);\nINSERTZ INTO orders VALUES (1);"
D1_HOSTILE = "VACUUM;"


class RemoteApplyTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = self.make_server()
        self.db = self.make_remote(self.server)
        self.history = MigrationHistory(self.db, clock=lambda: "2026-01-01T00:00:00+00:00")

    def test_each_step_is_a_single_batch_request(self) -> None:
        source = self.migrations(
            [("0001_users.sql", USERS), ("0002_seed.sql", SEED), ("0003_notes.sql",
             "CREATE TABLE notes (id INTEGER);")],
            journal=False,
        )
        plan = plan_source(source, self.history, for_d1=True)
        self.assertEqual(len(plan.steps), 3)
        before = self.server.batch_calls
        report = apply_plan(plan, self.db, self.history)
        self.assertTrue(report.ok)
        self.assertEqual(self.server.batch_calls - before, 3)
        self.assertEqual([r.name for r in self.history.records()],
                         ["0001_users", "0002_seed", "0003_notes"])
        self.assertEqual(self.server.rows("SELECT email FROM users"),
                         [{"email": "a@example.com"}])

    def test_history_table_is_created_in_the_first_batch(self) -> None:
        source = self.migrations([("0001_users.sql", USERS)], journal=False)
        apply_plan(plan_source(source, self.history, for_d1=True), self.db, self.history)
        self.assertEqual(self.server.batch_calls, 1)
        self.assertIn(DEFAULT_HISTORY_TABLE, self.server.object_names())

    def test_statement_failure_rolls_back_only_that_step(self) -> None:
        source = self.migrations(
            [("0001_users.sql", USERS), ("0002_orders.sql", BROKEN)], journal=False
        )
        with self.assertRaises(Exception) as caught:
            apply_plan(plan_source(source, self.history, for_d1=True), self.db, self.history)
        self.assertIn("0002_orders", str(caught.exception))
        objects = self.server.object_names()
        self.assertIn("users", objects)
        self.assertNotIn("orders", objects)          # rolled back with the batch
        self.assertEqual([r.name for r in self.history.records()], ["0001_users"])

    def test_d1_only_statements_are_blocked_before_any_request(self) -> None:
        source = self.migrations([("0001_vac.sql", D1_HOSTILE)], journal=False)
        plan = plan_source(source, self.history, for_d1=True)
        self.assertEqual([i.code for i in plan.errors], ["unsupported_vacuum"])
        self.assertEqual(self.server.write_calls, 0)
        with self.assertRaises(PlanValidationError):
            apply_plan(plan, self.db, self.history)
        self.assertEqual(self.server.write_calls, 0)

    def test_transaction_control_in_a_file_is_blocked_for_d1(self) -> None:
        source = self.migrations([("0001_tx.sql", "BEGIN;\nSELECT 1;")], journal=False)
        plan = plan_source(source, self.history, for_d1=True)
        self.assertIn("transaction_control", [i.code for i in plan.errors])
        # the same file is only a warning locally, where D1's rule does not apply
        local = plan_source(source, self.history, for_d1=False)
        self.assertNotIn("transaction_control", [i.code for i in local.errors])

    def test_edited_file_is_refused_before_writing(self) -> None:
        applied = migration("0001_users", USERS)
        self.db.exec(self.history.ensure_table_statements() + self.history.insert_statements(applied))
        source = self.migrations([("0001_users.sql", USERS.replace("INTEGER", "INTEGER, x TEXT"))],
                                 journal=False)
        plan = plan_source(source, self.history, for_d1=True)
        self.assertEqual([i.code for i in plan.errors], ["checksum_mismatch"])
        with self.assertRaises(PlanValidationError):
            apply_plan(plan, self.db, self.history)
        self.assertEqual(self.server.batch_calls, 1)  # only the seed insert above

    def test_dry_run_sends_no_writes(self) -> None:
        source = self.migrations([("0001_users.sql", USERS)], journal=False)
        plan = plan_source(source, self.history, for_d1=True)
        report = MigrationApplier(self.db, self.history).apply(plan, dry_run=True)
        self.assertEqual(report.planned_names, ("0001_users",))
        self.assertEqual(self.server.batch_calls, 0)
        self.assertEqual(self.server.query_calls, 0)

    def test_application_owned_history_never_gets_ddl(self) -> None:
        self.server.execute_local(
            "CREATE TABLE _bloodflow_migrations (name TEXT PRIMARY KEY, checksum TEXT NOT NULL,"
            " applied_at TEXT NOT NULL, order_no INTEGER, source TEXT, notes TEXT);"
        )
        history = MigrationHistory(self.db, ownership="application")
        self.assertEqual(history.validate(), [])
        source = self.migrations([("0001_users.sql", USERS)], journal=False)
        plan = plan_source(source, history, for_d1=True)
        self.assertEqual(history.ensure_table_statements(), [])
        self.assertNotIn("CREATE TABLE _bloodflow_migrations",
                         "\n".join(sql for sql, _params in plan.steps[0].statements))
        report = apply_plan(plan, self.db, history)
        self.assertTrue(report.ok)
        self.assertEqual([r.name for r in history.records()], ["0001_users"])
        self.assertEqual(history.records()[0].source, "application")


class RemoteRecoveryTest(NoNetworkCase):
    """The response is lost: d1kit must prove what landed instead of guessing."""

    def setUp(self) -> None:
        super().setUp()
        self.server = self.make_server()
        self.db = self.make_remote(self.server)
        self.history = MigrationHistory(self.db, clock=lambda: "2026-01-01T00:00:00+00:00")

    def apply_one(self, sql: str, *, name: str = "0001_a", **kwargs):
        source = self.migrations([(f"{name}.sql", sql)], journal=False)
        plan = plan_source(source, self.history, for_d1=True)
        return MigrationApplier(self.db, self.history, **kwargs).apply(plan, raise_on_error=False)

    def test_committed_but_lost_response_is_proven_applied(self) -> None:
        self.server.timeout_next(commit=True, only="write")
        report = self.apply_one(USERS)
        self.assertTrue(report.ok)
        step = report.steps[0]
        self.assertTrue(step.applied)
        self.assertTrue(step.reconciled)
        self.assertIn("proves the batch committed", step.notes[0])
        # exactly one write went out: the batch was never replayed
        self.assertEqual(self.server.batch_calls, 1)
        self.assertEqual([r.name for r in self.history.records()], ["0001_a"])
        self.assertIn("users", self.server.object_names())

    def test_replay_happens_once_for_an_idempotent_file(self) -> None:
        self.server.timeout_next(commit=False, only="write")
        report = self.apply_one("-- d1kit: idempotent\n" + USERS)
        step = report.steps[0]
        self.assertTrue(step.applied)
        self.assertTrue(step.replayed)
        self.assertEqual(self.server.batch_calls, 2)
        self.assertEqual([r.name for r in self.history.records()], ["0001_a"])

    def test_non_idempotent_file_stops_for_recovery(self) -> None:
        self.server.timeout_next(commit=False, only="write")
        report = self.apply_one(USERS)
        step = report.steps[0]
        self.assertEqual(step.status, "unknown")
        self.assertTrue(step.reconciled)
        self.assertFalse(step.replayed)
        self.assertEqual(self.server.batch_calls, 1)
        self.assertEqual(self.history.records(), ())
        with self.assertRaises(Exception) as caught:
            report.raise_for_pending_recovery()
        self.assertIn("0001_a", str(caught.exception))
        self.assertIn("inspect", str(caught.exception))

    def test_stopping_raises_recovery_required(self) -> None:
        from d1kit import RecoveryRequiredError

        self.server.timeout_next(commit=False, only="write")
        source = self.migrations([("0001_a.sql", USERS)], journal=False)
        plan = plan_source(source, self.history, for_d1=True)
        with self.assertRaises(RecoveryRequiredError):
            apply_plan(plan, self.db, self.history)

    def test_objects_without_history_row_are_an_atomicity_violation(self) -> None:
        # Write landed, history INSERT did not, and the answer was lost: the worst
        # case.  The applier must refuse to replay over the top of it.
        self.db = _MigrationOnlyDatabase(self.server, self.db)
        history = MigrationHistory(self.db, clock=lambda: "2026-01-01T00:00:00+00:00")
        source = self.migrations([("0001_a.sql", USERS)], journal=False)
        plan = plan_source(source, history, for_d1=True)
        report = MigrationApplier(self.db, history).apply(plan, raise_on_error=False)
        step = report.steps[0]
        self.assertEqual(step.status, "failed")
        self.assertIn("atomicity violation", step.error)
        self.assertIn("users", self.server.object_names())
        self.assertEqual(history.records(), ())

    def test_reconcile_reports_each_state(self) -> None:
        from d1kit import reconcile

        applied = migration("0001_a", USERS)
        self.db.exec(self.history.ensure_table_statements() + self.history.insert_statements(applied))
        pending = migration("0002_b", "CREATE TABLE b (x INTEGER);")
        report = reconcile(self.db, self.history, [applied, pending])
        self.assertEqual(report.committed, ("0001_a",))
        self.assertEqual(report.not_committed, ("0002_b",))
        self.assertEqual(report.inconsistent, ())
        self.assertIn("1 committed", report.summary())

    def test_committed_file_edited_afterwards_is_not_replayed(self) -> None:
        # The row proves the batch landed, but under a different checksum: that is
        # drift, not a success, and replaying it would double-apply the SQL.
        one = migration("0001_a", USERS)
        self.db.exec(self.history.ensure_table_statements() + self.history.insert_statements(one))
        edited = migration("0001_a", USERS.replace("email TEXT", "email TEXT NOT NULL"))
        step = PlanStep(key="0001_a", migrations=(edited,),
                        statements=(stmt(USERS),))
        self.server.timeout_next(commit=False, only="write")
        result = MigrationApplier(self.db, self.history).apply_step(step)
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.reconciled)
        self.assertIn("checksum does not match", result.error)
        self.assertEqual(self.server.batch_calls, 1)


class TransportGuardTest(NoNetworkCase):
    def test_plain_http_is_refused_before_any_send(self) -> None:
        from d1kit import TransportError, UrllibTransport
        from d1kit.http import Request

        transport = UrllibTransport()
        with self.assertRaises(TransportError):
            transport.send(Request("GET", "http://api.cloudflare.com/client/v4"))

    def test_https_attempt_hits_the_socket_block(self) -> None:
        from d1kit import UrllibTransport
        from d1kit.http import Request

        transport = UrllibTransport()
        with self.assertRaises(AssertionError) as caught:
            transport.send(Request("GET", "https://api.cloudflare.com/client/v4", timeout=0.1))
        self.assertIn("real network call", str(caught.exception))


class _MigrationOnlyDatabase:
    """Runs the migration SQL and throws away the history INSERT, then loses the answer."""

    label = "d1:migration-only"

    def __init__(self, server, inner) -> None:
        self.server = server
        self.inner = inner

    def all(self, sql, params=()):
        return self.inner.all(sql, params)

    def exec(self, statements):
        from d1kit import IndeterminateError, OutcomeUnknown
        from d1kit.database import BatchResult, assert_no_transaction_control

        assert_no_transaction_control(statements)
        kept = [entry for entry in statements if DEFAULT_HISTORY_TABLE not in entry[0]]
        error = self.server.apply_statements(kept)
        if error is not None:
            from d1kit import TransactionFailed

            raise TransactionFailed(BatchResult("not_applied", len(statements),
                                                failed_index=error[0], error=error[1]))
        raise OutcomeUnknown(
            BatchResult("unknown", len(statements), error="connection reset after commit")
        )

    def exec_non_atomic(self, statements):
        return self.exec(statements)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
