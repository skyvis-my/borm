"""PostgreSQL output: the statements themselves, their order, and shape invariants.

Nothing here talks to a server. The plans are checked as text: exact SQL for the cases
where a wrong word means a wrong migration, plus lint rules that must hold for every
scenario in the corpus so a slip in one emitter cannot leak a dialect's syntax into the other.
"""

from __future__ import annotations

import re
import unittest

from .support import PG, SQLITE, col, kinds, literal, plan_dialect, schema, sql_of, statements, table

import diff

DOLLAR_BLOCK = re.compile(r"DO \$\$.*?\$\$", re.S)
UUID_DEFAULT = {"expr": "gen_random_uuid()"}


def parent(name="account", id_type="integer", **kwargs):
    return table(name, [col("id", id_type, nullable=False)], pk=["id"], **kwargs)


def post(author_column="author_id", author_type="integer", ref="account", actions=None):
    rule = {"columns": [author_column], "references": {"table": ref, "columns": ["id"]}}
    rule.update(actions or {})
    return table(
        "post",
        [col("id", "integer", nullable=False), col(author_column, author_type, nullable=False),
         col("title", "varchar(255)")],
        pk=["id"],
        fk=[rule],
        ix=[{"name": "ix_post_title", "columns": ["title"]}],
    )


def keys(changes, kind):
    return [c for c in changes if c["kind"] == kind]


def positions(changes, kind):
    return [i for i, c in enumerate(changes) if c["kind"] == kind]


class ComplexScenarioTest(unittest.TestCase):
    """One rename-heavy migration, checked statement by statement."""

    def setUp(self):
        before = schema(
            PG,
            table("users", [col("id", "serial", nullable=False), col("mail", "varchar(255)", nullable=False),
                            col("nick", "varchar(50)"), col("temp", "text")],
                  pk=["id"],
                  ix=[{"name": "uq_mail", "columns": ["mail"], "unique": True},
                      {"name": "ix_nick", "columns": ["nick"], "where": "nick IS NOT NULL"}]),
            post(),
        )
        after = schema(
            PG,
            table("account", [col("id", "bigint", nullable=False), col("email", "varchar(320)", nullable=False),
                              col("display", "varchar(20)", nullable=False)],
                  pk=["id"],
                  ix=[{"name": "uq_email", "columns": ["email"], "unique": True},
                      {"name": "ix_display", "columns": ["display"], "where": "display <> ''"}]),
            table("article", [col("id", "integer", nullable=False), col("writer_id", "bigint", nullable=False),
                              col("title", "varchar(255)")],
                  pk=["id"],
                  fk=[{"columns": ["writer_id"], "references": {"table": "account", "columns": ["id"]},
                       "onDelete": "cascade"}],
                  ix=[{"name": "ix_post_title", "columns": ["title"]}]),
        )
        renames = {
            "tables": {"users": "account", "post": "article"},
            "columns": {"account": {"mail": "email", "nick": "display"},
                        "article": {"author_id": "writer_id"}},
        }
        self.changes = diff.plan(before, after, renames=renames)

    def test_renames_come_first(self):
        self.assertEqual(
            statements(self.changes)[:5],
            [
                'ALTER TABLE "users" RENAME TO "account"',
                'ALTER TABLE "post" RENAME TO "article"',
                'ALTER TABLE "account" RENAME COLUMN "nick" TO "display"',
                'ALTER TABLE "account" RENAME COLUMN "mail" TO "email"',
                'ALTER TABLE "article" RENAME COLUMN "author_id" TO "writer_id"',
            ],
        )

    def test_the_key_on_a_rewritten_column_leaves_before_the_rewrite(self):
        detach = positions(self.changes, "drop_foreign_key")[0]
        self.assertEqual(detach, min(positions(self.changes, "drop_foreign_key")))
        for kind in ("alter_column_type", "drop_column", "set_not_null"):
            for later in positions(self.changes, kind):
                self.assertLess(detach, later, f"{kind} at {later} ran before the key was detached")
        self.assertEqual(self.changes[detach]["sql"], 'ALTER TABLE "article" DROP CONSTRAINT "post_author_id_fkey"')
        self.assertTrue(self.changes[detach]["destructive"])

    def test_types_nullability_and_defaults_land_in_the_right_statements(self):
        self.assertEqual(
            sql_of(self.changes, "alter_column_type", 0),
            'ALTER TABLE "account" ALTER COLUMN "display" SET DATA TYPE varchar(20) USING "display"::varchar(20)',
        )
        self.assertTrue(keys(self.changes, "alter_column_type")[0]["destructive"], "varchar(50) -> varchar(20)")
        self.assertIn(
            'ALTER TABLE "account" ALTER COLUMN "email" SET DATA TYPE varchar(320) USING "email"::varchar(320)',
            statements(self.changes),
        )
        self.assertIn('ALTER TABLE "account" ALTER COLUMN "id" SET DATA TYPE bigint USING "id"::bigint',
                      statements(self.changes))
        for sql in statements(self.changes):
            if "SET DATA TYPE" in sql:
                self.assertNotIn("serial", sql.lower(), "serial is a pseudo type a retype cannot leave behind")
        self.assertIn('ALTER TABLE "account" ALTER COLUMN "display" SET NOT NULL', statements(self.changes))
        self.assertIn('ALTER TABLE "account" DROP COLUMN "temp"', statements(self.changes))

    def test_the_serial_sequence_goes_with_the_identity(self):
        self.assertIn('ALTER TABLE "account" ALTER COLUMN "id" DROP DEFAULT', statements(self.changes))
        self.assertTrue(any("pg_get_serial_sequence('account', 'id')" in sql for sql in statements(self.changes)))
        self.assertTrue(all(c["destructive"] for c in keys(self.changes, "drop_identity")))

    def test_the_unique_index_is_rebuilt_and_the_partial_index_follows(self):
        self.assertIn('DROP INDEX "uq_mail"', statements(self.changes))
        self.assertIn('CREATE UNIQUE INDEX "uq_email" ON "account" ("email")', statements(self.changes))
        self.assertIn("CREATE INDEX \"ix_display\" ON \"account\" (\"display\") WHERE display <> ''",
                      statements(self.changes))
        for change in keys(self.changes, "drop_index"):
            self.assertIs(change["destructive"], "uq" in change["sql"], change["sql"])

    def test_the_key_returns_after_every_column_change(self):
        added = keys(self.changes, "add_foreign_key")
        self.assertEqual(len(added), 1, statements(self.changes))
        self.assertEqual(
            added[0]["sql"],
            'ALTER TABLE "article" ADD CONSTRAINT "article_writer_id_fkey" FOREIGN KEY ("writer_id") '
            'REFERENCES "account" ("id") ON DELETE CASCADE',
        )
        self.assertEqual(added[0]["phase"], "post")
        self.assertFalse(added[0]["destructive"])
        self.assertLess(max(positions(self.changes, "alter_column_type")), positions(self.changes, "add_foreign_key")[0])

    def test_names_follow_the_renames(self):
        self.assertIn('ALTER TABLE "account" RENAME CONSTRAINT "users_pkey" TO "account_pkey"',
                      statements(self.changes))
        self.assertIn('ALTER TABLE "article" RENAME CONSTRAINT "post_pkey" TO "article_pkey"',
                      statements(self.changes))

    def test_the_plan_converges_on_itself(self):
        reached = schema(
            PG,
            table("account", [col("id", "bigint", nullable=False), col("email", "varchar(320)", nullable=False),
                              col("display", "varchar(20)", nullable=False)],
                  pk=["id"],
                  ix=[{"name": "uq_email", "columns": ["email"], "unique": True},
                      {"name": "ix_display", "columns": ["display"], "where": "display <> ''"}]),
            table("article", [col("id", "integer", nullable=False), col("writer_id", "bigint", nullable=False),
                              col("title", "varchar(255)")], pk=["id"],
                  fk=[{"columns": ["writer_id"], "references": {"table": "account", "columns": ["id"]},
                       "onDelete": "cascade"}],
                  ix=[{"name": "ix_post_title", "columns": ["title"]}]),
        )
        self.assertEqual(diff.plan(reached, reached), [])


class KeyDetachmentTest(unittest.TestCase):
    def test_a_parent_retype_detaches_the_child_key_first(self):
        changes = plan_dialect(PG, [parent(), post()], [parent(id_type="bigint"), post(author_type="bigint")])
        detach = positions(changes, "drop_foreign_key")[0]
        self.assertLess(detach, positions(changes, "alter_column_type")[0])
        self.assertEqual(changes[detach]["table"], "post", "the key lives on the child, not the parent")
        self.assertEqual(changes[detach]["sql"], 'ALTER TABLE "post" DROP CONSTRAINT "post_author_id_fkey"')
        self.assertEqual(
            sql_of(changes, "add_foreign_key"),
            'ALTER TABLE "post" ADD CONSTRAINT "post_author_id_fkey" FOREIGN KEY ("author_id") '
            'REFERENCES "account" ("id")',
        )
        self.assertIn("detached", changes[detach]["reason"])

    def test_a_key_is_detached_and_restored_exactly_once(self):
        changes = plan_dialect(PG, [parent(), post()], [parent(id_type="bigint"), post(author_type="bigint")])
        texts = statements(changes)
        self.assertEqual(len(texts), len(set(texts)), texts)
        self.assertEqual(len(keys(changes, "drop_foreign_key")), 1)
        self.assertEqual(len(keys(changes, "add_foreign_key")), 1)

    def test_a_key_that_only_follows_a_renamed_parent_or_column_is_left_alone(self):
        renames = {"tables": {"account": "wallet"}, "columns": {"post": {"author_id": "purse_id"}}}
        after = [
            parent("wallet"),
            table("post", [col("id", "integer", nullable=False), col("purse_id", "integer", nullable=False),
                           col("title", "varchar(255)")], pk=["id"],
                  fk=[{"columns": ["purse_id"], "references": {"table": "wallet", "columns": ["id"]}}],
                  ix=[{"name": "ix_post_title", "columns": ["title"]}]),
        ]
        changes = plan_dialect(PG, [parent(), post()], after, renames=renames)
        self.assertNotIn("drop_foreign_key", kinds(changes))
        self.assertNotIn("add_foreign_key", kinds(changes))
        self.assertIn('ALTER TABLE "account" RENAME TO "wallet"', statements(changes))
        self.assertIn('ALTER TABLE "post" RENAME COLUMN "author_id" TO "purse_id"', statements(changes))
        self.assertIn('ALTER TABLE "post" RENAME CONSTRAINT "post_author_id_fkey" TO "post_purse_id_fkey"',
                      statements(changes))
        self.assertFalse(any(c["destructive"] for c in changes))

    def test_a_changed_rule_still_drops_and_re_adds_under_the_old_name(self):
        changes = plan_dialect(PG, [parent(), post()], [parent(), post(actions={"onDelete": "cascade"})])
        self.assertEqual(kinds(changes), ["drop_foreign_key", "add_foreign_key"])
        self.assertEqual(changes[0]["sql"], 'ALTER TABLE "post" DROP CONSTRAINT "post_author_id_fkey"')
        self.assertIn("ON DELETE CASCADE", changes[1]["sql"])
        self.assertTrue(changes[0]["destructive"])
        self.assertFalse(changes[1]["destructive"])

    def test_a_key_that_blocks_nothing_stays_in_its_table_group(self):
        after = [parent(), table("post", [col("id", "integer", nullable=False),
                                          col("author_id", "integer", nullable=False), col("title", "varchar(255)")],
                                 pk=["id"], ix=[{"name": "ix_post_title", "columns": ["title"]}])]
        changes = plan_dialect(PG, [parent(), post()], after)
        self.assertEqual(kinds(changes), ["drop_foreign_key"])
        self.assertEqual(changes[0]["table"], "post")
        self.assertIn("is removed", changes[0]["reason"])

    def test_a_renamed_table_carries_its_primary_key_name(self):
        changes = plan_dialect(PG, [parent("user")], [parent("account")], renames={"tables": {"user": "account"}})
        self.assertEqual(kinds(changes), ["rename_table", "rename_constraint"])
        self.assertEqual(changes[1]["sql"], 'ALTER TABLE "account" RENAME CONSTRAINT "user_pkey" TO "account_pkey"')
        self.assertFalse(changes[1]["destructive"])

    def test_replacing_a_primary_key_drops_the_name_the_server_holds(self):
        columns = [col("a", "integer", nullable=False), col("b", "integer", nullable=False)]
        changes = plan_dialect(
            PG,
            [table("t", columns, pk=["a"])],
            [table("u", columns, pk=["b"])],
            renames={"tables": {"t": "u"}},
        )
        self.assertEqual(kinds(changes), ["rename_table", "drop_primary_key", "add_primary_key"])
        self.assertIn('ALTER TABLE "u" DROP CONSTRAINT "t_pkey"', statements(changes))
        self.assertIn('ALTER TABLE "u" ADD CONSTRAINT "u_pkey" PRIMARY KEY ("b")', statements(changes))

    def test_sqlite_needs_no_detach_because_the_rebuild_carries_the_keys(self):
        # integer -> text really changes the stored class; integer -> bigint does not in SQLite.
        changes = plan_dialect(SQLITE, [parent(), post()], [parent(id_type="text"), post(author_type="text")])
        self.assertNotIn("drop_foreign_key", kinds(changes))
        self.assertNotIn("add_foreign_key", kinds(changes))
        self.assertEqual(kinds(changes).count("rebuild_create"), 2, kinds(changes))

    def test_a_sqlite_rebuild_that_stops_enforcing_a_key_is_flagged(self):
        changes = plan_dialect(SQLITE, [parent(), post()], [parent(), table(
            "post", [col("id", "integer", nullable=False), col("author_id", "integer", nullable=False),
                     col("title", "varchar(255)")], pk=["id"],
            ix=[{"name": "ix_post_title", "columns": ["title"]}])])
        flagged = [c for c in changes if c["kind"].startswith("rebuild_")]
        self.assertTrue(flagged)
        self.assertTrue(all(c["destructive"] for c in flagged), flagged)
        self.assertIn("stop being enforced", " ".join(c["reason"] for c in flagged))


class CycleTest(unittest.TestCase):
    def tables(self):
        a = table("a", [col("id", "integer", nullable=False), col("b_id", "integer")], pk=["id"],
                  fk=[{"columns": ["b_id"], "references": {"table": "b", "columns": ["id"]}}])
        b = table("b", [col("id", "integer", nullable=False), col("a_id", "integer")], pk=["id"],
                  fk=[{"columns": ["a_id"], "references": {"table": "a", "columns": ["id"]}}])
        return a, b

    def test_two_new_tables_that_reference_each_other_defer_one_key(self):
        a, b = self.tables()
        changes = plan_dialect(PG, [], [a, b])
        self.assertEqual(kinds(changes), ["create_table", "create_table", "add_foreign_key"])
        created = statements(changes)
        first = next(i for i, sql in enumerate(created) if sql.startswith('CREATE TABLE "a" ('))
        second = next(i for i, sql in enumerate(created) if sql.startswith('CREATE TABLE "b" ('))
        self.assertLess(first, second)
        self.assertIn('REFERENCES "a"', created[second], "b is created with its key on the table that exists")
        self.assertNotIn("REFERENCES", created[first])
        self.assertEqual(changes[-1]["phase"], "post")
        self.assertIn('ALTER TABLE "a" ADD CONSTRAINT "a_b_id_fkey"', changes[-1]["sql"])

    def test_keys_added_between_existing_tables_are_both_deferred(self):
        a = table("a", [col("id", "integer", nullable=False), col("b_id", "integer")], pk=["id"])
        b = table("b", [col("id", "integer", nullable=False), col("a_id", "integer")], pk=["id"])
        changes = plan_dialect(PG, [a, b], list(self.tables()))
        self.assertEqual(kinds(changes), ["add_foreign_key", "add_foreign_key"])
        self.assertTrue(all(c["phase"] == "post" for c in changes))


class IdentityTest(unittest.TestCase):
    def test_serial_to_plain_bigint_removes_the_default_then_the_sequence(self):
        changes = plan_dialect(PG, [parent(id_type="serial")], [parent(id_type="bigint")])
        self.assertEqual(kinds(changes), ["alter_column_type", "drop_identity", "drop_identity"])
        texts = statements(changes)
        self.assertEqual(texts[0], 'ALTER TABLE "account" ALTER COLUMN "id" SET DATA TYPE bigint USING "id"::bigint')
        self.assertEqual(texts[1], 'ALTER TABLE "account" ALTER COLUMN "id" DROP DEFAULT')
        self.assertIn("DROP SEQUENCE IF EXISTS", texts[2])
        self.assertTrue(all(c["destructive"] for c in changes[1:]))

    def test_plain_to_serial_creates_and_advances_the_sequence(self):
        changes = plan_dialect(PG, [parent(id_type="integer")], [parent(id_type="serial")])
        self.assertEqual(len(keys(changes, "create_identity")), 4)
        self.assertFalse(any(c["destructive"] for c in changes))
        joined = " ".join(statements(changes))
        self.assertIn('CREATE SEQUENCE "account_id_seq"', joined)
        self.assertIn("SET DEFAULT nextval('account_id_seq'::regclass)", joined)
        self.assertIn('OWNED BY "account"."id"', joined)
        self.assertIn("COALESCE(MAX(\"id\"), 0) + 1", joined)

    def test_no_statement_is_emitted_twice(self):
        changes = plan_dialect(PG, [parent(id_type="serial"), post(author_type="serial")],
                              [parent(id_type="integer"), post(author_type="integer")])
        texts = statements(changes)
        self.assertEqual(len(texts), len(set(texts)), texts)


class StatementShapeTest(unittest.TestCase):
    """Lint rules over a corpus, so no emitter can leak a dialect's syntax into the other."""

    def corpus(self):
        a, b = CycleTest.tables(self)
        plain_a = table("a", [col("id", "integer", nullable=False), col("b_id", "integer")], pk=["id"])
        plain_b = table("b", [col("id", "integer", nullable=False), col("a_id", "integer")], pk=["id"])
        return [
            ("creates", [], [parent(), post()]),
            ("drops", [parent(), post()], []),
            ("renames", [parent("user"), post(ref="user")], [parent("account"), post()]),
            ("identity", [parent(id_type="serial")], [parent(id_type="bigint")]),
            ("retype",
             [table("t", [col("id", "integer", nullable=False), col("a", "varchar(255)")], pk=["id"])],
             [table("t", [col("id", "integer", nullable=False), col("a", "uuid", nullable=False,
                                                                  default=UUID_DEFAULT)], pk=["id"])]),
            ("cycle", [plain_a, plain_b], [a, b]),
            ("parent_retype", [parent(), post()], [parent(id_type="bigint"), post(author_type="bigint")]),
            ("index churn",
             [table("t", [col("id", "integer", nullable=False), col("a", "text"), col("b", "text")], pk=["id"],
                    ix=[{"name": "uq_a", "columns": ["a"], "unique": True},
                        {"name": "ix_b", "columns": ["b"]}])],
             [table("t", [col("id", "integer", nullable=False), col("a", "text"), col("b", "text")], pk=["id"],
                    ix=[{"name": "uq_a_renamed", "columns": ["a"], "unique": True},
                        {"name": "ix_b", "columns": ["b", "a"]}])]),
            ("not_null",
             [table("t", [col("id", "integer", nullable=False), col("a", "text")], pk=["id"])],
             [table("t", [col("id", "integer", nullable=False), col("a", "text", nullable=False,
                                                                  default=literal("n/a"))], pk=["id"])]),
        ]

    def test_the_shape_rules_hold_in_both_dialects(self):
        for name, before, after in self.corpus():
            for dialect in (PG, SQLITE):
                with self.subTest(case=name, dialect=dialect):
                    self.check(dialect, diff.plan(doc(dialect, before), doc(dialect, after)), before)

    def test_expand_contract_plans_hold_the_same_rules(self):
        for name, before, after in self.corpus():
            with self.subTest(case=name):
                changes = diff.plan(doc(PG, before), doc(PG, after), expand_contract=True)
                self.check(PG, changes, before)

    def check(self, dialect, changes, before=()):
        order = {phase: i for i, phase in enumerate(diff.PHASES)}
        phases = [order[c["phase"]] for c in changes]
        self.assertEqual(phases, sorted(phases), kinds(changes))
        texts = [c["sql"] for c in changes]
        self.assertEqual(len(texts), len(set(texts)), texts)
        quoted = '"' if dialect == PG else "`"
        for change in changes:
            sql = change["sql"]
            self.assertTrue(sql.strip(), change)
            self.assertFalse(sql.rstrip().endswith(";"), sql)
            self.assertNotIn("`" if dialect == PG else '"', sql, sql)
            self.assertNotIn("AUTO_INCREMENT", sql.upper(), sql)
            if dialect == PG:
                self.assertNotIn("PRAGMA", sql.upper(), sql)
                self.assertNotIn("AUTOINCREMENT", sql.upper(), sql)
                if "SET DATA TYPE" in sql:
                    self.assertIn(" USING ", sql, sql)
                    self.assertNotIn("SET DATA TYPE serial", sql)
                    self.assertNotIn("SET DATA TYPE bigserial", sql)
            else:
                self.assertNotIn("SET DATA TYPE", sql, sql)
                self.assertNotIn("USING", sql, sql)
                self.assertNotIn("regclass", sql, sql)
            if not sql.lstrip().startswith("DO $$"):
                self.assertNotIn(";", DOLLAR_BLOCK.sub("", sql), sql)
            if "REFERENCES" in sql and change["kind"] in ("add_foreign_key", "create_table"):
                self.assertEqual(change["phase"], "post" if change["kind"] == "add_foreign_key" else "expand", sql)
        self.referent_exists(dialect, before, changes)

    def referent_exists(self, dialect, before, changes):
        """A key may only point at a table the database holds at that moment."""
        quoted = '"' if dialect == PG else "`"
        live = {quoted + str(t["name"]) + quoted for t in before}
        for change in changes:
            sql = change["sql"]
            if change["kind"] == "create_table":
                live.add(sql.split("CREATE TABLE ")[1].split(" ")[0])
            elif change["kind"] == "rename_table":
                live.discard(sql.split("ALTER TABLE ")[1].split(" RENAME")[0])
                live.add(sql.split("RENAME TO ")[1])
            elif change["kind"] == "drop_table":
                live.discard(sql.split("DROP TABLE ")[1])
            elif "REFERENCES" in sql and change["kind"] in ("add_foreign_key", "create_table", "rebuild_create"):
                target = sql.split("REFERENCES ")[1].split(" (")[0].strip()
                self.assertIn(target, live, f"{change['kind']} points at a table that is not there: {sql}")

    def test_a_dropped_parent_takes_the_keys_that_point_at_it_first(self):
        changes = plan_dialect(PG, [parent(), post()], [post()])
        self.assertEqual(kinds(changes), ["drop_foreign_key", "drop_table"])
        self.assertEqual(changes[0]["table"], "post")
        self.assertTrue(changes[0]["destructive"])
        self.assertTrue(changes[1]["destructive"])

    def test_a_dropped_parent_drops_the_child_table_before_itself(self):
        changes = plan_dialect(PG, [parent(), post()], [post(ref="ghost")])
        dropped = [c["sql"] for c in changes if c["kind"] == "drop_table"]
        self.assertIn('DROP TABLE "account"', dropped)


class ScriptTest(unittest.TestCase):
    def test_the_script_separates_statements_and_keeps_dollar_blocks_whole(self):
        changes = plan_dialect(PG, [parent(id_type="serial")], [parent(id_type="bigint")])
        script = diff.to_sql(changes)
        self.assertEqual(script.count("--> statement-breakpoint"), len(changes) - 1)
        self.assertEqual(script.count("$$"), 2)
        self.assertTrue(all(block.strip().endswith(";") for block in script.split("--> statement-breakpoint")))

    def test_summary_counts_match_the_plan(self):
        changes = plan_dialect(PG, [parent(), post()], [parent(id_type="bigint"), post(author_type="bigint")])
        summary = diff.summary(changes)
        self.assertEqual(summary["statements"], len(changes))
        self.assertEqual(summary["by_kind"]["drop_foreign_key"], 1)
        self.assertEqual(summary["by_kind"]["add_foreign_key"], 1)
        self.assertEqual(summary["destructive"], 1)
        self.assertEqual(summary["tables_affected"], ["account", "post"])


def doc(dialect, tables):
    return {"dialect": dialect, "tables": [dict(t) for t in tables]}


if __name__ == "__main__":
    unittest.main()
