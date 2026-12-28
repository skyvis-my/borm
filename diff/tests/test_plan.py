"""Comparison semantics: what statements a change produces, in which phase."""

from __future__ import annotations

import unittest

from .support import PG, SQLITE, col, kinds, literal, plan_dialect, reasons, schema, sql_of, table

import diff


class AddedTablesTest(unittest.TestCase):
    def test_create_table_is_rendered_for_the_dialect(self):
        after = [table("user", [col("id", "integer", nullable=False), col("email", "varchar(255)", nullable=False)],
                       pk=["id"], ix=[{"name": "ix_email", "columns": ["email"]}])]
        sqlite_plan = plan_dialect(SQLITE, [], after)
        self.assertIn("`id` INTEGER PRIMARY KEY", sql_of(sqlite_plan, "create_table"))
        self.assertIn("`email` varchar(255) NOT NULL", sql_of(sqlite_plan, "create_table"))
        pg_plan = plan_dialect(PG, [], after)
        self.assertIn('"id" integer NOT NULL', sql_of(pg_plan, "create_table"))
        self.assertIn('CONSTRAINT "user_pkey" PRIMARY KEY ("id")', sql_of(pg_plan, "create_table"))
        self.assertEqual(kinds(pg_plan), ["create_table", "create_index"])

    def test_composite_primary_key(self):
        changes = plan_dialect(SQLITE, [], [table("member", [col("team", "integer", nullable=False),
                                                            col("user", "integer", nullable=False)],
                                                  pk=["team", "user"])])
        ddl = diff.to_sql(changes)
        self.assertIn("PRIMARY KEY (`team`, `user`)", ddl)

    def test_indexes_are_created_after_the_table(self):
        changes = plan_dialect(PG, [], [table("t", [col("id", "integer", nullable=False), col("a", "text")],
                                              pk=["id"], ix=[{"name": "ix_a", "columns": ["a"], "unique": True}])])
        self.assertLess(kinds(changes).index("create_table"), kinds(changes).index("create_index"))
        self.assertEqual(sql_of(changes, "create_index"), 'CREATE UNIQUE INDEX "ix_a" ON "t" ("a")')
        self.assertFalse(changes[-1]["destructive"])


class ColumnChangeTest(unittest.TestCase):
    def base(self, *columns):
        return [table("t", [col("id", "integer", nullable=False), *columns], pk=["id"])]

    def test_add_column_is_expand_and_not_destructive(self):
        changes = plan_dialect(PG, self.base(col("a", "text")), self.base(col("a", "text"), col("b", "text")))
        self.assertEqual(changes[0]["kind"], "add_column")
        self.assertEqual(changes[0]["phase"], "expand")
        self.assertFalse(changes[0]["destructive"])
        self.assertEqual(changes[0]["sql"], 'ALTER TABLE "t" ADD COLUMN "b" text')

    def test_not_null_column_without_default_is_split_and_warns(self):
        changes = plan_dialect(PG, self.base(), self.base(col("b", "text", nullable=False)))
        self.assertEqual(kinds(changes), ["add_column", "set_not_null"])
        self.assertIn("backfill", changes[0]["reason"].lower())
        self.assertIn("backfill", changes[1]["reason"].lower())
        self.assertTrue(changes[1]["sql"].endswith("SET NOT NULL"))
        self.assertEqual(changes[1]["phase"], "contract")

    def test_not_null_column_with_default_is_a_single_statement(self):
        changes = plan_dialect(PG, self.base(), self.base(col("b", "integer", nullable=False, default=literal(7))))
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["sql"], 'ALTER TABLE "t" ADD COLUMN "b" integer DEFAULT 7 NOT NULL')

    def test_drop_column_is_destructive(self):
        changes = plan_dialect(PG, self.base(col("a", "text")), self.base())
        self.assertEqual(kinds(changes), ["drop_column"])
        self.assertTrue(changes[0]["destructive"])
        self.assertIn("every value stored in it is deleted", changes[0]["reason"])

    def test_renamed_column_without_declaration_falls_back_to_add_and_drop(self):
        changes = plan_dialect(PG, self.base(col("a", "text")), self.base(col("b", "text")))
        self.assertEqual(sorted(kinds(changes)), ["add_column", "drop_column"])
        self.assertTrue([c["destructive"] for c in changes if c["kind"] == "drop_column"][0])
        drop = [c for c in changes if c["kind"] == "drop_column"][0]
        self.assertIn("declare it in renames", drop["reason"])

    def test_declared_rename_uses_rename_column(self):
        changes = diff.plan(
            schema(PG, *self.base(col("a", "text"))),
            schema(PG, *self.base(col("b", "text"))),
            renames={"columns": {"t": {"a": "b"}}},
        )
        self.assertEqual(kinds(changes), ["rename_column"])
        self.assertEqual(changes[0]["sql"], 'ALTER TABLE "t" RENAME COLUMN "a" TO "b"')
        self.assertFalse(changes[0]["destructive"])

    def test_type_widen_and_narrow(self):
        widen = plan_dialect(PG, self.base(col("a", "varchar(50)")), self.base(col("a", "varchar(255)")))
        narrow = plan_dialect(PG, self.base(col("a", "varchar(255)")), self.base(col("a", "varchar(50)")))
        self.assertEqual(kinds(widen), ["alter_column_type"])
        self.assertFalse(widen[0]["destructive"])
        self.assertIn("widening", widen[0]["reason"])
        self.assertTrue(narrow[0]["destructive"])
        self.assertIn("narrowing", narrow[0]["reason"])
        self.assertIn("USING", widen[0]["sql"])
        self.assertNotIn("serial", widen[0]["sql"])

    def test_sqlite_treats_unenforced_length_change_as_no_work(self):
        self.assertEqual(plan_dialect(SQLITE, self.base(col("a", "varchar(50)")), self.base(col("a", "varchar(255)"))), [])

    def test_sqlite_affinity_change_rebuilds(self):
        changes = plan_dialect(SQLITE, self.base(col("a", "text")), self.base(col("a", "integer")))
        self.assertIn("rebuild_create", kinds(changes))
        self.assertIn("affinity TEXT -> INTEGER", reasons(changes, "rebuild_create"))

    def test_default_changes(self):
        set_default = plan_dialect(PG, self.base(col("a", "text")), self.base(col("a", "text", default=literal("x"))))
        drop_default = plan_dialect(PG, self.base(col("a", "text", default=literal("x"))), self.base(col("a", "text")))
        self.assertEqual(sql_of(set_default, "set_default"), '''ALTER TABLE "t" ALTER COLUMN "a" SET DEFAULT 'x\'''')
        self.assertEqual(sql_of(drop_default, "drop_default"), 'ALTER TABLE "t" ALTER COLUMN "a" DROP DEFAULT')
        self.assertFalse(set_default[0]["destructive"])
        self.assertFalse(drop_default[0]["destructive"])

    def test_nullability_change(self):
        relaxed = plan_dialect(PG, self.base(col("a", "text", nullable=False)), self.base(col("a", "text")))
        tightened = plan_dialect(PG, self.base(col("a", "text")), self.base(col("a", "text", nullable=False)))
        self.assertEqual(sql_of(relaxed, "drop_not_null"), 'ALTER TABLE "t" ALTER COLUMN "a" DROP NOT NULL')
        self.assertEqual(sql_of(tightened, "set_not_null"), 'ALTER TABLE "t" ALTER COLUMN "a" SET NOT NULL')
        self.assertIn("fails while any row still holds NULL", tightened[0]["reason"])

    def test_sqlite_column_changes_go_through_a_rebuild(self):
        for change in (
            plan_dialect(SQLITE, self.base(col("a", "text", nullable=False)), self.base(col("a", "text"))),
            plan_dialect(SQLITE, self.base(col("a", "text")), self.base(col("a", "text", default={"literal": "x"}))),
        ):
            self.assertIn("rebuild_create", kinds(change))
            self.assertFalse(any(c["destructive"] for c in change), "structure only rebuild keeps every row")


class PrimaryKeyTest(unittest.TestCase):
    def test_primary_key_added(self):
        changes = plan_dialect(PG, [table("t", [col("id", "integer", nullable=False)])],
                                     [table("t", [col("id", "integer", nullable=False)], pk=["id"])])
        self.assertEqual(kinds(changes), ["add_primary_key"])
        self.assertEqual(sql_of(changes, "add_primary_key"),
                         'ALTER TABLE "t" ADD CONSTRAINT "t_pkey" PRIMARY KEY ("id")')

    def test_primary_key_dropped_is_destructive(self):
        changes = plan_dialect(PG, [table("t", [col("id", "integer", nullable=False)], pk=["id"])],
                                    [table("t", [col("id", "integer", nullable=False)])])
        self.assertEqual(kinds(changes), ["drop_primary_key"])
        self.assertTrue(changes[0]["destructive"])

    def test_primary_key_replaced(self):
        changes = plan_dialect(PG,
            [table("t", [col("a", "integer", nullable=False), col("b", "integer", nullable=False)], pk=["a"])],
            [table("t", [col("a", "integer", nullable=False), col("b", "integer", nullable=False)], pk=["b"])])
        self.assertEqual(kinds(changes), ["drop_primary_key", "add_primary_key"])
        self.assertTrue(changes[0]["destructive"])
        self.assertFalse(changes[1]["destructive"])

    def test_sqlite_primary_key_change_rebuilds(self):
        changes = plan_dialect(SQLITE,
            [table("t", [col("a", "integer", nullable=False), col("b", "integer", nullable=False)], pk=["a"])],
            [table("t", [col("a", "integer", nullable=False), col("b", "integer", nullable=False)], pk=["b"])])
        self.assertIn("rebuild_create", kinds(changes))
        self.assertIn("primary key on t changes", " ".join(c["reason"] for c in changes))


class IndexTest(unittest.TestCase):
    def base(self, *indexes):
        return [table("t", [col("id", "integer", nullable=False), col("a", "text"), col("b", "text")],
                      pk=["id"], ix=list(indexes))]

    def test_added_and_dropped(self):
        changes = plan_dialect(PG, self.base({"name": "ix_a", "columns": ["a"]}), self.base({"name": "ix_b", "columns": ["b"]}))
        self.assertEqual(kinds(changes), ["drop_index", "create_index"])
        self.assertFalse(changes[0]["destructive"])

    def test_unique_index_drop_is_destructive(self):
        changes = plan_dialect(PG, self.base({"name": "uq_a", "columns": ["a"], "unique": True}), self.base())
        self.assertTrue(changes[0]["destructive"])
        self.assertIn("stays unique", changes[0]["reason"])

    def test_unique_index_add_warns_about_duplicates(self):
        changes = plan_dialect(PG, self.base(), self.base({"name": "uq_a", "columns": ["a"], "unique": True}))
        self.assertIn("duplicate values", changes[0]["reason"])
        self.assertFalse(changes[0]["destructive"])

    def test_definition_change_rebuilds_the_index(self):
        changes = plan_dialect(PG, self.base({"name": "ix_a", "columns": ["a"]}),
                                    self.base({"name": "ix_a", "columns": ["a", "b"]}))
        self.assertEqual(kinds(changes), ["drop_index", "create_index"])

    def test_name_only_change_renames_for_postgres_and_rebuilds_for_sqlite(self):
        before, after = self.base({"name": "ix_a", "columns": ["a"]}), self.base({"name": "ix_a_renamed", "columns": ["a"]})
        pg = plan_dialect(PG, before, after)
        self.assertEqual(kinds(pg), ["rename_index"])
        self.assertEqual(sql_of(pg, "rename_index"), 'ALTER INDEX "ix_a" RENAME TO "ix_a_renamed"')
        lite = plan_dialect(SQLITE, before, after)
        self.assertEqual(kinds(lite), ["drop_index", "create_index"])

    def test_partial_index_where_clause(self):
        changes = plan_dialect(PG, self.base(), self.base({"name": "ix_a", "columns": ["a"], "where": "a IS NOT NULL"}))
        self.assertTrue(sql_of(changes, "create_index").endswith('WHERE a IS NOT NULL'))

    def test_sqlite_index_changes_do_not_rebuild_the_table(self):
        changes = plan_dialect(SQLITE, self.base(), self.base({"name": "ix_a", "columns": ["a"]}))
        self.assertEqual(kinds(changes), ["create_index"])


class ForeignKeyTest(unittest.TestCase):
    def parent_child(self, *fks):
        return [table("p", [col("id", "integer", nullable=False)], pk=["id"]),
                table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"], fk=list(fks))]

    def test_added_key_on_existing_table_is_an_alter(self):
        fk = [{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}]
        changes = plan_dialect(PG, self.parent_child(), self.parent_child(*fk))
        self.assertEqual(kinds(changes), ["add_foreign_key"])
        self.assertIn('ADD CONSTRAINT "c_p_id_fkey" FOREIGN KEY ("p_id") REFERENCES "p" ("id")', changes[0]["sql"])
        self.assertFalse(changes[0]["destructive"])

    def test_dropped_key_is_destructive(self):
        fk = [{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}]
        changes = plan_dialect(PG, self.parent_child(*fk), self.parent_child())
        self.assertEqual(kinds(changes), ["drop_foreign_key"])
        self.assertTrue(changes[0]["destructive"])
        self.assertIn("no longer exist", changes[0]["reason"])

    def test_referential_action_change_replaces_the_key(self):
        old = [{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}, "onDelete": "cascade"}]
        new = [{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}, "onDelete": "restrict"}]
        changes = plan_dialect(PG, self.parent_child(*old), self.parent_child(*new))
        self.assertEqual(kinds(changes), ["drop_foreign_key", "add_foreign_key"])

    def test_name_only_change_renames_the_constraint(self):
        old = [{"name": "fk_old", "columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}]
        new = [{"name": "fk_new", "columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}]
        changes = plan_dialect(PG, self.parent_child(*old), self.parent_child(*new))
        self.assertEqual(kinds(changes), ["rename_constraint"])
        self.assertEqual(sql_of(changes, "rename_constraint"),
                         'ALTER TABLE "c" RENAME CONSTRAINT "fk_old" TO "fk_new"')

    def test_sqlite_key_changes_rebuild_the_child(self):
        old = [{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}, "onDelete": "cascade"}]
        dropped = plan_dialect(SQLITE, self.parent_child(*old), self.parent_child())
        self.assertIn("rebuild_create", kinds(dropped))
        self.assertNotIn("FOREIGN KEY", sql_of(dropped, "rebuild_create"))
        self.assertIn("PRAGMA foreign_keys = OFF", [c["sql"] for c in dropped])
        self.assertIn("PRAGMA foreign_key_check", [c["sql"] for c in dropped])

        added = plan_dialect(SQLITE, self.parent_child(), self.parent_child(*old))
        self.assertIn("FOREIGN KEY", sql_of(added, "rebuild_create"))
        self.assertIn("rebuild_swap", kinds(added))
        self.assertFalse(any(c["destructive"] for c in added))


class TableChangeTest(unittest.TestCase):
    def test_drop_table_is_destructive_and_children_first(self):
        before = [table("p", [col("id", "integer", nullable=False)], pk=["id"]),
                  table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"],
                        fk=[{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}])]
        changes = plan_dialect(PG, before, [])
        dropped = [c for c in changes if c["kind"] == "drop_table"]
        self.assertEqual([d["table"] for d in dropped], ["c", "p"])
        self.assertTrue(all(d["destructive"] for d in dropped))
        for drop in dropped:
            self.assertIn("every row in it is deleted", drop["reason"])

    def test_postgres_detaches_child_keys_before_dropping_the_parent(self):
        before = [table("p", [col("id", "integer", nullable=False)], pk=["id"]),
                  table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"],
                        fk=[{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}])]
        changes = plan_dialect(PG, before, [table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"])])
        self.assertEqual(kinds(changes), ["drop_foreign_key", "drop_table"])
        self.assertTrue(changes[0]["destructive"])

    def test_sqlite_notes_the_dangling_child_key(self):
        before = [table("p", [col("id", "integer", nullable=False)], pk=["id"]),
                  table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"],
                        fk=[{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}])]
        changes = plan_dialect(SQLITE, before, [table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"])])
        drop = [c for c in changes if c["kind"] == "drop_table"][0]
        self.assertIn("keep a key pointing at nothing", drop["reason"])

    def test_declared_table_rename_is_not_destructive(self):
        changes = diff.plan(
            schema(SQLITE, table("user", [col("id", "integer", nullable=False)], pk=["id"])),
            schema(SQLITE, table("account", [col("id", "integer", nullable=False)], pk=["id"])),
            renames={"tables": {"user": "account"}},
        )
        self.assertEqual([k for k in kinds(changes) if k != "pragma"], ["rename_table"])
        self.assertEqual(sql_of(changes, "rename_table"), "ALTER TABLE `user` RENAME TO `account`")
        self.assertFalse(sql_of(changes, "rename_table").startswith("DROP"))
        self.assertFalse([c for c in changes if c["kind"] == "rename_table"][0]["destructive"])
        self.assertIn("PRAGMA foreign_keys = OFF", [c["sql"] for c in changes])
        self.assertIn("renaming keeps rows", reasons(changes, "rename_table"))

    def test_undeclared_table_swap_offers_a_hint(self):
        changes = diff.plan(
            schema(PG, table("user", [col("id", "integer", nullable=False)], pk=["id"])),
            schema(PG, table("account", [col("id", "integer", nullable=False)], pk=["id"])),
        )
        self.assertEqual(sorted(kinds(changes)), ["create_table", "drop_table"])
        drop = [c for c in changes if c["kind"] == "drop_table"][0]
        self.assertTrue(drop["destructive"])
        self.assertIn("account", drop["reason"])
        self.assertIn("renames", drop["reason"])


class EmptyRunTest(unittest.TestCase):
    def test_no_changes_when_only_order_differs(self):
        tables = [table("a", [col("id", "integer", nullable=False)], pk=["id"]),
                  table("b", [col("id", "integer", nullable=False)], pk=["id"])]
        self.assertEqual(diff.plan(schema(PG, *tables), schema(PG, *reversed(tables))), [])

    def test_whitespace_and_aliases_in_types_are_not_changes(self):
        self.assertEqual(
            diff.plan(
                schema(PG, table("a", [col("id", "  CHARACTER   VARYING ( 30 )", nullable=False)], pk=["id"])),
                schema(PG, table("a", [col("id", "varchar(30)", nullable=False)], pk=["id"])),
            ),
            [],
        )
        self.assertEqual(
            diff.plan(
                schema(SQLITE, table("a", [col("id", "VARCHAR ( 255 )", nullable=False)], pk=["id"])),
                schema(SQLITE, table("a", [col("id", "text", nullable=False)], pk=["id"])),
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()
