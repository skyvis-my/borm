"""Declared SQL types -> logical types -> Blood shapes.

The rule under test is the one in the module docstring: an unlisted type stops the build rather than
becoming a quiet `str`. `--on-unknown text` is the opt-in escape hatch, and it says so in a warning.
"""

from __future__ import annotations

import unittest

from support import DiagnosticList, T, codes_of


class Resolving(unittest.TestCase):
    def resolve(self, raw, where="column t.c", **kw):
        diags = DiagnosticList()
        logical = T.resolve(raw, diags, where=where, **kw)
        return logical, diags

    def variant(self, raw, **kw):
        logical, diags = self.resolve(raw, **kw)
        self.assertTrue(diags.ok, diags.render_text())
        return logical.variant

    def test_each_family_has_one_blood_shape(self):
        cases = {
            "smallint": ("SmallInt", "i64"),
            "int2": ("SmallInt", "i64"),
            "integer": ("Integer", "i64"),
            "int4": ("Integer", "i64"),
            "bigint": ("BigInt", "i64"),
            "int8": ("BigInt", "i64"),
            "boolean": ("Boolean", "bool"),
            "real": ("Real", "f64"),
            "double precision": ("DoublePrecision", "f64"),
            "text": ("Text", "str"),
            "varchar": ("Text", "str"),
            "character varying": ("Text", "str"),
            "citext": ("Text", "str"),
            "bytea": ("Blob", "Vec<u8>"),
            "date": ("Date", "str"),
            "timestamp": ("Timestamp", "str"),
            "timestamp without time zone": ("Timestamp", "str"),
            "timestamptz": ("TimestampWithZone", "str"),
            "uuid": ("Uuid", "str"),
            "jsonb": ("Json", "str"),
        }
        for raw, (variant, blood) in cases.items():
            logical, diags = self.resolve(raw)
            self.assertEqual((logical.variant, logical.blood), (variant, blood), raw)
            self.assertTrue(diags.ok, raw)

    def test_serials_are_integers_that_the_database_fills(self):
        self.assertEqual(self.variant("serial"), "Integer")
        self.assertEqual(self.variant("bigserial"), "BigInt")

    def test_case_and_extra_space_do_not_matter(self):
        for raw in ("BIGINT", "  bigint ", "BigINT"):
            self.assertEqual(self.variant(raw), "BigInt", raw)

    def test_a_size_modifier_the_type_can_use_is_silent(self):
        logical, diags = self.resolve("varchar(32)")
        self.assertEqual(logical.variant, "Text")
        self.assertEqual(codes_of(diags), [])

    def test_a_size_modifier_on_a_number_that_cannot_use_one_is_a_warning(self):
        for raw, blood in (("integer(11)", "i64"), ("bigint(20)", "i64"),
                           ("boolean(2)", "bool")):
            logical, diags = self.resolve(raw)
            self.assertEqual(codes_of(diags), ["ignored_modifier"], raw)
            self.assertEqual(logical.blood, blood, raw)

    def test_decimal_keeps_precision_and_scale(self):
        logical, diags = self.resolve("numeric(10,2)")
        self.assertEqual(logical.variant, "Decimal")
        self.assertEqual(logical.params, (("precision", "10"), ("scale", "2")))
        self.assertEqual(codes_of(diags), [])
        self.assertEqual(self.resolve("decimal(10,2)")[0].params,
                         (("precision", "10"), ("scale", "2")))
        self.assertEqual(self.resolve("numeric")[0].params,
                         (("precision", "0"), ("scale", "0")))
        self.assertEqual(self.resolve("numeric(8)")[0].params,
                         (("precision", "8"), ("scale", "0")))

    def test_an_unknown_type_stops_the_build_by_default(self):
        logical, diags = self.resolve("widget")
        self.assertEqual(codes_of(diags), ["unsupported_type"])
        self.assertEqual(logical.variant, "Other")
        self.assertIn("supported:", diags.items[0].hint)

    def test_the_opt_in_maps_unknown_to_text_and_says_so(self):
        logical, diags = self.resolve("widget", on_unknown="text")
        self.assertEqual(logical.blood, "str")
        self.assertEqual(codes_of(diags), ["mapped_unknown_type"])

    def test_a_type_waiting_on_a_codec_says_which_scope_owes_it(self):
        for raw in ("interval", "time", "money"):
            _, diags = self.resolve(raw)
            self.assertEqual(codes_of(diags), ["unsupported_type"], raw)
            self.assertIn("scope 8", diags.items[0].hint, raw)

    def test_a_type_that_could_map_to_text_says_how_to_narrow_it(self):
        for raw in ("inet", "macaddr", "xml", "tsvector"):
            _, diags = self.resolve(raw)
            self.assertEqual(codes_of(diags), ["unsupported_type"], raw)
            self.assertTrue(diags.items[0].hint, raw)

    def test_arrays_are_refused_even_with_the_escape_hatch(self):
        for on_unknown in ("error", "text"):
            _, diags = self.resolve("integer[]", on_unknown=on_unknown)
            self.assertEqual(codes_of(diags), ["unsupported_type"], on_unknown)

    def test_an_empty_declaration_is_a_missing_type_not_an_unknown_one(self):
        for raw in ("", "   ", None):
            _, diags = self.resolve(raw)
            self.assertEqual(codes_of(diags), ["missing_type"], repr(raw))

    def test_where_names_the_thing_being_typed(self):
        _, diags = self.resolve("widget", where="parameter age")
        self.assertEqual(diags.items[0].message, "parameter age declares unsupported type 'widget'")


class Emitting(unittest.TestCase):
    def logical(self, raw, **kw):
        return T.resolve(raw, DiagnosticList(), where="column t.c", **kw)

    def test_a_logical_type_writes_its_own_blood_expression(self):
        self.assertEqual(self.logical("bigint").expr, "LogicalType.BigInt")
        self.assertEqual(self.logical("numeric(10,2)").expr,
                         "LogicalType.Decimal { precision: 10, scale: 2 }")

    def test_nullable_wraps_and_the_methods_follow(self):
        text = self.logical("text")
        self.assertEqual(T.blood_type(text, False), "str")
        self.assertEqual(T.blood_type(text, True), "Option<str>")
        self.assertEqual(T.read_method(text, False), "text_at")
        self.assertEqual(T.read_method(text, True), "opt_text_at")
        self.assertEqual(T.push_method(text, False), "push_text")
        self.assertEqual(T.push_method(text, True), "push_opt_text")
        blob = self.logical("bytea")
        self.assertEqual(T.blood_type(blob, True), "Option<Vec<u8>>")
        self.assertEqual(T.push_method(blob, False), "push_bytes")

    def test_values_are_wrapped_in_the_variant_the_row_reads(self):
        self.assertEqual(T.value_expr(self.logical("uuid"), "v"), 'Value.Text { v: v }')
        self.assertEqual(T.value_expr(self.logical("int8"), "v"), "Value.I64 { v: v }")
        self.assertEqual(T.value_expr(self.logical("bool"), "v"), "Value.Bool { v: v }")
        self.assertEqual(T.value_expr(self.logical("bytea"), "v"), "Value.Bytes { v: v }")

    def test_a_name_that_is_not_a_known_type_carries_its_own_spelling(self):
        self.assertEqual(self.logical("widget", on_unknown="text").expr,
                         'LogicalType.Other { name: "widget" }')


class Agreeing(unittest.TestCase):
    def test_identical_types_agree(self):
        a = self.logical("bigint")
        self.assertTrue(T.accepts(a, self.logical("int8")))

    def test_integer_widths_are_interchangeable(self):
        small = self.logical("smallint")
        big = self.logical("bigint")
        self.assertTrue(T.accepts(small, big))
        self.assertTrue(T.accepts(big, small))

    def test_floats_are_interchangeable_but_not_across_kinds(self):
        self.assertTrue(T.accepts(self.logical("real"), self.logical("double precision")))
        self.assertFalse(T.accepts(self.logical("bigint"), self.logical("double precision")))
        self.assertFalse(T.accepts(self.logical("text"), self.logical("bigint")))

    def test_decimal_scale_is_a_real_difference(self):
        wide = self.logical("numeric(10,2)")
        narrow = self.logical("numeric(10,3)")
        self.assertTrue(T.accepts(wide, self.logical("numeric(10,2)")))
        self.assertFalse(T.accepts(wide, narrow))

    def logical(self, raw):
        return T.resolve(raw, DiagnosticList(), where="column t.c")


if __name__ == "__main__":
    unittest.main()
