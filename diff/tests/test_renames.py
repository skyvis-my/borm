"""Rename disambiguation: explicit declarations, scoring, and what may be applied alone."""

from __future__ import annotations

import unittest

from .support import PG, SQLITE, col, kinds, plan_dialect, schema, sql_of, table

import diff
from diff.rename import AMBIGUITY_MARGIN, RECOMMEND_THRESHOLD, RenameError, RenameMap, auto_rename_map, normalize_renames
from diff.schema import SchemaError, parse_schema


def doc(dialect, *tables):
    return parse_schema(schema(dialect, *tables))


class ExplicitSpecTest(unittest.TestCase):
    def test_object_form(self):
        b = doc(SQLITE, table("user", [col("id", "integer", nullable=False), col("mail", "text")], pk=["id"]))
        a = doc(SQLITE, table("account", [col("id", "integer", nullable=False), col("email", "text")], pk=["id"]))
        ren = normalize_renames({"tables": {"user": "account"}, "columns": {"user": {"mail": "email"}}}, b, a)
        self.assertEqual(ren.table_target("user"), "account")
        self.assertEqual(ren.column_target("user", "mail"), "email")
        self.assertEqual(ren.for_table("user", "account"), {"mail": "email"},
                         "a column rename answers to either spelling of its table")

    def test_entry_list_form(self):
        before = table("user", [col("id", "integer", nullable=False), col("mail", "text")], pk=["id"])
        after = table("account", [col("id", "integer", nullable=False), col("email", "text")], pk=["id"])
        b, a = doc(PG, before), doc(PG, after)
        ren = normalize_renames(
            [{"kind": "table", "from": "user", "to": "account"},
             {"kind": "column", "table": "account", "old": "mail", "new": "email"}],
            b, a,
        )
        self.assertEqual(ren.tables, {"user": "account"})
        self.assertEqual(ren.for_table("user", "account"), {"mail": "email"})
        applied = diff.plan(schema(PG, before), schema(PG, after), renames=ren)
        self.assertEqual(sorted(kinds(applied)), ["rename_column", "rename_constraint", "rename_table"])
        self.assertFalse(any(c["destructive"] for c in applied))

    def test_explicit_map_passes_through(self):
        b = doc(PG, table("user", [col("id", "integer", nullable=False)], pk=["id"]))
        a = doc(PG, table("account", [col("id", "integer", nullable=False)], pk=["id"]))
        ren = normalize_renames(RenameMap(tables={"user": "account"}), b, a)
        self.assertEqual(ren.tables, {"user": "account"})

    def test_names_are_case_insensitive(self):
        b = doc(PG, table("User", [col("ID", "integer", nullable=False)], pk=["ID"]))
        a = doc(PG, table("Account", [col("ID", "integer", nullable=False)], pk=["ID"]))
        ren = normalize_renames({"tables": {"USER": "account"}}, b, a)
        self.assertEqual(ren.table_target("User"), "account")

    def test_unknown_table_is_rejected(self):
        b = doc(PG, table("user", [col("id")]))
        a = doc(PG, table("account", [col("id")]))
        with self.assertRaises(RenameError):
            normalize_renames({"tables": {"ghost": "account"}}, b, a)

    def test_target_missing_from_after_is_rejected(self):
        b = doc(PG, table("user", [col("id")]))
        a = doc(PG, table("account", [col("id")]))
        with self.assertRaises(RenameError):
            normalize_renames({"tables": {"user": "never"}}, b, a)

    def test_rename_onto_a_live_table_is_rejected(self):
        b = doc(PG, table("user", [col("id")]), table("account", [col("id")]))
        a = doc(PG, table("account", [col("id")]))
        with self.assertRaises(RenameError):
            normalize_renames({"tables": {"user": "account"}}, b, a)

    def test_two_tables_cannot_share_a_target(self):
        b = doc(PG, table("a", [col("id")]), table("b", [col("id")]))
        a = doc(PG, table("c", [col("id")]))
        with self.assertRaises(RenameError):
            normalize_renames({"tables": {"a": "c", "b": "c"}}, b, a)

    def test_swap_needs_both_directions(self):
        b = doc(PG, table("a", [col("id")]), table("b", [col("id")]))
        a = doc(PG, table("a", [col("id")]), table("b", [col("id")]))
        with self.assertRaises(RenameError):
            normalize_renames({"tables": {"a": "b"}}, b, a)

    def test_unknown_column_is_rejected(self):
        b = doc(PG, table("t", [col("a"), col("b")]))
        a = doc(PG, table("t", [col("a"), col("b")]))
        with self.assertRaises(RenameError):
            normalize_renames({"columns": {"t": {"ghost": "b"}}}, b, a)
        with self.assertRaises(RenameError):
            normalize_renames({"columns": {"t": {"a": "ghost"}}}, b, a)
        with self.assertRaises(RenameError):
            normalize_renames({"columns": {"ghost": {"a": "b"}}}, b, a)

    def test_bad_shapes_are_rejected(self):
        b = doc(PG, table("t", [col("a")]))
        a = doc(PG, table("t", [col("a"), col("b")]))
        for bad in ({"bogus": 1}, ["not a mapping"], {"tables": {"a": 5}}, {"columns": {"t": "x"}}, 7, "manual"):
            with self.assertRaises((RenameError, SchemaError)):
                normalize_renames(bad, b, a)

    def test_injection_shaped_rename_is_rejected(self):
        b = doc(PG, table("t", [col("a")]))
        a = doc(PG, table("t", [col("b")]))
        with self.assertRaises(RenameError):
            normalize_renames({"columns": {"t": {"a": 'b"; DROP TABLE t; --'}}}, b, a)


class SuggestionTest(unittest.TestCase):
    def test_a_like_for_like_pairing_is_recommended(self):
        before = schema(SQLITE, table("user", [col("id", "integer", nullable=False), col("email", "text"),
                                               col("name", "text")], pk=["id"]))
        after = schema(SQLITE, table("account", [col("id", "integer", nullable=False), col("email", "text"),
                                                 col("name", "text")], pk=["id"]))
        suggestions = diff.suggest_renames(before, after)
        self.assertEqual([s["kind"] for s in suggestions], ["table"])
        best = suggestions[0]
        self.assertEqual((best["from"], best["to"]), ("user", "account"))
        self.assertFalse(best["ambiguous"])
        self.assertTrue(best["recommended"])
        self.assertGreaterEqual(best["confidence"], RECOMMEND_THRESHOLD)
        self.assertIn("columns in common", best["detail"])

    def test_two_sources_for_one_target_are_ambiguous(self):
        shared = [col("id", "integer", nullable=False), col("email", "text"), col("name", "text")]
        before = schema(PG, table("user", shared, pk=["id"]))
        after = schema(PG, table("member", shared, pk=["id"]), table("account", shared, pk=["id"]))
        table_suggestions = [s for s in diff.suggest_renames(before, after) if s["kind"] == "table"]
        self.assertTrue(table_suggestions)
        self.assertTrue(all(s["ambiguous"] for s in table_suggestions))
        self.assertFalse(any(s["recommended"] for s in table_suggestions))
        self.assertTrue(table_suggestions[0]["alternatives"], "the runner-up must be visible to the operator")

    def test_unrelated_shapes_score_low(self):
        before = schema(PG, table("user", [col("id", "integer", nullable=False), col("email", "text")], pk=["id"]))
        after = schema(PG, table("audit_log", [col("ref", "text"), col("payload", "jsonb")]))
        suggestion = diff.suggest_renames(before, after)[0]
        self.assertLess(suggestion["confidence"], RECOMMEND_THRESHOLD)
        self.assertFalse(suggestion["recommended"])
        self.assertEqual(kinds(diff.plan(before, after, renames="auto")), ["create_table", "drop_table"])

    def test_column_suggestions_name_the_table(self):
        before = schema(PG, table("t", [col("id", "integer", nullable=False), col("mailing", "varchar(255)")], pk=["id"]))
        after = schema(PG, table("t", [col("id", "integer", nullable=False), col("email", "varchar(255)")], pk=["id"]))
        column_suggestions = [s for s in diff.suggest_renames(before, after) if s["kind"] == "column"]
        self.assertEqual(len(column_suggestions), 1)
        self.assertEqual(column_suggestions[0]["table"], "t")
        self.assertEqual(column_suggestions[0]["detail"].split(" in table ")[0],
                         "declared type 'varchar(255)' -> 'varchar(255)'")

    def test_declared_renames_are_not_suggested_again(self):
        before = schema(PG, table("user", [col("id", "integer", nullable=False)], pk=["id"]))
        after = schema(PG, table("account", [col("id", "integer", nullable=False)], pk=["id"]))
        self.assertEqual(diff.suggest_renames(before, after, renames={"tables": {"user": "account"}}), [])
        self.assertEqual(diff.suggest_renames(before, after, renames="auto"), [])

    def test_suggestions_do_not_change_the_plan_until_applied(self):
        before = schema(PG, table("user", [col("id", "integer", nullable=False), col("email", "text")], pk=["id"]))
        after = schema(PG, table("account", [col("id", "integer", nullable=False), col("email", "text")], pk=["id"]))
        ignored = diff.plan(before, after)
        applied = diff.plan(before, after, renames="auto")
        self.assertEqual(sorted(kinds(ignored)), ["create_table", "drop_table"])
        self.assertEqual(kinds(applied), ["rename_table", "rename_constraint"])
        self.assertTrue(any(c["destructive"] for c in ignored))
        self.assertFalse(any(c["destructive"] for c in applied))


class AutoRenameTest(unittest.TestCase):
    def test_only_confident_pairs_are_applied(self):
        same = [col("id", "integer", nullable=False), col("email", "text")]
        b = doc(PG, table("user", same, pk=["id"]), table("session", [col("token", "text")]))
        a = doc(PG, table("account", same, pk=["id"]), table("login", [col("jwt", "text")]))
        ren = auto_rename_map(b, a)
        self.assertEqual(ren.tables.get("user"), "account")
        self.assertIsNone(ren.tables.get("session"), "an unrelated shape must not be guessed")

    def test_auto_columns_keep_values(self):
        before = schema(SQLITE, table("t", [col("id", "integer", nullable=False), col("created_at", "timestamp")],
                                      pk=["id"]))
        after = schema(SQLITE, table("t", [col("id", "integer", nullable=False), col("created", "timestamp")],
                                     pk=["id"]))
        self.assertEqual([s["to"] for s in diff.suggest_renames(before, after) if s["kind"] == "column"], ["created"])
        auto = diff.plan(before, after, renames="auto")
        self.assertEqual(sql_of(auto, "rename_column"), "ALTER TABLE `t` RENAME COLUMN `created_at` TO `created`")
        self.assertFalse(any(c["destructive"] for c in auto))

    def test_threshold_is_the_documented_margin(self):
        self.assertGreater(RECOMMEND_THRESHOLD, 0.5)
        self.assertLess(AMBIGUITY_MARGIN, RECOMMEND_THRESHOLD)
        self.assertEqual(diff.suggest_renames(schema(PG), schema(PG)), [])


class PlanWithRenamesTest(unittest.TestCase):
    def test_column_rename_keeps_other_changes_on_the_same_table(self):
        before = schema(PG, table("t", [col("id", "integer", nullable=False), col("a", "text")], pk=["id"]))
        after = schema(PG, table("t", [col("id", "integer", nullable=False), col("b", "varchar(20)"),
                                       col("c", "text")], pk=["id"]))
        changes = diff.plan(before, after, renames={"columns": {"t": {"a": "b"}}})
        emitted = kinds(changes)
        self.assertEqual(sorted(emitted), ["add_column", "alter_column_type", "rename_column"])
        self.assertIn('RENAME COLUMN "a" TO "b"', sql_of(changes, "rename_column"))
        self.assertLess(emitted.index("rename_column"), emitted.index("alter_column_type"),
                        "the rename must precede the retype")
        self.assertTrue(changes[emitted.index("alter_column_type")]["destructive"])

    def test_table_rename_renders_in_the_dialect(self):
        before = schema(SQLITE, table("user", [col("id", "integer", nullable=False)], pk=["id"]))
        after = schema(SQLITE, table("account", [col("id", "integer", nullable=False)], pk=["id"]))
        changes = diff.plan(before, after, renames={"tables": {"user": "account"}})
        self.assertEqual(sql_of(changes, "rename_table"), "ALTER TABLE `user` RENAME TO `account`")

    def test_rename_and_new_table_together(self):
        before = schema(PG, table("user", [col("id", "integer", nullable=False)], pk=["id"]))
        after = schema(PG, table("account", [col("id", "integer", nullable=False)], pk=["id"]),
                       table("token", [col("id", "integer", nullable=False), col("account_id", "integer")],
                             pk=["id"],
                             fk=[{"columns": ["account_id"], "references": {"table": "account", "columns": ["id"]}}]))
        changes = diff.plan(before, after, renames={"tables": {"user": "account"}})
        self.assertEqual(kinds(changes), ["rename_table", "create_table", "rename_constraint"])
        self.assertIn('"account_id" integer', sql_of(changes, "create_table"))
        self.assertIn('REFERENCES "account"', sql_of(changes, "create_table"))


if __name__ == "__main__":
    unittest.main()
