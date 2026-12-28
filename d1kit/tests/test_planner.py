"""Planner unit tests: the decisions made before anything is written."""

from __future__ import annotations

from d1kit import (
    DEFAULT_HISTORY_TABLE,
    HistoryRecord,
    MigrationApplier,
    MigrationHistory,
    MigrationPlan,
    PlanValidationError,
    SqliteDatabase,
    build_plan,
    describe_plan,
    migrations_from_strings,
    plan_source,
    stmt,
    table_names,
)
from d1kit.testing import migration

from ._support import NoNetworkCase

A = "CREATE TABLE a (x INTEGER);"
B = "CREATE TABLE b (x INTEGER);"


def record_for(mig: object, *, checksum: str | None = None) -> HistoryRecord:
    return HistoryRecord(
        name=mig.name,  # type: ignore[attr-defined]
        checksum=checksum or mig.checksum,  # type: ignore[attr-defined]
        applied_at="2026-01-01T00:00:00+00:00",
        order_no=mig.order_no,  # type: ignore[attr-defined]
    )


class EmptyHistoryTest(NoNetworkCase):
    def test_every_file_becomes_a_step(self) -> None:
        one, two = migrations_from_strings([("0001_a", A), ("0002_b", B)])
        plan = build_plan([one, two], [])
        self.assertEqual([step.key for step in plan.steps], ["0001_a", "0002_b"])
        self.assertEqual(plan.pending_names, ("0001_a", "0002_b"))
        self.assertEqual(plan.stats["files"], 2)
        self.assertEqual(plan.stats["pending"], 2)
        self.assertEqual(plan.errors, ())
        self.assertEqual(plan.statement_count(), 2)

    def test_all_applied_is_empty(self) -> None:
        one, two = migrations_from_strings([("0001_a", A), ("0002_b", B)])
        plan = build_plan([one, two], [record_for(one), record_for(two)])
        self.assertTrue(plan.is_empty)
        self.assertEqual(plan.pending_names, ())
        self.assertEqual(len(plan.applied), 2)
        self.assertIn("nothing to apply", describe_plan(plan))

    def test_history_inserts_ride_in_the_same_step(self) -> None:
        one = migration("0001_a", A)
        inserts = {"0001_a": [stmt("INSERT INTO hist (name) VALUES (?)", ("0001_a",))]}
        plan = build_plan([one], [], insert_statements=inserts)
        self.assertEqual(
            plan.steps[0].statements,
            (stmt(A.rstrip(";")),) + tuple(inserts["0001_a"]),
        )

    def test_baseline_is_carried_by_the_first_step(self) -> None:
        one, two = migrations_from_strings([("0001_a", A), ("0002_b", B)])
        plan = build_plan([one, two], [], ensure_statements=[stmt("CREATE TABLE hist (n TEXT);")])
        self.assertIn("CREATE TABLE hist", plan.steps[0].statements[0][0])
        self.assertEqual(len(plan.steps[1].statements), 1)


class IssueTest(NoNetworkCase):
    def test_checksum_mismatch_is_an_error_and_skips_the_step(self) -> None:
        one = migration("0001_a", A)
        edited = migration("0001_a", A.replace("x INTEGER", "x TEXT"))
        plan = build_plan([edited], [record_for(one)])
        self.assertEqual([i.code for i in plan.errors], ["checksum_mismatch"])
        self.assertTrue(plan.is_empty)
        self.assertIn("edited after", plan.errors[0].message)

    def test_blank_history_checksum_is_tolerated(self) -> None:
        one = migration("0001_a", A)
        plan = build_plan([one], [record_for(one, checksum="")])
        self.assertEqual(plan.errors, ())
        self.assertTrue(plan.is_empty)

    def test_out_of_order_new_file_behind_an_applied_one(self) -> None:
        early = migration("0002_early", A)
        later = migration("0009_later", B)
        plan = build_plan([early, later], [record_for(later)])
        self.assertEqual([i.code for i in plan.errors], ["out_of_order"])
        self.assertTrue(plan.is_empty, "the too-early file is not scheduled")
        allowed = build_plan([early, later], [record_for(later)], allow_out_of_order=True)
        self.assertEqual(allowed.errors, ())
        self.assertEqual([step.key for step in allowed.steps], ["0002_early"])

    def test_drift_between_files_and_history(self) -> None:
        ghost = migration("0009_ghost", "SELECT 1;")
        plan = build_plan([migration("0001_a", A)], [record_for(ghost)])
        self.assertEqual([i.code for i in plan.errors], ["history_drift"])
        permissive = build_plan([migration("0001_a", A)], [record_for(ghost)], allow_drift=True)
        self.assertEqual([i.severity for i in permissive.issues], ["warning"])

    def test_record_without_a_matching_file_is_drift(self) -> None:
        orphan = HistoryRecord(name="gone", checksum="abc", applied_at="2026-01-01")
        plan = build_plan([], [orphan])
        self.assertEqual([i.code for i in plan.errors], ["history_drift"])

    def test_batch_too_large(self) -> None:
        body = "\n".join(f"CREATE TABLE t{i} (x INTEGER);" for i in range(8))
        one = migration("0001_many", body)
        plan = build_plan([one], [], max_statements_per_batch=5)
        self.assertEqual([i.code for i in plan.errors], ["batch_too_large"])
        self.assertEqual(len(plan.steps), 1, "the step is still built so the operator can see it")

    def test_d1_lint_runs_only_when_asked(self) -> None:
        one = migration("0001_v", "VACUUM;")
        self.assertEqual(build_plan([one], []).errors, ())
        self.assertEqual([i.code for i in build_plan([one], [], for_d1=True).errors],
                         ["unsupported_vacuum"])

    def test_statement_size_is_checked_against_d1_limit(self) -> None:
        one = migration("0001_big", f"SELECT '{'x' * 200}';")
        plan = build_plan([one], [], for_d1=True, max_statement_bytes=100)
        self.assertEqual([i.code for i in plan.errors], ["statement_too_large"])

    def test_no_transaction_warning(self) -> None:
        one = migration("0001_a", "-- d1kit: no-transaction\nALTER TABLE a DROP COLUMN x;")
        plan = build_plan([one], [])
        self.assertFalse(plan.steps[0].atomic)
        self.assertEqual([i.code for i in plan.warnings], ["no_transaction"])

    def test_issue_str(self) -> None:
        one = migration("0001_a", A)
        plan = build_plan([one], [record_for(migration("0001_a", "SELECT 9;"))])
        self.assertIn("checksum_mismatch", str(plan.errors[0]))


class GroupTest(NoNetworkCase):
    def test_consecutive_group_members_share_one_step(self) -> None:
        one = migration("0001_a", "-- d1kit: group=g\n" + A)
        two = migration("0002_b", "-- d1kit: group=g\n" + B)
        three = migration("0003_c", "CREATE TABLE c (x INTEGER);")
        plan = build_plan([one, two, three], [])
        self.assertEqual([step.key for step in plan.steps], ["g", "0003_c"])
        self.assertEqual(plan.steps[0].names, ("0001_a", "0002_b"))
        self.assertEqual(plan.steps[0].sql_statements, 2)

    def test_non_adjacent_same_group_stays_split(self) -> None:
        one = migration("0001_a", "-- d1kit: group=g\n" + A)
        two = migration("0002_b", B)
        three = migration("0003_c", "-- d1kit: group=g\nCREATE TABLE c (x INTEGER);")
        plan = build_plan([one, two, three], [])
        self.assertEqual([step.key for step in plan.steps], ["g", "0002_b", "g"])

    def test_group_failure_atomicity_is_preserved(self) -> None:
        db = SqliteDatabase(self.tmp / "group.sqlite")
        self.addCleanup(db.close)
        history = MigrationHistory(db)
        one = migration("0001_a", "-- d1kit: group=g\n" + A)
        two = migration("0002_b", "-- d1kit: group=g\nINSERTZ INTO nope VALUES (1);")
        plan = build_plan([one, two], [], insert_statements={
            "0001_a": history.insert_statements(one),
            "0002_b": history.insert_statements(two),
        }, ensure_statements=history.ensure_table_statements())
        self.assertEqual(len(plan.steps), 1)
        report = MigrationApplier(db, history).apply(plan, raise_on_error=False)
        self.assertEqual(report.steps[0].status, "failed")
        self.assertEqual(history.records(), ())
        self.assertEqual(table_names(db), set())


class DescribeTest(NoNetworkCase):
    def test_describe_mentions_table_and_counts(self) -> None:
        one = migration("0001_a", A)
        plan = build_plan([one], [], history_table=DEFAULT_HISTORY_TABLE)
        text = describe_plan(plan)
        self.assertIn(DEFAULT_HISTORY_TABLE, text)
        self.assertIn("pending: 1", text)
        self.assertIn("atomic", text)
        self.assertIsInstance(plan, MigrationPlan)


class DuckTypedHistoryTest(NoNetworkCase):
    class Plain:
        table_name = "app_history"
        ownership = "application"

        def __init__(self, records) -> None:
            self._records = tuple(records)

        def records(self):
            return self._records

    def test_history_without_statement_builders_still_plans(self) -> None:
        one = migration("0001_a", A)
        source = self.migrations([("0001_a.sql", A)], journal=False)
        plan = plan_source(source, self.Plain([]))
        self.assertEqual(plan.history_table, "app_history")
        self.assertEqual(len(plan.steps), 1)
        self.assertEqual(len(plan.steps[0].statements), 1, "no history INSERT is invented")

    def test_journal_problem_raises_before_planning(self) -> None:
        source = self.migrations([("0001_a.sql", A), ("0002_b.sql", B)],
                                 journal_entries=[{"idx": 0, "tag": "0001_a", "when": 1}])
        with self.assertRaises(PlanValidationError):
            plan_source(source, self.Plain([]))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
