"""Apply plans to a disposable PostgreSQL server through ``psql``.

Skipped unless ``BLOODFLOW_TEST_DSN`` names a cluster the caller is willing to destroy::

    PATH=/opt/homebrew/opt/postgresql@17/bin:$PATH tools/with-postgres python3 -m unittest diff.tests.test_postgres_live

This is the only place the generated SQL is executed, so it checks the things a text
comparison cannot: that the statements parse, that they run *in the emitted order*, that
rows survive, and that the constraints the plan claims to install are actually enforced.
Every test works inside its own schema and drops it afterwards.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest

from .support import PG, col, kinds, schema, table

import diff

DSN = os.environ.get("BLOODFLOW_TEST_DSN", "")
PSQL = shutil.which("psql")


def psql(sql: str) -> str:
    """Run one session against the throwaway cluster and return stdout."""
    proc = subprocess.run(
        [PSQL or "psql", DSN, "-v", "ON_ERROR_STOP=1", "-q", "-t", "-A", "-X"],
        input=sql, text=True, capture_output=True,
    )
    if proc.returncode != 0:
        raise AssertionError(f"psql failed ({proc.returncode}):\n{proc.stderr.strip()}\n--- sql ---\n{sql}")
    return proc.stdout.strip()


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@unittest.skipUnless(DSN and PSQL, "set BLOODFLOW_TEST_DSN and install psql to run live PostgreSQL tests")
class LivePostgresTest(unittest.TestCase):
    counter = 0

    def setUp(self):
        type(self).counter += 1
        # PostgreSQL truncates identifiers past 63 bytes, so the name stays short.
        self.ns = f"d13_{self.counter}_{type(self).counter}"
        psql(f"CREATE SCHEMA {quoted(self.ns)}")
        self.addCleanup(psql, f"DROP SCHEMA IF EXISTS {quoted(self.ns)} CASCADE")

    def bootstrap(self, document: dict) -> None:
        """Create ``document`` inside the test schema by diffing it against nothing."""
        self.apply(diff.plan(schema(PG), document))

    def apply(self, changes) -> None:
        """Run a whole plan in one transaction, so a bad statement leaves nothing behind."""
        if not changes:
            return
        body = ";\n".join(str(c["sql"]).rstrip(";") for c in changes)
        psql(f"SET search_path = {quoted(self.ns)}, public;\nBEGIN;\n{body};\nCOMMIT;")

    def run_in_schema(self, sql: str) -> str:
        return psql(f"SET search_path = {quoted(self.ns)}, public;\n{sql}")

    # ---- catalog read-back ------------------------------------------------

    def text(self, value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    def column_types(self, relation: str) -> dict:
        rows = self.run_in_schema(
            "SELECT c.column_name, c.data_type, c.is_nullable, COALESCE(c.column_default, '')"
            " FROM information_schema.columns c"
            " WHERE c.table_schema = {} AND c.table_name = {} ORDER BY c.ordinal_position".format(
                self.text(self.ns), self.text(relation))
        )
        out = {}
        for line in rows.splitlines():
            name, data_type, nullable, default = line.split("|")
            out[name] = (data_type, nullable == "YES", default)
        return out

    def constraint_names(self, relation: str) -> list[str]:
        rows = self.run_in_schema(
            # contype filter: PostgreSQL 18 also lists NOT NULL in pg_constraint.
            "SELECT con.conname FROM pg_constraint con"
            " JOIN pg_namespace n ON n.oid = con.connamespace"
            " JOIN pg_class cl ON cl.oid = con.conrelid"
            f" WHERE n.nspname = {self.text(self.ns)} AND cl.relname = {self.text(relation)}"
            " AND con.contype IN ('p', 'f', 'u') ORDER BY con.conname"
        )
        return [line for line in rows.splitlines() if line]

    def index_names(self, relation: str) -> list[str]:
        rows = self.run_in_schema(
            "SELECT i.indexname FROM pg_indexes i"
            f" WHERE i.schemaname = {self.text(self.ns)} AND i.tablename = {self.text(relation)}"
            " ORDER BY i.indexname"
        )
        return [line for line in rows.splitlines() if line]

    # ---- behaviour --------------------------------------------------------

    def test_a_rename_heavy_migration_runs_in_the_emitted_order(self):
        before = schema(
            PG,
            table("users", [col("id", "serial", nullable=False), col("mail", "varchar(255)", nullable=False),
                            col("nick", "varchar(50)")], pk=["id"],
                  ix=[{"name": "uq_mail", "columns": ["mail"], "unique": True}]),
            table("post", [col("id", "integer", nullable=False), col("author_id", "integer", nullable=False),
                           col("title", "varchar(255)")], pk=["id"],
                  fk=[{"columns": ["author_id"], "references": {"table": "users", "columns": ["id"]}}]),
        )
        after = schema(
            PG,
            table("account", [col("id", "bigint", nullable=False), col("email", "varchar(320)", nullable=False),
                              col("display", "varchar(200)", nullable=False)], pk=["id"],
                  ix=[{"name": "uq_email", "columns": ["email"], "unique": True}]),
            table("article", [col("id", "integer", nullable=False), col("writer_id", "bigint", nullable=False),
                              col("title", "varchar(255)")], pk=["id"],
                  fk=[{"columns": ["writer_id"], "references": {"table": "account", "columns": ["id"]},
                       "onDelete": "cascade"}]),
        )
        self.bootstrap(before)
        self.run_in_schema(
            "INSERT INTO users (id, mail, nick) VALUES (1, 'a@x', 'ada'), (2, 'b@x', 'bob');"
            "INSERT INTO post (id, author_id, title) VALUES (10, 1, 'hello'), (11, 2, 'world');"
        )
        changes = diff.plan(before, after, renames={
            "tables": {"users": "account", "post": "article"},
            "columns": {"account": {"mail": "email", "nick": "display"},
                        "article": {"author_id": "writer_id"}},
        })
        self.assertIn("drop_foreign_key", kinds(changes))
        self.apply(changes)

        self.assertEqual(
            self.run_in_schema("SELECT id, email, display FROM account ORDER BY id"),
            "1|a@x|ada\n2|b@x|bob",
        )
        self.assertEqual(self.column_types("account")["id"][0], "bigint")
        self.assertEqual(self.column_types("article")["writer_id"][0], "bigint")
        self.assertEqual(self.column_types("account")["display"], ("character varying", False, ""))
        # The names the plan derives are the names the server holds, not the pre-rename ones.
        # ``uq_email`` is a plain unique index, so it shows up under indexes, not constraints.
        self.assertEqual(self.constraint_names("account"), ["account_pkey"])
        self.assertEqual(self.constraint_names("article"), ["article_pkey", "article_writer_id_fkey"])
        # ``account_pkey`` is the index behind the key: it followed the renamed constraint.
        self.assertEqual(self.index_names("account"), ["account_pkey", "uq_email"])

    def test_a_detached_key_leaves_the_rows_alone_and_comes_back_enforcing(self):
        parent = table("account", [col("id", "integer", nullable=False)], pk=["id"])
        child = table("post", [col("id", "integer", nullable=False), col("author_id", "integer", nullable=False)],
                      pk=["id"],
                      fk=[{"columns": ["author_id"], "references": {"table": "account", "columns": ["id"]}}])
        after_child = table("post", [col("id", "integer", nullable=False), col("author_id", "bigint", nullable=False)],
                            pk=["id"],
                            fk=[{"columns": ["author_id"], "references": {"table": "account", "columns": ["id"]},
                                 "onDelete": "cascade"}])
        after_parent = table("account", [col("id", "bigint", nullable=False)], pk=["id"])
        self.bootstrap(schema(PG, parent, child))
        self.run_in_schema("INSERT INTO account (id) VALUES (7); INSERT INTO post (id, author_id) VALUES (1, 7);")
        changes = diff.plan(schema(PG, parent, child), schema(PG, after_parent, after_child))
        detach = next(i for i, c in enumerate(changes) if c["kind"] == "drop_foreign_key")
        re_add = next(i for i, c in enumerate(changes) if c["kind"] == "add_foreign_key")
        self.assertLess(detach, re_add)
        self.apply(changes)
        self.assertEqual(self.run_in_schema("SELECT author_id FROM post WHERE id = 1"), "7")
        with self.assertRaises(AssertionError):  # the key is back and the server enforces it
            self.run_in_schema("INSERT INTO post (id, author_id) VALUES (2, 999)")
        self.run_in_schema("DELETE FROM account WHERE id = 7")
        # The only post row pointed at the account that was just deleted, and cascade removed it.
        self.assertEqual(self.run_in_schema("SELECT count(*) FROM post"), "0", "ON DELETE CASCADE took effect")

    def test_a_table_created_by_the_plan_holds_data_and_keys(self):
        after = schema(
            PG,
            table("account", [col("id", "integer", nullable=False), col("email", "text", nullable=False)],
                  pk=["id"], ix=[{"name": "uq_email", "columns": ["email"], "unique": True}]),
            table("session", [col("token", "varchar(40)", nullable=False), col("owner", "integer", nullable=False),
                              col("created", "timestamp")], pk=["token"],
                  fk=[{"columns": ["owner"], "references": {"table": "account", "columns": ["id"]}}],
                  ix=[{"name": "ix_created", "columns": ["created"], "where": "created IS NOT NULL"}]),
        )
        self.apply(diff.plan(schema(PG), after))
        self.run_in_schema("INSERT INTO account (id, email) VALUES (1, 'a@x');"
                           "INSERT INTO session (token, owner) VALUES ('t', 1)")
        self.assertEqual(self.constraint_names("session"), ["session_owner_fkey", "session_pkey"])
        with self.assertRaises(AssertionError):
            self.run_in_schema("INSERT INTO account (id, email) VALUES (2, 'a@x')")
        with self.assertRaises(AssertionError):
            self.run_in_schema("INSERT INTO session (token, owner) VALUES ('u', 42)")

    def test_dropping_a_parent_detaches_the_child_before_the_drop(self):
        parent = table("account", [col("id", "integer", nullable=False)], pk=["id"])
        child = table("post", [col("id", "integer", nullable=False), col("author_id", "integer")], pk=["id"],
                      fk=[{"columns": ["author_id"], "references": {"table": "account", "columns": ["id"]}}])
        self.bootstrap(schema(PG, parent, child))
        self.run_in_schema("INSERT INTO account (id) VALUES (1); INSERT INTO post (id, author_id) VALUES (1, 1);")
        changes = diff.plan(schema(PG, parent, child), schema(PG, child))
        self.assertEqual(kinds(changes), ["drop_foreign_key", "drop_table"])
        self.apply(changes)
        self.assertEqual(self.run_in_schema("SELECT author_id FROM post"), "1")

    def test_an_un_backfilled_required_column_fails_and_leaves_the_schema_untouched(self):
        """The plan warns instead of inventing values, so running it blind must be recoverable."""
        before = schema(PG, table("users", [col("id", "integer", nullable=False), col("mail", "text")], pk=["id"]))
        after = schema(PG, table("users", [col("id", "integer", nullable=False), col("mail", "text"),
                                           col("handle", "varchar(20)", nullable=False)], pk=["id"]))
        self.bootstrap(before)
        self.run_in_schema("INSERT INTO users (id, mail) VALUES (1, 'a@x')")
        changes = diff.plan(before, after)
        warned = [c for c in changes if "backfill" in c["reason"]]
        self.assertTrue(warned, [c["reason"] for c in changes])
        self.assertEqual(warned[0]["kind"], "add_column")
        with self.assertRaises(AssertionError):
            self.apply(changes)
        self.assertEqual(
            self.run_in_schema("SELECT column_name FROM information_schema.columns"
                               " WHERE table_schema = {} AND table_name = 'users' ORDER BY ordinal_position".format(
                                   self.text(self.ns))),
            "id\nmail",
            "the plan runs in one transaction, so the failed statement cannot half-apply",
        )

    def test_auto_increment_moves_between_spellings_without_losing_rows(self):
        plain = table("log", [col("id", "bigint", nullable=False), col("msg", "text")], pk=["id"])
        serial = table("log", [col("id", "bigint", nullable=False, auto=True), col("msg", "text")], pk=["id"])
        self.bootstrap(schema(PG, plain))
        self.run_in_schema("INSERT INTO log (id, msg) VALUES (5, 'old')")
        self.apply(diff.plan(schema(PG, plain), schema(PG, serial)))
        self.assertTrue(self.column_types("log")["id"][2], f"default: {self.column_types('log')}")
        self.assertEqual(self.run_in_schema("INSERT INTO log (msg) VALUES ('new') RETURNING id"), "6")
        self.apply(diff.plan(schema(PG, serial), schema(PG, plain)))
        self.assertEqual(self.column_types("log")["id"][2], "")
        self.assertEqual(self.run_in_schema("SELECT msg FROM log ORDER BY id"), "old\nnew")

    def test_a_new_unique_constraint_rejects_the_duplicate_it_exists_to_stop(self):
        before = schema(PG, table("users", [col("id", "integer", nullable=False), col("email", "text")], pk=["id"]))
        after = schema(PG, table("users", [col("id", "integer", nullable=False), col("email", "text")], pk=["id"],
                                 ix=[{"name": "uq_email", "columns": ["email"], "unique": True}]))
        self.bootstrap(before)
        self.run_in_schema("INSERT INTO users (id, email) VALUES (1, 'a@x')")
        self.apply(diff.plan(before, after))
        with self.assertRaises(AssertionError):
            self.run_in_schema("INSERT INTO users (id, email) VALUES (2, 'a@x')")

    def test_narrowing_a_type_keeps_the_values_that_fit(self):
        before = schema(PG, table("t", [col("id", "integer", nullable=False), col("code", "varchar(200)")],
                                  pk=["id"]))
        after = schema(PG, table("t", [col("id", "integer", nullable=False), col("code", "varchar(8)")], pk=["id"]))
        self.bootstrap(before)
        self.run_in_schema("INSERT INTO t (id, code) VALUES (1, 'abc')")
        changes = diff.plan(before, after)
        self.assertTrue(any(c["destructive"] for c in changes))
        self.apply(changes)
        self.assertEqual(self.column_types("t")["code"][0], "character varying")
        self.assertEqual(self.run_in_schema("SELECT code FROM t"), "abc")


if __name__ == "__main__":
    unittest.main()
