"""Real disposable SQLite databases: apply the plan and check what the file holds after it."""

from __future__ import annotations

import sqlite3
import unittest

from .support import SQLITE, ScratchDb, col, kinds, schema, table

import diff


def users(*extra, pk="id", **kwargs):
    return table("users", [col("id", "integer", nullable=False), *extra], pk=[pk], **kwargs)


class RebuildTest(unittest.TestCase):
    def setUp(self):
        self.db = ScratchDb(self)

    def seed(self, *rows):
        self.db.execute("INSERT INTO users (id, name) VALUES (?, ?)", rows[0])
        for row in rows[1:]:
            self.db.execute("INSERT INTO users (id, name) VALUES (?, ?)", row)

    def snapshot(self):
        return self.db.rows("SELECT id, name FROM users ORDER BY id")

    def check_clean(self):
        self.assertEqual(self.db.rows("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.db.rows("PRAGMA integrity_check"), [("ok",)])

    def test_creating_from_empty_and_reading_back(self):
        self.db.bootstrap(schema(SQLITE, users(col("name", "text"))))
        self.seed((1, "ada"), (2, "linus"))
        self.assertEqual(self.snapshot(), [(1, "ada"), (2, "linus")])
        self.assertIn("CREATE TABLE `users`", self.db.ddl("users"))
        self.check_clean()

    def test_affinity_change_rebuilds_and_keeps_every_row(self):
        self.db.bootstrap(schema(SQLITE, users(col("name", "text"))))
        self.seed((1, "ada"), (2, "linus"), (3, "grace"))
        changes = self.db.migrate(schema(SQLITE, users(col("name", "varchar(80)", nullable=False,
                                                        default={"literal": "?"}))))
        self.assertIn("rebuild_create", kinds(changes))
        self.assertEqual(self.snapshot(), [(1, "ada"), (2, "linus"), (3, "grace")])
        self.assertIn("NOT NULL", self.db.ddl("users"))
        self.check_clean()

    def test_declared_rename_moves_the_values(self):
        self.db.bootstrap(schema(SQLITE, users(col("name", "text"))))
        self.seed((1, "ada"), (2, "linus"))
        changes = self.db.migrate(schema(SQLITE, users(col("full_name", "text"))),
                                  renames={"columns": {"users": {"name": "full_name"}}},
                                  min_sqlite_version=(3, 20))
        self.assertIn("rebuild_create", kinds(changes))
        self.assertEqual(self.db.rows("SELECT id, full_name FROM users ORDER BY id"), [(1, "ada"), (2, "linus")])
        self.check_clean()

    def test_native_alter_when_the_version_allows_it(self):
        self.db.bootstrap(schema(SQLITE, users(col("name", "text"))))
        self.seed((1, "ada"))
        changes = self.db.migrate(schema(SQLITE, users(col("full_name", "text"))),
                                  renames={"columns": {"users": {"name": "full_name"}}})
        self.assertEqual(kinds(changes), ["rename_column"])
        self.assertEqual(self.db.rows("SELECT id, full_name FROM users"), [(1, "ada")])
        self.check_clean()

    def test_dropping_a_column_keeps_the_rest(self):
        self.db.bootstrap(schema(SQLITE, users(col("name", "text"), col("temp", "text"))))
        self.db.execute("INSERT INTO users (id, name, temp) VALUES (1, 'ada', 'x'), (2, 'linus', 'y')")
        changes = self.db.migrate(schema(SQLITE, users(col("name", "text"))))
        self.assertIn("drop_column", kinds(changes))
        self.assertTrue(any(c["destructive"] for c in changes))
        self.assertEqual(self.snapshot(), [(1, "ada"), (2, "linus")])
        self.assertNotIn("temp", self.db.ddl("users"))

    def test_primary_key_change_is_enforced_after_the_rebuild(self):
        self.db.bootstrap(schema(SQLITE, users(col("email", "text", nullable=False))))
        self.db.execute("INSERT INTO users (id, email) VALUES (1, 'a@x'), (2, 'b@x')")
        changes = self.db.migrate(schema(
            SQLITE,
            table("users", [col("id", "integer"), col("email", "text", nullable=False)], pk=["email"]),
        ))
        self.assertIn("rebuild_create", kinds(changes))
        self.assertEqual(self.db.rows("SELECT id, email FROM users ORDER BY email"), [(1, "a@x"), (2, "b@x")])
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO users (id, email) VALUES (3, 'a@x')")
        self.check_clean()

    def test_foreign_key_actions_take_effect_after_the_rebuild(self):
        parent = table("p", [col("id", "integer", nullable=False)], pk=["id"])
        child_before = table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"],
                             fk=[{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}])
        child_after = table("c", [col("id", "integer", nullable=False), col("p_id", "integer")], pk=["id"],
                            fk=[{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]},
                                 "onDelete": "cascade"}])
        self.db.bootstrap(schema(SQLITE, parent, child_before))
        self.db.execute("INSERT INTO p (id) VALUES (1)")
        self.db.execute("INSERT INTO c (id, p_id) VALUES (10, 1)")
        changes = self.db.migrate(schema(SQLITE, parent, child_after))
        self.assertIn("rebuild_create", kinds(changes))
        self.assertIn("ON DELETE CASCADE", self.db.ddl("c"))
        self.db.execute("DELETE FROM p WHERE id = 1")
        self.assertEqual(self.db.rows("SELECT id FROM c"), [])
        self.check_clean()

    def test_indexes_survive_a_rebuild(self):
        self.db.bootstrap(schema(SQLITE, users(col("name", "text"),
                                               ix=[{"name": "ix_name", "columns": ["name"]}])))
        self.seed((1, "ada"))
        self.assertEqual(self.db.index_names("users"), ["ix_name"])
        self.db.migrate(schema(SQLITE, users(col("name", "varchar(80)"),
                                             ix=[{"name": "ix_name", "columns": ["name"]}])))
        self.assertEqual(self.db.index_names("users"), ["ix_name"])
        self.assertEqual(self.db.rows("SELECT name FROM users WHERE name = 'ada'"), [("ada",)])

    def test_unique_index_added_and_enforced(self):
        self.db.bootstrap(schema(SQLITE, users(col("email", "text"))))
        self.db.execute("INSERT INTO users (id, email) VALUES (1, 'a@x'), (2, 'b@x')")
        changes = self.db.migrate(schema(SQLITE, users(col("email", "text"),
                                                       ix=[{"name": "uq_email", "columns": ["email"],
                                                            "unique": True}])))
        self.assertIn("create_index", kinds(changes))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO users (id, email) VALUES (3, 'a@x')")

    def test_backfill_is_required_and_the_plan_rolls_back_without_it(self):
        self.db.bootstrap(schema(SQLITE, users(col("name", "text"))))
        self.seed((1, "ada"), (2, "linus"))
        changes = diff.plan(self.db.read_back(), schema(SQLITE, users(col("name", "text"),
                                                                     col("score", "integer", nullable=False))))
        self.assertTrue(any("backfill" in c["reason"] for c in changes), changes)
        with self.assertRaises(sqlite3.IntegrityError):
            diff.apply_plan(self.db.conn, changes)
        self.assertEqual(self.snapshot(), [(1, "ada"), (2, "linus")])
        self.assertNotIn("score", self.db.ddl("users"))
        self.assertEqual(self.db.index_names("users"), [])

    def test_expand_backfill_contract_round_trip(self):
        self.db.bootstrap(schema(SQLITE, users(col("name", "text"))))
        self.seed((1, "ada"), (2, "linus"))
        nullable = schema(SQLITE, users(col("name", "text"), col("score", "integer")))
        self.db.migrate(nullable)
        self.assertEqual([c["kind"] for c in diff.plan(self.db.read_back(), nullable)], [])
        self.db.execute("UPDATE users SET score = id * 10")
        required = schema(SQLITE, users(col("name", "text"), col("score", "integer", nullable=False)))
        changes = self.db.migrate(required)
        self.assertIn("rebuild_create", kinds(changes))
        self.assertEqual(self.db.rows("SELECT id, score FROM users ORDER BY id"), [(1, 10), (2, 20)])
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO users (id, name) VALUES (9, 'no score')")
        self.check_clean()

    def test_auto_renames_are_applied_and_keep_rows(self):
        self.db.bootstrap(schema(SQLITE, table("user", [col("id", "integer", nullable=False), col("email", "text")],
                                              pk=["id"])))
        self.db.execute("INSERT INTO user (id, email) VALUES (1, 'a@x')")
        changes = self.db.migrate(schema(SQLITE, table("account", [col("id", "integer", nullable=False),
                                                                  col("email", "text")], pk=["id"])),
                                  renames="auto")
        self.assertEqual([c["kind"] for c in changes if c["kind"] != "pragma"], ["rename_table"])
        self.assertEqual(self.db.rows("SELECT id, email FROM account"), [(1, "a@x")])
        self.check_clean()

    def test_migrating_twice_converges_to_no_work(self):
        self.db.bootstrap(schema(SQLITE, users(col("name", "text", nullable=False, default={"literal": "?"}),
                                               col("drop_me", "text"))))
        after = schema(
            SQLITE,
            table("users", [col("id", "integer", nullable=False), col("name", "varchar(120)", nullable=False,
                              default={"literal": "?"}), col("nick", "text")],
                  pk=["id"], ix=[{"name": "ix_name", "columns": ["name"]}]),
        )
        first = self.db.migrate(after, min_sqlite_version=(3, 20))
        self.assertTrue(first)
        second = self.db.migrate(after)
        self.assertEqual(second, [], self.db.read_back())

    def test_apply_plan_reports_what_it_ran(self):
        self.db.bootstrap(schema(SQLITE, users(col("name", "text"))))
        changes = diff.plan(self.db.read_back(), schema(SQLITE, users(col("name", "text"), col("nick", "text"))))
        executed = diff.apply_plan(self.db.conn, changes)
        self.assertEqual(executed, [c["sql"] for c in changes])

    def test_the_rendered_script_builds_the_same_database(self):
        document = schema(
            SQLITE,
            table("p", [col("id", "integer", nullable=False)], pk=["id"]),
            table("c", [col("id", "integer", nullable=False), col("p_id", "integer", nullable=False),
                        col("note", "varchar(40)", nullable=False, default={"literal": "?"})],
                  pk=["id"], fk=[{"columns": ["p_id"], "references": {"table": "p", "columns": ["id"]}}],
                  ix=[{"name": "ix_note", "columns": ["note"]}]),
        )
        changes = diff.plan(schema(SQLITE), document)
        script = diff.to_sql(changes, breakpoint="")
        self.assertNotIn("--> statement-breakpoint", script)
        other = diff.connect(":memory:")
        try:
            other.executescript(script)
            through_script = [" ".join(r[0].split()) for r in other.execute(
                "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name")]
            self.assertEqual(diff.apply_plan(self.db.conn, changes), [c["sql"] for c in changes])
            through_api = [" ".join(r[0].split()) for r in self.db.conn.execute(
                "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name")]
            self.assertEqual(through_script, through_api)
            self.assertTrue(all(through_script))
        finally:
            other.close()

    def test_dialect_markers_never_leak_into_sqlite_output(self):
        before = schema(SQLITE, users(col("name", "varchar(255)", nullable=False), col("gone", "text")))
        after = schema(SQLITE, users(col("full", "text", nullable=False, default={"literal": "n/a"}),
                                      col("id2", "integer")))
        changes = diff.plan(before, after, renames={"columns": {"users": {"name": "full"}}})
        for change in changes:
            sql = change["sql"]
            self.assertNotIn('"', sql, sql)
            self.assertNotIn("SET DATA TYPE", sql)
            self.assertNotIn("USING", sql)
            self.assertNotIn("serial", sql.lower())
            self.assertFalse(sql.endswith(";"))


class AutoIncrementTest(unittest.TestCase):
    """``AUTOINCREMENT`` is a rebuild in SQLite and has to be visible when reading back."""

    def setUp(self):
        self.db = ScratchDb(self)

    def plain(self):
        return schema(SQLITE, table("log", [col("id", "integer", nullable=False), col("msg", "text")], pk=["id"]))

    def incremented(self):
        return schema(SQLITE, table("log", [col("id", "integer", nullable=False, auto=True), col("msg", "text")],
                                    pk=["id"]))

    def seed(self):
        self.db.execute("INSERT INTO log (id, msg) VALUES (1, 'a'), (2, 'b'), (40, 'c')")

    def test_enabling_it_rebuilds_and_the_counter_starts_above_the_rows(self):
        self.db.bootstrap(self.plain())
        self.seed()
        changes = self.db.migrate(self.incremented())
        self.assertIn("rebuild_create", kinds(changes))
        self.assertFalse(any(c["destructive"] for c in changes), "no data is lost by gaining a counter")
        self.assertIn("AUTOINCREMENT", self.db.ddl("log"))
        self.db.execute("INSERT INTO log (msg) VALUES ('d')")
        self.assertEqual(self.db.rows("SELECT id FROM log ORDER BY id"), [(1,), (2,), (40,), (41,)])
        self.assertEqual(self.db.rows("SELECT msg FROM log WHERE id = 40"), [("c",)])

    def test_an_existing_autoincrement_table_is_not_rebuilt_again(self):
        self.db.bootstrap(self.incremented())
        self.seed()
        self.assertIn("AUTOINCREMENT", self.db.ddl("log"))
        self.assertTrue(self.db.read_back()["tables"][0]["columns"][0].get("autoIncrement"))
        self.assertEqual(self.db.migrate(self.incremented()), [])

    def test_disabling_it_drops_the_keyword_and_keeps_the_rows(self):
        self.db.bootstrap(self.incremented())
        self.seed()
        changes = self.db.migrate(self.plain())
        self.assertIn("rebuild_create", kinds(changes))
        self.assertNotIn("AUTOINCREMENT", self.db.ddl("log"))
        self.assertEqual(self.db.rows("SELECT id, msg FROM log ORDER BY id"), [(1, "a"), (2, "b"), (40, "c")])
        self.db.execute("INSERT INTO log (id, msg) VALUES (41, 'd')")
        self.check_clean()

    def check_clean(self):
        self.assertEqual(self.db.rows("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.db.rows("PRAGMA integrity_check"), [("ok",)])


if __name__ == "__main__":
    unittest.main()
