"""Expand/contract: retyping through a shadow column instead of in place."""

from __future__ import annotations

import unittest

from .support import PG, SQLITE, col, kinds, literal, plan_dialect, schema, table

import diff
from diff.schema import truncate_identifier
from diff.compare import SHADOW_SUFFIX


def typed(source, target, **kwargs):
    return (
        schema(PG, table("t", [col("id", "integer", nullable=False), col("a", source)], pk=["id"])),
        schema(PG, table("t", [col("id", "integer", nullable=False), col("a", target, **kwargs)], pk=["id"])),
    )


class DirectAlterTest(unittest.TestCase):
    def test_default_plan_rewrites_in_place(self):
        before, after = typed("varchar(255)", "varchar(20)")
        changes = diff.plan(before, after)
        self.assertEqual(kinds(changes), ["alter_column_type"])
        self.assertTrue(changes[0]["destructive"])
        self.assertIn("SET DATA TYPE", changes[0]["sql"])

    def test_sqlite_is_already_copy_first(self):
        before = schema(SQLITE, table("t", [col("id", "integer", nullable=False), col("a", "text")], pk=["id"]))
        after = schema(SQLITE, table("t", [col("id", "integer", nullable=False), col("a", "integer")], pk=["id"]))
        plain = diff.plan(before, after)
        staged = diff.plan(before, after, expand_contract=True)
        self.assertEqual(kinds(plain), kinds(staged), "a rebuild is already expand/contract")
        self.assertIn("rebuild_copy", kinds(staged))


class ExpandContractTest(unittest.TestCase):
    def plan(self, source, target, **kwargs):
        before, after = typed(source, target, **kwargs)
        return diff.plan(before, after, expand_contract=True)

    def test_the_live_column_is_never_recast_in_place(self):
        changes = self.plan("varchar(255)", "varchar(20)")
        self.assertNotIn("alter_column_type", kinds(changes))
        self.assertFalse(any("SET DATA TYPE" in c["sql"] for c in changes))

    def test_the_four_steps_and_their_phases(self):
        changes = self.plan("varchar(255)", "varchar(20)")
        self.assertEqual(kinds(changes), ["add_column", "backfill", "drop_column", "rename_column"])
        self.assertEqual([c["phase"] for c in changes], ["expand", "backfill", "contract", "contract"])
        shadow = f"a{SHADOW_SUFFIX}"
        self.assertIn(f'ADD COLUMN "{shadow}"', changes[0]["sql"])
        self.assertIn(f'CAST("a" AS varchar(20))', changes[1]["sql"])
        self.assertIn(f'DROP COLUMN "a"', changes[2]["sql"])
        self.assertIn(f'RENAME COLUMN "{shadow}" TO "a"', changes[3]["sql"])

    def test_only_the_data_losing_step_is_flagged(self):
        changes = self.plan("varchar(255)", "varchar(20)")
        flags = {c["kind"]: c["destructive"] for c in changes}
        self.assertEqual(flags, {"add_column": False, "backfill": False, "drop_column": True, "rename_column": False})
        self.assertIn("contract:", [c for c in changes if c["kind"] == "drop_column"][0]["reason"])

    def test_the_stage_columns_are_not_added_to_the_target_shape(self):
        changes = self.plan("integer", "bigint")
        self.assertIn("expand:", [c for c in changes if c["kind"] == "add_column"][0]["reason"])
        self.assertIn("backfill:", [c for c in changes if c["kind"] == "backfill"][0]["reason"])

    def test_widening_also_stages_when_asked(self):
        changes = self.plan("varchar(20)", "varchar(255)")
        self.assertEqual(kinds(changes), ["add_column", "backfill", "drop_column", "rename_column"])

    def test_a_cast_uses_the_target_type_not_a_serial(self):
        changes = self.plan("text", "uuid")
        self.assertIn("CAST(\"a\" AS uuid)", [c for c in changes if c["kind"] == "backfill"][0]["sql"])

    def test_not_null_and_default_are_restored_on_the_retyped_column(self):
        changes = self.plan("varchar(255)", "varchar(20)", nullable=False, default=literal("x"))
        emitted = kinds(changes)
        self.assertIn("set_default", emitted)
        self.assertIn("set_not_null", emitted)
        self.assertEqual(emitted[-2:], ["set_default", "set_not_null"])
        self.assertTrue(all(c["phase"] == "contract" for c in changes[-2:]))

    def test_nullable_column_does_not_gain_a_not_null_step(self):
        self.assertNotIn("set_not_null", kinds(self.plan("varchar(255)", "varchar(20)")))

    def test_long_names_stay_inside_the_identifier_limit(self):
        before = schema(PG, table("t", [col("id", "integer", nullable=False),
                                        col("this_one_is_really_quite_long_and_descriptive", "varchar(255)")],
                                  pk=["id"]))
        after = schema(PG, table("t", [col("id", "integer", nullable=False),
                                       col("this_one_is_really_quite_long_and_descriptive", "varchar(20)")],
                                 pk=["id"]))
        changes = diff.plan(before, after, expand_contract=True)
        shadow = [c for c in changes if c["kind"] == "add_column"][0]["sql"].split("ADD COLUMN ")[1].split(" ")[0]
        self.assertLessEqual(len(shadow.strip('"')), 63)
        self.assertEqual(shadow.strip('"'), truncate_identifier("this_one_is_really_quite_long_and_descriptive"
                                                                + SHADOW_SUFFIX))
        self.assertIn(shadow, [c for c in changes if c["kind"] == "rename_column"][0]["sql"])

    def test_a_colliding_stage_name_falls_back_to_the_direct_alter(self):
        shadow = f"a{SHADOW_SUFFIX}"
        before = schema(PG, table("t", [col("id", "integer", nullable=False), col("a", "varchar(255)"),
                                        col(shadow, "text")], pk=["id"]))
        after = schema(PG, table("t", [col("id", "integer", nullable=False), col("a", "varchar(20)"),
                                       col(shadow, "text")], pk=["id"]))
        changes = diff.plan(before, after, expand_contract=True)
        self.assertIn("alter_column_type", kinds(changes))

    def test_a_default_only_change_still_emits_when_staging_is_on(self):
        before = schema(PG, table("t", [col("id", "integer", nullable=False), col("a", "text", default=literal("x"))],
                                  pk=["id"]))
        after = schema(PG, table("t", [col("id", "integer", nullable=False), col("a", "text", default=literal("y"))],
                                 pk=["id"]))
        changes = diff.plan(before, after, expand_contract=True)
        self.assertEqual(kinds(changes), ["set_default"])

    def test_a_nullability_only_change_still_emits_when_staging_is_on(self):
        before = schema(PG, table("t", [col("id", "integer", nullable=False), col("a", "text")], pk=["id"]))
        after = schema(PG, table("t", [col("id", "integer", nullable=False), col("a", "text", nullable=False)],
                                 pk=["id"]))
        changes = diff.plan(before, after, expand_contract=True)
        self.assertEqual(kinds(changes), ["set_not_null"])

    def test_no_statement_is_emitted_twice(self):
        changes = self.plan("varchar(255)", "varchar(20)", nullable=False, default=literal("x"))
        texts = [c["sql"] for c in changes]
        self.assertEqual(len(texts), len(set(texts)), texts)

    def test_the_script_is_runnable_in_order(self):
        script = diff.to_sql(self.plan("varchar(255)", "varchar(20)"))
        self.assertEqual(script.count("--> statement-breakpoint"), 3)
        position = {step: script.index(step) for step in ("ADD COLUMN", "UPDATE", "DROP COLUMN", "RENAME COLUMN")}
        self.assertEqual(list(position), sorted(position, key=position.get))


if __name__ == "__main__":
    unittest.main()
