"""The build-time scanner: what counts as code, where the markers are, how slots are numbered.

`find_markers` and `number_slots` are deliberately dialect-agnostic, unlike the runtime
`bloodflow_codegen.scan_placeholders`, which only looks for the markers its dialect reads as
parameters. That split is the point of several tests here: one statement mixing `$n` and `?n` is
something the tool has to *see* in order to reject, while the runtime must not mistake the other
dialect's marker for a parameter. `test_output.py` pins that the two agree on everything emitted.
"""

from __future__ import annotations

import unittest

from support import S, compile_sql, users_table


class Regions(unittest.TestCase):
    def kinds(self, sql):
        return [(r.kind, sql[r.start:r.end]) for r in S.find_regions(sql)]

    def test_a_string_literal_is_data(self):
        self.assertEqual(self.kinds("SELECT 'hi' AS a"), [("string", "'hi'")])

    def test_a_doubled_quote_stays_inside_the_literal(self):
        self.assertEqual(self.kinds("SELECT 'it''s $1' AS a"), [("string", "'it''s $1'")])

    def test_a_quoted_identifier_is_data_too(self):
        self.assertEqual(self.kinds('SELECT "Order" FROM "t"'),
                         [("ident", '"Order"'), ("ident", '"t"')])

    def test_backticks_quote_like_identifiers(self):
        self.assertEqual(self.kinds("SELECT `a b` FROM t"), [("ident", "`a b`")])

    def test_a_line_comment_stops_at_the_newline(self):
        sql = "SELECT 1 -- $9\nFROM t"
        self.assertEqual(self.kinds(sql), [("comment", "-- $9")])
        self.assertEqual([m.number for m in S.find_markers(sql)], [])

    def test_block_comments_nest(self):
        sql = "SELECT /* a /* b */ c */ $1"
        self.assertEqual(self.kinds(sql), [("comment", "/* a /* b */ c */")])
        self.assertEqual([m.number for m in S.find_markers(sql)], [1])

    def test_an_unterminated_block_comment_runs_to_the_end(self):
        self.assertEqual([m.number for m in S.find_markers("SELECT $1 /* open")], [1])
        self.assertEqual(S.find_markers("SELECT /* open $1"), [])

    def test_dollar_quoted_bodies_are_data(self):
        for sql in ("SELECT $$ $1 $$ AS a", "SELECT $tag$ $1 $tag$ AS a"):
            self.assertEqual([r.kind for r in S.find_regions(sql)], ["dstring"], sql)
            self.assertEqual(S.find_markers(sql), [], sql)

    def test_a_marker_is_not_a_dollar_tag(self):
        self.assertEqual(S.find_regions("SELECT $1"), [])

    def test_the_mask_is_the_same_length_and_keeps_newlines(self):
        sql = "SELECT 'a\nb' AS x\nFROM t"
        masked = S.mask(sql)
        self.assertEqual(len(masked), len(sql))
        self.assertEqual(masked.count("\n"), 2)
        self.assertNotIn("b", masked)
        self.assertIn("\nFROM t", masked)


class Markers(unittest.TestCase):
    def numbers(self, sql):
        return [(m.style, m.number) for m in S.find_markers(sql)]

    def test_both_styles_are_seen_in_one_statement(self):
        self.assertEqual(self.numbers("SELECT $1, ?2"), [("dollar", 1), ("qmark", 2)])

    def test_a_bare_question_mark_has_no_number_yet(self):
        self.assertEqual(self.numbers("SELECT ?"), [("qmark", None)])

    def test_text_and_comments_hide_their_markers(self):
        sql = "SELECT '$1' AS a, body -- $2\nFROM t WHERE id = $3"
        self.assertEqual(self.numbers(sql), [("dollar", 3)])

    def test_a_dollar_after_an_identifier_continues_that_identifier(self):
        self.assertEqual(self.numbers("SELECT col$1 FROM t"), [])
        self.assertEqual(self.numbers("SELECT col$ 1 FROM t"), [])
        self.assertEqual(self.numbers("SELECT $1 FROM t"), [("dollar", 1)])

    def test_markers_are_reported_in_order_of_appearance(self):
        self.assertEqual([m.number for m in S.find_markers("WHERE b = $2 AND a = $1")], [2, 1])

    def test_a_multi_digit_slot_is_one_marker(self):
        self.assertEqual(self.numbers("SELECT $12, ?3"), [("dollar", 12), ("qmark", 3)])

    def test_marker_spans_only_its_own_bytes(self):
        sql = "WHERE a = ?12"
        mark = S.find_markers(sql)[0]
        self.assertEqual(sql[mark.start:mark.end], "?12")


class Slots(unittest.TestCase):
    def slots(self, sql):
        return S.number_slots(S.find_markers(sql))

    def test_bare_marks_count_up(self):
        self.assertEqual(self.slots("SELECT ?, ?, ?"), [1, 2, 3])

    def test_a_bare_mark_follows_the_highest_number_seen(self):
        self.assertEqual(self.slots("SELECT ?1, ?"), [1, 2])
        self.assertEqual(self.slots("SELECT ?3, ?"), [3, 4])

    def test_numbered_marks_keep_their_own_slots(self):
        self.assertEqual(self.slots("SELECT ?2, ?1"), [2, 1])
        self.assertEqual(self.slots("SELECT $3, $3"), [3, 3])

    def test_baking_replaces_only_the_markers(self):
        sql = "SELECT '$1' AS lit, id FROM t WHERE a = ? AND b = ?2"
        markers = S.find_markers(sql)
        slots = S.number_slots(markers)
        self.assertEqual(S.rewrite_markers(sql, markers, slots, "pg"),
                         "SELECT '$1' AS lit, id FROM t WHERE a = $1 AND b = $2")
        self.assertEqual(S.rewrite_markers(sql, markers, slots, "sqlite"),
                         "SELECT '$1' AS lit, id FROM t WHERE a = ?1 AND b = ?2")

    def test_the_two_baked_forms_reference_the_same_slots(self):
        sql = "SELECT ?2, ?"
        markers = S.find_markers(sql)
        slots = S.number_slots(markers)
        pg = S.rewrite_markers(sql, markers, slots, "pg")
        lite = S.rewrite_markers(sql, markers, slots, "sqlite")
        self.assertEqual(self.slots(pg), [2, 3])
        self.assertEqual(self.slots(lite), [2, 3])
        self.assertNotIn("$", lite)
        self.assertNotIn("?", pg)


class Structure(unittest.TestCase):
    def test_depths_are_the_depth_at_each_offset(self):
        sql = "SELECT coalesce(a, b), c"
        depth = S.depths(S.mask(sql))
        inner = sql.index(",")
        outer = sql.rindex(",")
        self.assertEqual([depth[0], depth[sql.index("(")], depth[sql.index("b")],
                          depth[inner], depth[sql.index(")")], depth[outer],
                          depth[sql.rindex("c")]],
                         [0, 1, 1, 1, 1, 0, 0])

    def test_split_only_on_top_level_commas(self):
        sql = "SELECT a, coalesce(b, c), d FROM t"
        masked = S.mask(sql)
        spans = S.top_level_split(masked, len("SELECT "), masked.index(" FROM"))
        self.assertEqual([sql[a:b] for a, b in spans], ["a", " coalesce(b, c)", " d"])

    def test_a_comma_inside_text_does_not_split(self):
        sql = "SELECT 'a,b', c"
        spans = S.top_level_split(S.mask(sql), len("SELECT "), len(sql))
        self.assertEqual([sql[a:b] for a, b in spans], ["'a,b'", " c"])

    def test_words_reports_depth_and_keeps_case(self):
        sql = "SELECT Count(x) FROM Users"
        masked = S.mask(sql)
        self.assertEqual([t.text for t in S.words(masked, sql, at_depth=0)],
                         ["SELECT", "Count", "FROM", "Users"])
        self.assertEqual([t.text for t in S.words(masked, sql, at_depth=1)], ["x"])

    def test_quoted_names_never_appear_as_words(self):
        sql = 'SELECT "Order" FROM t'
        self.assertEqual([t.text for t in S.words(S.mask(sql), sql)], ["SELECT", "FROM", "t"])

    def test_find_word_is_case_insensitive_at_a_depth(self):
        sql = "SELECT a FROM t JOIN u ON a = b"
        tokens = S.words(S.mask(sql), sql)
        self.assertEqual(S.find_word(tokens, "from").start, sql.index("FROM"))
        self.assertEqual(S.find_word(tokens, "join", depth=0).text, "JOIN")
        self.assertIsNone(S.find_word(tokens, "join", depth=3))
        self.assertIsNone(S.find_word(tokens, "where"))


class References(unittest.TestCase):
    def test_plain_qualified_and_three_part(self):
        self.assertEqual(S.parse_column_ref("id"), (None, "id"))
        self.assertEqual(S.parse_column_ref("u.id"), ("u", "id"))
        self.assertEqual(S.parse_column_ref("public.users.id"), ("users", "id"))

    def test_quoting_is_removed_and_doubled_quotes_survive(self):
        self.assertEqual(S.parse_column_ref('"Order"'), (None, "Order"))
        self.assertEqual(S.parse_column_ref('"a"."b""c"'), ("a", 'b"c'))

    def test_anything_that_is_not_a_name_is_refused(self):
        for text in ("", "count(*)", "a.", "1a", "a b", "$1", "a..b"):
            self.assertIsNone(S.parse_column_ref(text), text)

    def test_bare_ident_and_is_quoted(self):
        self.assertEqual(S.bare_ident("id"), "id")
        self.assertEqual(S.bare_ident('"Order"'), "Order")
        self.assertIsNone(S.bare_ident("a.b"))
        self.assertIsNone(S.bare_ident("1"))
        self.assertTrue(S.is_quoted('"a"'))
        self.assertFalse(S.is_quoted("a"))


class Tokens(unittest.TestCase):
    def test_a_marker_is_one_token_not_two_punctuation(self):
        self.assertEqual([t.kind for t in S.tokenize("WHERE a = $1 AND b = ?")],
                         ["word", "word", "punct", "marker", "word", "word", "punct", "marker"])

    def test_regions_keep_their_own_text(self):
        sql = "SELECT 'a', \"b\" -- x"
        toks = S.tokenize(sql)
        self.assertEqual([t.kind for t in toks], ["word", "string", "punct", "quoted", "string"])
        self.assertEqual([t.text for t in toks], ["SELECT", "'a'", ",", '"b"', "-- x"])

    def test_a_comment_is_one_data_token_so_its_words_are_gone(self):
        toks = S.tokenize("SELECT 1 -- from t\nFROM u")
        self.assertEqual([t.text for t in toks if t.kind == "word"],
                         ["SELECT", "1", "FROM", "u"])

    def test_an_identifier_may_absorb_a_dollar_digit(self):
        self.assertEqual([t.text for t in S.tokenize("SELECT col$1")], ["SELECT", "col$1"])

    def test_depth_rises_inside_parentheses(self):
        toks = S.tokenize("SELECT f(a, b), c")
        self.assertEqual([t.depth for t in toks if t.text == ","], [1, 0])

    def test_untokenize_returns_the_exact_source_span(self):
        sql = "SELECT a, b FROM t"
        toks = S.tokenize(sql)
        self.assertEqual(S.untokenize(toks[1:3], sql), "a,")
        self.assertEqual(S.untokenize([], sql), "")

    def test_column_path(self):
        def path(text):
            return S.column_path(S.tokenize(text))

        self.assertEqual(path("u.id"), ("u", "id"))
        self.assertEqual(path("id"), (None, "id"))
        self.assertEqual(path('"Order"."id"'), ("Order", "id"))
        self.assertIsNone(path("a + b"))
        self.assertIsNone(path(""))


class AgainstTheCompiler(unittest.TestCase):
    """The scanner's view and the compiler's baked output have to stay the same story."""

    def test_mixing_styles_is_refused_before_anything_is_baked(self):
        _, diags = compile_sql("SELECT $1, ?", tables=[users_table()],
                               params=[{"name": "a", "type": "text"},
                                       {"name": "b", "type": "text"}])
        self.assertEqual([d.code for d in diags.errors], ["mixed_placeholder_style"])

    def test_a_single_style_statement_bakes_the_same_slots_for_both_dialects(self):
        cq, diags = compile_sql("SELECT id FROM users WHERE age > ?1 AND bio = ?",
                                tables=[users_table()],
                                params=[{"name": "age", "type": "integer"},
                                        {"name": "bio", "type": "text", "nullable": True}])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual(cq.pg_sql, "SELECT id FROM users WHERE age > $1 AND bio = $2")
        self.assertEqual(cq.sqlite_sql, "SELECT id FROM users WHERE age > ?1 AND bio = ?2")

    def test_a_marker_in_text_is_not_a_slot_in_the_baked_output(self):
        cq, diags = compile_sql("SELECT id FROM users WHERE bio = '$1' AND age = $1",
                                tables=[users_table()],
                                params=[{"name": "age", "type": "integer"}])
        self.assertTrue(diags.ok, diags.render_text())
        self.assertEqual(S.number_slots(S.find_markers(cq.pg_sql)), [1])
        self.assertIn("'$1'", cq.pg_sql)


if __name__ == "__main__":
    unittest.main()
