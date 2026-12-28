"""Foreign-key dependency ordering: parents first, children dropped first, loops deferred."""

from __future__ import annotations

import unittest

from .support import PG, SQLITE, col, kinds, plan_dialect, schema, table

import diff
from diff.dependency import find_cycles, order_creations, order_drops
from diff.schema import parse_schema


def loaded(dialect, *tables):
    return parse_schema(schema(dialect, *tables))


def parent(name):
    return table(name, [col("id", "integer", nullable=False)], pk=["id"])


def child(name, ref, column_name=None):
    return table(
        name,
        [col("id", "integer", nullable=False), col(column_name or f"{ref}_id", "integer")],
        pk=["id"],
        fk=[{"columns": [column_name or f"{ref}_id"], "references": {"table": ref, "columns": ["id"]}}],
    )


class OrderCreationsTest(unittest.TestCase):
    def test_parents_come_first_even_when_declared_last(self):
        schema_doc = loaded(PG, child("c", "m"), parent("m"), parent("p"))
        ordered, deferred = order_creations(schema_doc, list(reversed(schema_doc.tables)))
        self.assertEqual([t.name for t in ordered], ["p", "m", "c"])
        self.assertEqual(deferred, [])

    def test_output_is_stable_for_independent_tables(self):
        schema_doc = loaded(PG, parent("zeta"), parent("alpha"), parent("mid"))
        ordered, _ = order_creations(schema_doc, list(schema_doc.tables))
        self.assertEqual([t.name for t in ordered], ["zeta", "alpha", "mid"])

    def test_a_loop_defers_the_constraints_that_close_it(self):
        schema_doc = loaded(PG,
                            child("a", "b", "b_id"),
                            table("b", [col("id", "integer", nullable=False), col("a_id", "integer")], pk=["id"],
                                  fk=[{"columns": ["a_id"], "references": {"table": "a", "columns": ["id"]}}]))
        ordered, deferred = order_creations(schema_doc, list(schema_doc.tables))
        self.assertEqual([t.name for t in ordered], ["a", "b"])
        self.assertEqual([(t.name, fk.ref_table) for t, fk in deferred], [("a", "b")])

    def test_self_reference_is_not_a_loop(self):
        schema_doc = loaded(PG,
                            table("node", [col("id", "integer", nullable=False), col("parent_id", "integer")],
                                  pk=["id"],
                                  fk=[{"columns": ["parent_id"], "references": {"table": "node", "columns": ["id"]}}]))
        _, deferred = order_creations(schema_doc, list(schema_doc.tables))
        self.assertEqual(deferred, [])

    def test_only_the_tables_being_created_are_reordered(self):
        schema_doc = loaded(PG, parent("p"), child("c", "p"), child("d", "p"))
        ordered, deferred = order_creations(schema_doc, [schema_doc.table("d"), schema_doc.table("c")])
        self.assertEqual([t.name for t in ordered], ["d", "c"])
        self.assertEqual(deferred, [])


class OrderDropsTest(unittest.TestCase):
    def test_children_go_before_parents(self):
        schema_doc = loaded(PG, parent("p"),
                            table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"],
                                  fk=[{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}]),
                            table("g", [col("id", "integer", nullable=False), col("c_id", "integer")], pk=["id"],
                                  fk=[{"columns": ["c_id"], "references": {"table": "c", "columns": ["id"]}}]))
        self.assertEqual(order_drops(schema_doc, ["p", "c", "g"]), ["g", "c", "p"])

    def test_independently_dropped_tables_are_all_returned(self):
        schema_doc = loaded(PG, parent("a"), parent("b"))
        self.assertEqual(sorted(order_drops(schema_doc, ["b", "a"])), ["a", "b"])

    def test_the_parent_is_last_whatever_the_input_order(self):
        schema_doc = loaded(PG, parent("p"),
                            table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"],
                                  fk=[{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}]))
        self.assertEqual(order_drops(schema_doc, ["c", "p"]), ["c", "p"])
        self.assertEqual(order_drops(schema_doc, ["p", "c"]), ["c", "p"])

    def test_a_loop_still_returns_every_name(self):
        schema_doc = loaded(PG,
                            child("a", "b", "b_id"),
                            table("b", [col("id", "integer", nullable=False), col("a_id", "integer")], pk=["id"],
                                  fk=[{"columns": ["a_id"], "references": {"table": "a", "columns": ["id"]}}]))
        self.assertEqual(sorted(order_drops(schema_doc, ["a", "b"])), ["a", "b"])


class FindCyclesTest(unittest.TestCase):
    def test_no_cycles_in_a_tree(self):
        schema_doc = loaded(PG, parent("p"), child("c", "p"))
        self.assertEqual(find_cycles(schema_doc), [])

    def test_two_table_loop(self):
        schema_doc = loaded(PG,
                            child("a", "b", "b_id"),
                            table("b", [col("id", "integer", nullable=False), col("a_id", "integer")], pk=["id"],
                                  fk=[{"columns": ["a_id"], "references": {"table": "a", "columns": ["id"]}}]))
        self.assertEqual(find_cycles(schema_doc), [["a", "b"]])


class PlanOrderingTest(unittest.TestCase):
    def test_postgres_defers_the_closing_key_to_the_post_phase(self):
        after = [child("a", "b", "b_id"),
                 table("b", [col("id", "integer", nullable=False), col("a_id", "integer")], pk=["id"],
                       fk=[{"columns": ["a_id"], "references": {"table": "a", "columns": ["id"]}}])]
        changes = plan_dialect(PG, [], after)
        emitted = kinds(changes)
        self.assertEqual(emitted, ["create_table", "create_table", "add_foreign_key"])
        self.assertEqual([c["phase"] for c in changes], ["expand", "expand", "post"])
        self.assertIn('FOREIGN KEY ("b_id") REFERENCES "b"', changes[-1]["sql"])
        self.assertIn("dependency loop", changes[-1]["reason"])

    def test_parents_are_created_before_children(self):
        after = [child("d", "c"), child("c", "p"), parent("p")]
        for dialect in (PG, SQLITE):
            created = [c["table"] for c in plan_dialect(dialect, [], after) if c["kind"] == "create_table"]
            self.assertEqual(created, ["p", "c", "d"])

    def test_a_deferred_key_runs_after_every_create_table(self):
        after = [child("a", "b", "b_id"),
                 table("b", [col("id", "integer", nullable=False), col("a_id", "integer")], pk=["id"],
                       fk=[{"columns": ["a_id"], "references": {"table": "a", "columns": ["id"]}}])]
        changes = plan_dialect(PG, [], after)
        alters = [i for i, c in enumerate(changes) if c["kind"] == "add_foreign_key"]
        creates = [i for i, c in enumerate(changes) if c["kind"] == "create_table"]
        self.assertTrue(alters and creates)
        self.assertTrue(all(i > max(creates) for i in alters), changes)

    def test_phases_never_run_backwards(self):
        order = {phase: i for i, phase in enumerate(diff.PHASES)}
        after = [child("d", "c"), child("c", "p"), parent("p"),
                 table("loop", [col("id", "integer", nullable=False), col("loop_id", "integer")], pk=["id"],
                       fk=[{"columns": ["loop_id"], "references": {"table": "loop", "columns": ["id"]}}])]
        for dialect in (PG, SQLITE):
            phases = [c["phase"] for c in plan_dialect(dialect, [], after)]
            self.assertEqual(phases, sorted(phases, key=order.get))

    def test_sqlite_inlines_every_key_because_it_deferres_target_checks(self):
        after = [child("a", "b", "b_id"),
                 table("b", [col("id", "integer", nullable=False), col("a_id", "integer")], pk=["id"],
                       fk=[{"columns": ["a_id"], "references": {"table": "a", "columns": ["id"]}}])]
        changes = plan_dialect(SQLITE, [], after)
        self.assertEqual(kinds(changes), ["create_table", "create_table"])
        self.assertIn("FOREIGN KEY", changes[0]["sql"])

    def test_key_added_to_an_existing_table_is_altered_after_creation(self):
        before = [parent("p"), table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"])]
        after = [parent("p"), child("c", "p", "p_id")]
        changes = plan_dialect(PG, before, after)
        self.assertEqual(kinds(changes), ["add_foreign_key"])
        self.assertEqual(changes[0]["phase"], "post")

    def test_new_table_referencing_an_existing_table_inlines_the_key(self):
        before = [parent("p")]
        after = [parent("p"), child("c", "p")]
        changes = plan_dialect(PG, before, after)
        self.assertEqual(kinds(changes), ["create_table"])
        self.assertIn('REFERENCES "p" ("id")', changes[0]["sql"])

    def test_a_table_created_after_a_rename_can_reference_the_new_name(self):
        before = [parent("user")]
        after = [parent("account"),
                 table("token", [col("id", "integer", nullable=False), col("account_id", "integer")], pk=["id"],
                       fk=[{"columns": ["account_id"], "references": {"table": "account", "columns": ["id"]}}])]
        changes = plan_dialect(PG, before, after, renames={"tables": {"user": "account"}})
        self.assertEqual(kinds(changes), ["rename_table", "create_table", "rename_constraint"])
        self.assertIn('REFERENCES "account"', changes[1]["sql"])


if __name__ == "__main__":
    unittest.main()
