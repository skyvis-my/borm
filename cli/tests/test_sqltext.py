"""Statement splitting, checksums, migration file IO and the local risk scan."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cli import sqltext


class SplitTests(unittest.TestCase):
    def test_semicolons(self):
        self.assertEqual(["select 1", "select 2"], sqltext.split_statements("select 1; select 2;"))

    def test_breakpoint_markers(self):
        text = "create table a (id text);\n--> statement-breakpoint\ncreate table b (id text);"
        self.assertEqual(["create table a (id text)", "create table b (id text)"], sqltext.split_statements(text))

    def test_multiple_statements_inside_one_breakpoint_chunk(self):
        text = "select 1; select 2;\n--> statement-breakpoint\nselect 3;"
        self.assertEqual(["select 1", "select 2", "select 3"], sqltext.split_statements(text))

    def test_semicolon_inside_string_literal(self):
        self.assertEqual(["insert into t (v) values ('a;b')"],
                         sqltext.split_statements("insert into t (v) values ('a;b');"))

    def test_quoted_identifiers_and_escapes(self):
        self.assertEqual(['select "we;ird" from t'], sqltext.split_statements('select "we;ird" from t;'))
        self.assertEqual(["select 'it''s;fine'"], sqltext.split_statements("select 'it''s;fine';"))

    def test_comments_are_removed(self):
        text = "-- leading comment\nselect 1; /* block\ncomment */ select 2;"
        self.assertEqual(["select 1", "select 2"], sqltext.split_statements(text))

    def test_comment_only_input_yields_nothing(self):
        self.assertEqual([], sqltext.split_statements("-- just a note\n--> statement-breakpoint\n"))

    def test_dollar_quoted_bodies(self):
        text = ("create function f() returns text as $$ begin perform 1; end $$ language plpgsql; "
                "select 2;")
        self.assertEqual(["create function f() returns text as $$ begin perform 1; end $$ language plpgsql",
                          "select 2"], sqltext.split_statements(text, dialect="postgresql"))

    def test_split_rejects_non_strings(self):
        with self.assertRaises(TypeError):
            sqltext.split_statements(["select 1"])
        self.assertEqual([], sqltext.split_statements(None))


class RenderTests(unittest.TestCase):
    def test_render_sql_adds_semicolons_and_breakpoints(self):
        steps = [{"sql": "create table a (id text)"}, {"sql": "alter table a add column b text"}]
        text = sqltext.render_sql(steps, breakpoints=True, header=["generated", "dialect: sqlite"])
        self.assertEqual(
            "-- generated\n-- dialect: sqlite\n\ncreate table a (id text);\n\n--> statement-breakpoint\n\n"
            "alter table a add column b text;\n", text)

    def test_render_without_breakpoints(self):
        text = sqltext.render_sql(["select 1", "select 2"], breakpoints=False)
        self.assertEqual("select 1;\n\nselect 2;\n", text)

    def test_render_empty_plan_is_only_the_header(self):
        self.assertEqual("-- nothing\n", sqltext.render_sql([], header=["nothing"]))
        self.assertEqual("", sqltext.render_sql([]))

    def test_steps_with_several_statements_are_flattened(self):
        text = sqltext.render_sql([{"sql": "create table t (id text);\ncreate index i on t (id);"}],
                                  breakpoints=True)
        self.assertIn("--> statement-breakpoint", text)
        self.assertEqual(2, len(sqltext.split_statements(text)))

    def test_flatten_steps(self):
        self.assertEqual(["a", "b"], sqltext.flatten_steps(["a;", {"sql": "b"}]))
        self.assertEqual([], sqltext.flatten_steps([{"sql": ""}]))


class ChecksumTests(unittest.TestCase):
    def test_checksum_is_sha256_hex(self):
        import hashlib

        self.assertEqual(hashlib.sha256(b"select 1").hexdigest(), sqltext.checksum("select 1"))
        self.assertEqual(sqltext.checksum("select 1"), sqltext.checksum(b"select 1"))
        self.assertEqual(64, len(sqltext.checksum("x")))


class FileTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="bloodflow-sql-")
        self.root = Path(holder.name)
        self.addCleanup(holder.cleanup)

    def test_read_sql_files_are_ordered_and_annotated(self):
        (self.root / "0002_b.sql").write_text("select 2;\n", encoding="utf-8")
        (self.root / "0001_a.sql").write_text("select 1;\n--> statement-breakpoint\nselect 1.5;", encoding="utf-8")
        (self.root / "notes.md").write_text("ignored", encoding="utf-8")
        files = sqltext.read_sql_files(self.root)
        self.assertEqual(["0001_a.sql", "0002_b.sql"], [f["name"] for f in files])
        first = files[0]
        self.assertEqual("0001_a", first["stem"])
        self.assertEqual("0001_a", first["tag"])
        self.assertEqual(["select 1", "select 1.5"], first["statements"])
        self.assertEqual(sqltext.checksum(first["sql"]), first["checksum"])
        self.assertEqual(len(first["sql"].encode("utf-8")), first["bytes"])
        self.assertEqual([0, 1], [f["index"] for f in files])

    def test_missing_directory_is_empty(self):
        self.assertEqual([], sqltext.read_sql_files(self.root / "nope"))

    def test_write_and_read_roundtrip(self):
        target = self.root / "sub" / "0000_x.sql"
        text = sqltext.write_sql(target, [{"sql": "create table t (id text)"}], header=["h"])
        self.assertEqual(text, target.read_text(encoding="utf-8"))
        self.assertEqual([{"name": "0000_x.sql"}], [{"name": f["name"]} for f in sqltext.read_sql_files(target.parent)])

    def test_json_helpers(self):
        path = self.root / "doc.json"
        sqltext.write_json(path, {"a": 1})
        self.assertEqual({"a": 1}, sqltext.read_json(path))
        self.assertEqual("fallback", sqltext.read_json(self.root / "none.json", "fallback"))
        (self.root / "broken.json").write_text("{", encoding="utf-8")
        self.assertIsNone(sqltext.read_json(self.root / "broken.json"))


class NamingTests(unittest.TestCase):
    def test_next_tag(self):
        self.assertEqual("0000", sqltext.next_tag([]))
        self.assertEqual("0003", sqltext.next_tag(["0000_a.sql", "0002_b"]))
        self.assertEqual("0010", sqltext.next_tag([{"stem": "0009_x"}]))
        self.assertEqual("0001", sqltext.next_tag(["0000_a", "notes"]))
        self.assertEqual("00000004", sqltext.next_tag(["0003_a"], width=8))

    def test_slugify(self):
        self.assertEqual("add_orders", sqltext.slugify("Add Orders!"))
        self.assertEqual("v2_2", sqltext.slugify("v2 2"))
        self.assertEqual("add_orders_2", sqltext.slugify("Add Orders 2!!"))
        self.assertEqual("migration", sqltext.slugify(""))
        self.assertEqual("migration", sqltext.slugify("!!!"))

    def test_paths(self):
        self.assertEqual(Path("m/meta/_journal.json"), sqltext.journal_path("m"))
        self.assertEqual(Path("m/meta/checksums.json"), sqltext.checksum_path("m"))


class RiskTests(unittest.TestCase):
    def kinds(self, sql):
        return {risk["kind"]: risk["severity"] for risk in sqltext.risks(sql)}

    def test_destructive_hits(self):
        self.assertEqual("destructive", self.kinds("drop table users")["drop-table"])
        self.assertEqual("destructive", self.kinds("alter table t drop column c")["drop-column"])
        self.assertEqual("destructive", self.kinds("truncate table t")["truncate"])
        self.assertEqual("destructive", self.kinds("delete from t")["delete-all"])
        self.assertNotIn("delete-all", self.kinds("delete from t where id = 1"))

    def test_breaking_and_attention(self):
        self.assertEqual("breaking", self.kinds("alter table a rename to b")["rename"])
        self.assertEqual("breaking", self.kinds("drop index i")["drop-index"])
        self.assertEqual("attention", self.kinds("alter table t alter column c set data type bigint")["change-type"])
        self.assertEqual("attention", self.kinds("alter table t add column c text not null")["add-required-column"])
        self.assertNotIn("add-required-column", self.kinds("alter table t add column c text default 'x' not null"))
        self.assertEqual("attention", self.kinds("update t set a = 1")["update-all"])

    def test_clean_sql_has_no_risks(self):
        self.assertEqual([], sqltext.risks("create table t (id text)"))
        self.assertEqual([], sqltext.risks("select id from t where id = 1"))

    def test_statement_kind(self):
        self.assertEqual("create-table", sqltext.statement_kind("CREATE TABLE t (id text)"))
        self.assertEqual("create-index", sqltext.statement_kind("create unique index i on t (id)"))
        self.assertEqual("add-column", sqltext.statement_kind("alter table t\n  add column c text"))
        self.assertEqual("drop-table", sqltext.statement_kind("drop table if exists t"))
        self.assertEqual("query", sqltext.statement_kind("select 1"))
        self.assertEqual("other", sqltext.statement_kind("vacuum"))
        self.assertEqual("other", sqltext.statement_kind(""))

    def test_annotate_risk_accepts_dicts(self):
        annotated = sqltext.annotate_risk(["drop table t", {"sql": "select 1"}])
        self.assertEqual("drop-table", annotated[0]["kind"])
        self.assertEqual("destructive", annotated[0]["risks"][0]["severity"])
        self.assertEqual([], annotated[1]["risks"])

    def test_one_line(self):
        self.assertEqual("select a b", sqltext.one_line("select  a\n b"))
        self.assertTrue(sqltext.one_line("x" * 200, 20).endswith("…"))
        self.assertEqual(20, len(sqltext.one_line("x" * 200, 20)))


class ReadOnlyTests(unittest.TestCase):
    def test_allowed_statements(self):
        for sql in ("select 1", "WITH x as (select 1) select * from x", "EXPLAIN select 1",
                    "pragma table_info('t')", "  SELECT 1 ;"):
            self.assertTrue(sqltext.is_read_only_sql(sql), sql)

    def test_blocked_statements(self):
        for sql in ("", "   ", "insert into t values (1)", "update t set a=1", "drop table t",
                    "select 1; delete from t", "create table t (id text)"):
            self.assertFalse(sqltext.is_read_only_sql(sql), sql)

    def test_quote_ident(self):
        self.assertEqual('"a""b"', sqltext.quote_ident('a"b'))


if __name__ == "__main__":
    unittest.main()
