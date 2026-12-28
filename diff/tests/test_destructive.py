"""The ``destructive`` flag: what may cost data or an enforced guarantee."""

from __future__ import annotations

import unittest

from .support import PG, SQLITE, col, empty, kinds, literal, plan_dialect, schema, table

import diff

LOST = ("lost", "deleted", "no longer", "removing", "removed", "truncates", "cannot be carried", "dropped", "stop")


def with_pk(*columns, **kwargs):
    return table("t", [col("id", "integer", nullable=False), *columns], pk=["id"], **kwargs)


class FlagMatrixTest(unittest.TestCase):
    """Each scenario maps to exactly one expected flag."""

    def setUp(self):
        self.parent = table("p", [col("id", "integer", nullable=False)], pk=["id"])
        self.child_plain = table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"])
        self.fk = [{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}]

    def check(self, dialect, before, after, kind, expected, **kwargs):
        changes = plan_dialect(dialect, before, after, **kwargs)
        matched = [c for c in changes if c["kind"] == kind]
        self.assertTrue(matched, f"no {kind} in {kinds(changes)}")
        for change in matched:
            self.assertIs(change["destructive"], expected, f"{kind}: {change['reason']}")
        return matched

    def test_additive_work_is_never_destructive(self):
        cases = [
            (PG, [], [with_pk(col("a", "text"))], "create_table"),
            (PG, [with_pk()], [with_pk(col("a", "text"))], "add_column"),
            (PG, [with_pk()], [with_pk(col("a", "text", nullable=False, default=literal("x")))], "add_column"),
            (PG, [with_pk(col("a", "text", nullable=False))], [with_pk(col("a", "text"))], "drop_not_null"),
            (PG, [with_pk(col("a", "text"))], [with_pk(col("a", "text", default=literal(1)))], "set_default"),
            (PG, [with_pk(col("a", "text", default=literal(1)))], [with_pk(col("a", "text"))], "drop_default"),
            (PG, [with_pk(col("a", "varchar(50)"))], [with_pk(col("a", "varchar(255)"))], "alter_column_type"),
            (PG, [self.parent, self.child_plain], [self.parent, table("c", [col("id", "integer", nullable=False),
                                                                            col("p_id", "integer")], pk=["id"], fk=self.fk)],
             "add_foreign_key"),
            (PG, [with_pk(col("a", "text"))], [with_pk(col("a", "text"), ix=[{"name": "ix_a", "columns": ["a"]}])],
             "create_index"),
            (PG, [with_pk(col("a", "text"), ix=[{"name": "ix_a", "columns": ["a"]}])], [with_pk(col("a", "text"))],
             "drop_index"),
        ]
        for dialect, before, after, kind in cases:
            with self.subTest(kind=kind, dialect=dialect):
                self.check(dialect, before, after, kind, False)

    def test_removing_an_enforced_guarantee_is_destructive(self):
        cases = [
            (PG, [with_pk(col("a", "text"))], [with_pk()], "drop_column"),
            (PG, [with_pk(col("a", "varchar(255)"))], [with_pk(col("a", "varchar(50)"))], "alter_column_type"),
            (PG, [with_pk(col("a", "text"))], [with_pk(col("a", "uuid"))], "alter_column_type"),
            (PG, [with_pk()], [], "drop_table"),
            (PG, [with_pk(col("a", "integer", nullable=False))], [with_pk(col("a", "text"))], "alter_column_type"),
            (PG, [with_pk(col("a", "text"), ix=[{"name": "uq_a", "columns": ["a"], "unique": True}])],
                 [with_pk()], "drop_index"),
        ]
        for dialect, before, after, kind in cases:
            with self.subTest(kind=kind):
                self.check(dialect, before, after, kind, True)

    def test_not_null_enforcement_warns_but_keeps_data(self):
        self.check(PG, [with_pk(col("a", "text"))], [with_pk(col("a", "text", nullable=False))],
                   "set_not_null", False)

    def test_primary_key_removal(self):
        self.check(PG, [with_pk()], [table("t", [col("id", "integer", nullable=False)])], "drop_primary_key", True)

    def test_foreign_key_removal(self):
        self.check(PG, [self.parent, table("c", [col("id", "integer", nullable=False), col("p_id", "integer")],
                                           pk=["id"], fk=self.fk)],
                   [self.parent, self.child_plain], "drop_foreign_key", True)

    def test_identity_removal(self):
        self.check(PG, [with_pk(col("n", "integer", nullable=False, auto=True))],
                   [with_pk(col("n", "bigint", nullable=False))], "drop_identity", True)
        self.check(PG, [with_pk(col("n", "bigint", nullable=False))],
                   [with_pk(col("n", "integer", nullable=False, auto=True))], "create_identity", False)

    def test_dropping_a_table_is_flagged_in_sqlite_too(self):
        self.check(SQLITE, [self.parent, self.child_plain], [self.parent], "drop_table", True)

    def test_unique_index_added_is_not_destructive_but_warns(self):
        matched = self.check(
            PG, [with_pk(col("a", "text"))],
            [with_pk(col("a", "text"), ix=[{"name": "uq_a", "columns": ["a"], "unique": True}])],
            "create_index", False)
        self.assertIn("duplicate values", matched[0]["reason"])


class RebuildGroupTest(unittest.TestCase):
    def base(self, *columns, **kwargs):
        return [table("t", [col("id", "integer", nullable=False), *columns], pk=["id"], **kwargs)]

    def test_structure_only_rebuild_is_not_destructive(self):
        changes = plan_dialect(SQLITE, self.base(col("a", "text", nullable=False)), self.base(col("a", "text")))
        self.assertIn("rebuild_create", kinds(changes))
        self.assertFalse(any(c["destructive"] for c in changes))

    def test_rebuild_that_drops_a_column_flags_the_whole_group(self):
        changes = plan_dialect(SQLITE, self.base(col("a", "text"), col("b", "text")), self.base(col("a", "text")),
                               min_sqlite_version=(3, 20))
        self.assertIn("rebuild_create", kinds(changes))
        group = [c for c in changes if str(c["kind"]).startswith("rebuild_")]
        self.assertTrue(group)
        self.assertTrue(all(c["destructive"] for c in group))
        self.assertIn("cannot be carried over", " ".join(c["reason"] for c in group))

    def test_rebuild_that_renames_a_column_keeps_the_data(self):
        changes = diff.plan(
            schema(SQLITE, *self.base(col("a", "text"))),
            schema(SQLITE, *self.base(col("b", "text"))),
            renames={"columns": {"t": {"a": "b"}}},
            min_sqlite_version=(3, 20),
        )
        self.assertIn("rebuild_copy", kinds(changes))
        self.assertFalse(any(c["destructive"] for c in changes))

    def test_native_drop_column_stays_a_single_destructive_statement(self):
        changes = plan_dialect(SQLITE, self.base(col("a", "text")), self.base())
        self.assertEqual(kinds(changes), ["drop_column"])
        self.assertTrue(changes[0]["destructive"])


class FlagQualityTest(unittest.TestCase):
    def test_every_destructive_reason_names_the_loss(self):
        plans = [
            diff.plan(
                schema(PG, table("user", [col("id", "integer", nullable=False), col("mail", "varchar(255)"),
                                          col("gone", "text")], pk=["id"],
                                 ix=[{"name": "uq_mail", "columns": ["mail"], "unique": True}])),
                schema(PG, table("user", [col("id", "integer", nullable=False), col("mail", "varchar(20)")],
                                 pk=["id"])),
            ),
            diff.plan(
                schema(SQLITE, table("p", [col("id", "integer", nullable=False)], pk=["id"]),
                       table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"],
                             fk=[{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}])),
                empty(SQLITE),
            ),
            diff.plan(
                schema(SQLITE, table("x", [col("a", "text", nullable=False), col("b", "text")], pk=["a"])),
                schema(SQLITE, table("x", [col("a", "text", nullable=False)], pk=["a"])),
                min_sqlite_version=(3, 20),
            ),
        ]
        flagged = [c for plan in plans for c in plan if c["destructive"]]
        self.assertGreater(len(flagged), 4)
        for change in flagged:
            reason = change["reason"].lower()
            self.assertTrue(any(word in reason for word in LOST), change["reason"])

    def test_summary_agrees_with_the_flags(self):
        before = schema(PG, table("t", [col("id", "integer", nullable=False), col("a", "text")], pk=["id"]))
        after = schema(PG, table("t", [col("id", "integer", nullable=False), col("a", "varchar(20)"),
                                       col("b", "text")], pk=["id"]))
        plan = diff.plan(before, after)
        summary = diff.summary(plan)
        self.assertEqual(summary["destructive"], sum(1 for c in plan if c["destructive"]))
        self.assertEqual(len(summary["destructive_statements"]), summary["destructive"])
        self.assertEqual(summary["statements"], len(plan))
        self.assertEqual(sum(summary["by_phase"].values()), len(plan))
        self.assertEqual(sum(summary["by_kind"].values()), len(plan))

    def test_safe_statements_run_before_the_ones_that_can_lose_data(self):
        before = schema(SQLITE, table("t", [col("id", "integer", nullable=False), col("a", "text")], pk=["id"]),
                        table("other", [col("id", "integer", nullable=False)], pk=["id"]))
        after = schema(SQLITE, table("t", [col("id", "integer", nullable=False), col("b", "text")], pk=["id"]))
        plan = diff.plan(before, after)
        order = {phase: i for i, phase in enumerate(diff.PHASES)}
        phases = [c["phase"] for c in plan]
        self.assertEqual(phases, sorted(phases, key=order.get))
        risky = [i for i, c in enumerate(plan) if c["destructive"]]
        safe = [i for i, c in enumerate(plan) if not c["destructive"] and c["kind"] != "pragma"]
        self.assertTrue(risky and safe)
        self.assertTrue(all(plan[i]["phase"] in ("contract", "post") for i in risky), plan)
        self.assertLess(min(safe), min(risky), "create the replacement before dropping the old table")


if __name__ == "__main__":
    unittest.main()
