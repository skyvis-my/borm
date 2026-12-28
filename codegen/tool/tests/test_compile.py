"""What the compiler says when an input cannot be honoured, and whether it says it usefully.

Each case asserts the code and the sentence, and where the tool can, the position inside the query's
own SQL text. A whole-entry problem needs no offset; a column the user can point at does, so both are
pinned. Several cases exist because one diagnostic used to hide the next: the compiler stops at the
first unfixable thing, which is only kind if what it reported is the *reason*.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from support import DiagnosticList, E, M, compile_sql, declared, param, table, users_table

POSTS = table("posts", "id bigint", "uid bigint", "title varchar", "body text null",
              "score double precision", "status text null", "created_at timestamp")
TAGS = table("tags", "id integer", "name citext")
POST_TAGS = table("post_tags", "post_id bigint", "tag_id integer")
ALL = (users_table(), POSTS, TAGS, POST_TAGS)


class Case(unittest.TestCase):
    def compile(self, sql, *, tables=ALL, params=None, columns=None, name="q"):
        return compile_sql(sql, tables=tables, params=params, columns=columns, name=name)

    def codes(self, diags):
        return [d.code for d in diags.items]

    def error_codes(self, diags):
        return [d.code for d in diags.errors]

    def one(self, diags, code):
        found = [d for d in diags.items if d.code == code]
        self.assertEqual(len(found), 1, f"{code} in {self.codes(diags)}")
        return found[0]

    def emit(self, cq, group="blog"):
        diags = DiagnosticList()
        text, _ = E.emit_query(group, cq, "inline.json", M.Source("inline.json", ""), diags)
        return text, diags


class Parameters(Case):
    def test_a_slot_above_the_declaration_says_what_does_exist(self):
        _, diags = self.compile("SELECT id FROM users WHERE age = $3",
                                params=[param("age", "integer")])
        self.assertIn("extra_placeholder", self.error_codes(diags))
        item = self.one(diags, "extra_placeholder")
        self.assertIn("slot 3", item.message)
        self.assertEqual(item.hint, "declared parameters: $1 age")

    def test_an_empty_declaration_says_how_to_add_one(self):
        _, diags = self.compile("SELECT id FROM users WHERE age = $1")
        self.assertEqual(self.one(diags, "extra_placeholder").hint,
                         'declare it: "params": [{"name": "...", "type": "..."}]')

    def test_a_declared_parameter_nobody_references_is_unused(self):
        _, diags = self.compile("SELECT id FROM users WHERE age = $1",
                                params=[param("age", "integer"), param("email", "text")])
        item = self.one(diags, "unused_parameter")
        self.assertIn("email", item.message)
        self.assertIn("never references it", item.message)

    def test_slot_zero_is_a_different_mistake_than_too_many(self):
        _, diags = self.compile("SELECT id FROM users WHERE age = $0",
                                params=[param("age", "integer")])
        self.assertIn("zero_slot", self.error_codes(diags))
        self.assertIn("numbered from 1", self.one(diags, "zero_slot").hint)

    def test_a_repeated_slot_is_allowed_and_counts_once(self):
        cq, diags = self.compile("SELECT id FROM users WHERE age > $1 OR age < $1",
                                 params=[param("age", "integer")])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual(len(cq.params), 1)

    def test_a_bare_mark_after_a_numbered_one_is_not_unused(self):
        cq, diags = self.compile("SELECT id FROM users WHERE age > ?1 AND email = ?",
                                 params=[param("age", "integer"), param("email", "text")])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual(cq.pg_sql, "SELECT id FROM users WHERE age > $1 AND email = $2")

    def test_mixing_the_two_families_is_refused(self):
        _, diags = self.compile("SELECT id FROM users WHERE age > $1 AND email = ?",
                                params=[param("age", "integer"), param("email", "text")])
        self.assertEqual(self.error_codes(diags), ["mixed_placeholder_style"])

    def test_params_must_be_a_list(self):
        diags = DiagnosticList()
        sql = "SELECT id FROM users WHERE age = $1"
        M.compile_query({"name": "q", "sql": sql, "params": {"age": "integer"}, "columns": None},
                        list(ALL), M.Source("inline.blood", sql), diags)
        self.assertIn("bad_param_list", self.codes(diags))

    def test_a_parameter_entry_that_is_neither_form(self):
        _, diags = self.compile("SELECT id FROM users WHERE age = $1", params=[["age", "int"]])
        self.assertIn("bad_param", self.codes(diags))

    def test_an_unnamed_parameter_is_numbered_in_the_complaint(self):
        _, diags = self.compile("SELECT id FROM users WHERE age = $1", params=[{"type": "integer"}])
        item = self.one(diags, "missing_param_name")
        self.assertIn("parameter 1", item.message)
        self.assertTrue(item.hint)

    def test_two_parameters_cannot_share_a_name(self):
        _, diags = self.compile("SELECT id FROM users WHERE age = $1",
                                params=[param("x", "integer"), param("x", "text")])
        self.assertEqual(self.error_codes(diags), ["duplicate_param"])

    def test_a_colon_separated_shorthand_declares_a_parameter(self):
        cq, diags = self.compile("SELECT id FROM users WHERE age = $1", params=["age:integer"])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual(cq.params[0].name, "age")
        self.assertEqual(cq.params[0].logical.variant, "Integer")

    def test_a_bad_parameter_type_names_the_parameter(self):
        _, diags = self.compile("SELECT id FROM users WHERE age = $1",
                                params=[param("age", "widget")])
        self.assertEqual(self.error_codes(diags), ["unsupported_type"])
        self.assertIn("parameter q.age", self.one(diags, "unsupported_type").message)


class Scope(Case):
    def test_a_table_that_was_never_declared_lists_the_ones_that_were(self):
        _, diags = self.compile("SELECT users.id FROM customers users")
        item = self.one(diags, "unresolved_table")
        self.assertEqual(item.severity, "warning")
        self.assertIn("customers", item.message)
        self.assertIn("users", item.hint)

    def test_a_join_condition_is_not_read_as_more_tables(self):
        cq, diags = self.compile("SELECT users.id FROM users JOIN post_tags "
                                 "ON post_id = users.id")
        self.assertEqual(self.codes(diags), [])
        self.assertEqual([p.label for p in cq.projections], ["id"])

    def test_full_and_natural_joins_are_refused_with_the_reason(self):
        for sql, word in (("SELECT u.id FROM users u FULL JOIN posts p ON p.uid = u.id", "FULL"),
                          ("SELECT u.id FROM users u NATURAL JOIN posts p", "NATURAL")):
            _, diags = self.compile(sql)
            item = self.one(diags, "unsupported_join")
            self.assertIn(f"{word} JOIN", item.message, word)
            self.assertEqual(item.offset, sql.index(word), word)

    def test_an_aliased_subquery_puts_its_alias_in_scope(self):
        _, diags = self.compile("SELECT s.id FROM (SELECT id FROM users) s")
        self.assertEqual(self.error_codes(diags), ["unresolved_projection"])
        self.assertIn("s.id", diags.render_text())

    def test_declaring_the_type_is_enough_for_a_subquery_column(self):
        cq, diags = self.compile("SELECT s.id FROM (SELECT id FROM users) s",
                                 columns=[declared("id", "bigint")])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual([p.label for p in cq.projections], ["id"])

    def test_an_unaliased_subquery_says_so(self):
        _, diags = self.compile("SELECT id FROM (SELECT id FROM users)")
        self.assertIn("anonymous_subquery", self.codes(diags))
        self.assertIn("alias", self.one(diags, "anonymous_subquery").hint)

    def test_a_cte_alias_is_in_scope_but_its_columns_are_not(self):
        sql = "WITH recent AS (SELECT id FROM users) SELECT r.id FROM recent r"
        _, diags = self.compile(sql)
        self.assertEqual(self.error_codes(diags), ["unresolved_projection"])
        cq, diags = self.compile(sql, columns=[declared("id", "bigint")])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual([p.label for p in cq.projections], ["id"])

    def test_a_statement_without_a_select_list_stops(self):
        _, diags = self.compile("DELETE FROM users WHERE id = $1",
                                params=[param("id", "bigint")])
        self.assertEqual(self.error_codes(diags), ["no_select_list"])
        self.assertIn("scope 4", self.one(diags, "no_select_list").hint)

    def test_a_star_needs_something_to_expand(self):
        _, diags = self.compile("SELECT *")
        self.assertEqual(self.error_codes(diags), ["star_without_table"])

    def test_a_qualified_star_only_expects_its_own_alias(self):
        _, diags = self.compile("SELECT x.* FROM users u")
        self.assertEqual(self.error_codes(diags), ["unknown_table_alias"])


class Projections(Case):
    def test_a_column_in_no_table_suggests_the_closest_one(self):
        _, diags = self.compile("SELECT emial FROM users")
        item = self.one(diags, "unknown_column")
        self.assertIn("emial", item.message)
        self.assertIn("email", item.hint)
        self.assertEqual(item.offset, 7)

    def test_a_column_in_two_tables_is_ambiguous_not_guessed(self):
        _, diags = self.compile("SELECT id FROM users JOIN tags ON tags.name = users.email")
        item = self.one(diags, "ambiguous_column")
        self.assertIn("id", item.message)
        self.assertIn("qualify it", item.hint)
        self.assertEqual(len(item.related), 2)

    def test_an_expression_without_a_label_needs_an_alias(self):
        _, diags = self.compile("SELECT count(*) FROM users")
        item = self.one(diags, "unlabeled_projection")
        self.assertIn("count", item.message)
        self.assertIn("alias", item.hint)

    def test_an_alias_that_is_not_a_single_name_is_refused(self):
        for sql in ("SELECT id AS (1) FROM users", "SELECT a AS b AS c FROM users"):
            _, diags = self.compile(sql)
            self.assertEqual(self.error_codes(diags), ["bad_alias"], sql)

    def test_a_quoted_alias_keeps_its_text_for_the_driver_and_a_safe_field_name(self):
        cq, diags = self.compile('SELECT id AS "display name" FROM users')
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual(cq.projections[0].label, "display name")
        text, emit_diags = self.emit(cq)
        self.assertTrue(emit_diags.ok, emit_diags.render_text())
        self.assertIn("pub display_name: i64", text)
        self.assertIn('row.i64_at(0, "display name")', text)

    def test_a_projection_the_tool_cannot_type_has_to_be_declared(self):
        _, diags = self.compile("SELECT coalesce(bio, email) AS fallback FROM users")
        item = self.one(diags, "unresolved_projection")
        self.assertIn("fallback", item.message)
        self.assertIn("columns", item.hint)

    def test_declaring_the_type_is_enough_for_that_projection(self):
        cq, diags = self.compile("SELECT coalesce(bio, email) AS fallback FROM users",
                                 columns=[declared("fallback", "text", True)])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual(cq.projections[0].label, "fallback")
        self.assertTrue(cq.projections[0].nullable)

    def test_a_declared_column_that_matches_nothing_is_extra(self):
        _, diags = self.compile("SELECT id FROM users", columns=[declared("id", "bigint"),
                                                                declared("ghost", "bigint")])
        item = self.one(diags, "extra_declared_column")
        self.assertIn("ghost", item.message)
        self.assertEqual(item.hint, "the list projects 1 column(s)")

    def test_a_declared_type_that_disagrees_with_the_schema_is_named(self):
        _, diags = self.compile("SELECT age FROM users", columns=[declared("age", "text")])
        item = self.one(diags, "projection_type_mismatch")
        self.assertIn("age", item.message)
        self.assertIn("Integer", item.message)
        self.assertIn("Text", item.message)

    def test_integer_widths_are_not_a_disagreement(self):
        _, diags = self.compile("SELECT age FROM users", columns=[declared("age", "bigint")])
        self.assertEqual(self.codes(diags), [])

    def test_declared_nullability_the_schema_denies_is_a_conflict(self):
        _, diags = self.compile("SELECT id FROM users", columns=[declared("id", "bigint", True)])
        self.assertEqual(self.error_codes(diags), ["projection_nullability_mismatch"])

    def test_a_declared_type_only_entry_keeps_the_derived_nullability(self):
        cq, diags = self.compile("SELECT bio FROM users", columns=[{"name": "bio", "type": "text"}])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertTrue(cq.projections[0].nullable)

    def test_the_emitter_names_a_duplicated_projection_label(self):
        cq, _ = self.compile("SELECT id, id AS id FROM users")
        self.assertEqual([p.label for p in cq.projections], ["id", "id"])
        text, diags = self.emit(cq)
        self.assertIn("duplicate_projection_label", self.codes(diags))
        self.assertIn("id: row.i64_at(0, \"id\")?", text)
        self.assertIn("id_2: row.i64_at(1, \"id\")?", text)


class Nullability(Case):
    def by_table(self, cq):
        return {p.origin[0]: p for p in cq.projections}

    def test_a_left_join_makes_the_right_side_optional(self):
        cq, diags = self.compile("SELECT u.email, p.id FROM users u LEFT JOIN posts p "
                                 "ON p.uid = u.id")
        self.assertTrue(diags.ok, diags.render_text())
        self.assertFalse(self.by_table(cq)["users"].nullable)
        self.assertTrue(self.by_table(cq)["posts"].nullable)

    def test_a_right_join_makes_the_left_side_optional(self):
        cq, _ = self.compile("SELECT u.email, p.id FROM users u RIGHT JOIN posts p "
                             "ON p.uid = u.id")
        self.assertTrue(self.by_table(cq)["users"].nullable)
        self.assertFalse(self.by_table(cq)["posts"].nullable)

    def test_an_inner_join_changes_nothing(self):
        cq, diags = self.compile("SELECT u.email, p.id FROM users u JOIN posts p ON p.uid = u.id")
        self.assertTrue(diags.ok, diags.render_text())
        self.assertTrue(all(not p.nullable for p in cq.projections))

    def test_a_star_under_a_left_join_only_loosens_the_missing_side(self):
        cq, diags = self.compile("SELECT u.* FROM users u LEFT JOIN posts p ON p.uid = u.id")
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual([p.nullable for p in cq.projections],
                         [False, False, True, False, True])
        cq, _ = self.compile("SELECT p.* FROM users u LEFT JOIN posts p ON p.uid = u.id")
        self.assertTrue(all(p.nullable for p in cq.projections))

    def test_a_declared_nullable_column_is_optional_and_a_key_is_not(self):
        cq, _ = self.compile("SELECT id, email, bio FROM users")
        self.assertEqual([p.nullable for p in cq.projections], [False, False, True])

    def test_a_nullable_parameter_binds_an_optional_argument(self):
        cq, diags = self.compile("SELECT id FROM users WHERE bio = $1",
                                 params=[param("bio", "text", True)])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertTrue(cq.params[0].nullable)
        text, _ = self.emit(cq)
        self.assertIn("bio: Option<str>", text)


class Baking(Case):
    def test_both_forms_are_baked_from_one_input(self):
        cq, diags = self.compile("SELECT id FROM users WHERE age > $1 AND email = $2",
                                 params=[param("age", "integer"), param("email", "text")])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual(cq.pg_sql, cq.sql)
        self.assertEqual(cq.sqlite_sql,
                         "SELECT id FROM users WHERE age > ?1 AND email = ?2")

    def test_a_query_with_no_parameters_bakes_unchanged(self):
        cq, diags = self.compile("SELECT id FROM users")
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual(cq.pg_sql, cq.sql)
        self.assertEqual(cq.sqlite_sql, cq.sql)

    def test_text_survives_baking_untouched(self):
        cq, diags = self.compile("SELECT '$1' AS lit, id FROM users WHERE id = $1",
                                 params=[param("id", "bigint")],
                                 columns=[declared("lit", "text")])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertIn("'$1'", cq.pg_sql)
        self.assertIn("'$1'", cq.sqlite_sql)
        self.assertEqual(cq.pg_sql.count("$"), 2)


class Inputs(Case):
    """The JSON entry forms themselves, before any SQL is read.

    Table columns are `"name type [null]"` and parameters are `"name:type"`: two shorthands for two
    different readers, and each has to say so when it is fed the other one.
    """

    def load(self, payload, key="tables"):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        handle.write(payload if isinstance(payload, str) else json.dumps(payload))
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        diags = DiagnosticList()
        loaded = (M.load_tables if key == "tables" else M.load_queries)(handle.name, diags)
        return loaded[0], diags

    def test_the_object_form_and_the_shorthand_describe_the_same_column(self):
        short, _ = self.load([{"name": "users", "columns": ["bio text null"]}])
        long, _ = self.load([{"name": "users",
                              "columns": [{"name": "bio", "type": "text", "nullable": True}]}])
        self.assertEqual(short[0].columns, long[0].columns)

    def test_the_null_suffix_does_not_eat_a_type_that_ends_with_a_word(self):
        tables, diags = self.load([{"name": "logs", "columns": ["at timestamp without time zone",
                                                               "note text null"]}])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual([(c.logical.variant, c.nullable) for c in tables[0].columns],
                         [("Timestamp", False), ("Text", True)])

    def test_a_shorthand_column_needs_both_words(self):
        _, diags = self.load([{"name": "users", "columns": ["bio"]}])
        self.assertIn("bad_column", self.codes(diags))

    def test_the_entry_list_may_sit_under_its_own_key(self):
        wrapped, _ = self.load({"tables": [{"name": "users", "columns": ["id bigint"]}]})
        self.assertEqual([t.name for t in wrapped], ["users"])

    def test_a_file_that_is_neither_list_is_refused_instead_of_crashing(self):
        _, diags = self.load({"groups": []})
        self.assertEqual(self.codes(diags), ["bad_input_list"])
        self.assertIn('"tables"', diags.render_text())

    def test_a_table_declared_twice_would_emit_two_structs_with_one_name(self):
        _, diags = self.load([{"name": "users", "columns": ["id bigint"]},
                              {"name": "users", "columns": ["id bigint"]}])
        self.assertEqual(self.error_codes(diags), ["duplicate_table"])

    def test_a_query_name_used_twice_would_shadow_its_own_binder(self):
        _, diags = self.load([{"name": "q", "sql": "SELECT id FROM users"},
                              {"name": "q", "sql": "SELECT email FROM users"}], key="queries")
        self.assertEqual(self.error_codes(diags), ["duplicate_query"])

    def test_a_file_that_is_not_json_names_the_file(self):
        _, diags = self.load("{ not json at all")
        self.assertEqual(self.codes(diags), ["bad_json"])
        self.assertIn(".json", diags.render_text())

    def test_a_missing_file_is_a_diagnostic_not_a_traceback(self):
        diags = DiagnosticList()
        tables, src = M.load_tables(os.path.join(tempfile.gettempdir(), "definitely-not-here.json"),
                                    diags)
        self.assertEqual((tables, src), ([], None))
        self.assertEqual(self.codes(diags), ["missing_file"])


class Positions(Case):
    def test_an_offset_diagnostic_reports_a_line_and_column_inside_the_sql(self):
        sql = "SELECT id,\n       ghost,\n       email\nFROM users"
        _, diags = self.compile(sql)
        item = self.one(diags, "unknown_column")
        self.assertEqual(item.location()[1:], (2, 8))

    def test_the_rendered_form_puts_the_caret_under_the_word(self):
        sql = "SELECT id, ghost FROM users"
        _, diags = self.compile(sql)
        lines = diags.render_text().splitlines()
        shown = next(line for line in lines if "| " in line and "ghost" in line)
        caret = next(line for line in lines if line.endswith("^"))
        self.assertEqual(shown.index("ghost"), caret.index("^"))

    def test_the_source_label_keeps_the_query_name_visible(self):
        _, diags = self.compile("SELECT emial FROM users", name="lookup")
        item = self.one(diags, "unknown_column")
        self.assertEqual(item.location()[0], "inline.blood (query 'lookup')")


if __name__ == "__main__":
    unittest.main()
