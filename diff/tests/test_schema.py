"""Parser, normalisation and public API contract tests."""

from __future__ import annotations

import json
import unittest

from .support import PG, SQLITE, col, column, empty, literal, plan_dialect, schema, table

import diff
from diff.schema import Default, parse_schema
from diff.typenorm import canonical_type, emit_type, is_auto_increment, sqlite_affinity, type_change

MINIMAL = schema(SQLITE, table("user", [col("id", "integer", nullable=False, pk=True)]))


class ApiContractTest(unittest.TestCase):
    def test_plan_returns_dicts_with_the_three_required_keys(self):
        changes = diff.plan(
            empty(SQLITE),
            schema(SQLITE, table("user", [col("id", "integer", nullable=False, pk=True)])),
        )
        self.assertIsInstance(changes, list)
        for change in changes:
            self.assertIsInstance(change, dict)
            for key in ("sql", "destructive", "reason"):
                self.assertIn(key, change)
            self.assertIsInstance(change["sql"], str)
            self.assertIsInstance(change["destructive"], bool)
            self.assertIsInstance(change["reason"], str)
            self.assertTrue(change["reason"].strip(), "reasons must explain the statement")

    def test_result_is_json_serialisable(self):
        changes = plan_dialect(
            SQLITE,
            [table("a", [col("id", "integer", nullable=False, pk=True), col("v", "text")], pk=["id"])],
            [table("a", [col("id", "integer", nullable=False, pk=True)], pk=["id"])],
        )
        json.dumps(changes)

    def test_identical_schemas_produce_no_statements(self):
        self.assertEqual(diff.plan(MINIMAL, MINIMAL), [])
        self.assertEqual(diff.plan(MINIMAL, MINIMAL, renames="auto"), [])

    def test_plan_accepts_a_json_string_and_a_parsed_schema(self):
        from_text = diff.plan(json.dumps(MINIMAL), json.dumps(MINIMAL))
        from_object = diff.plan(parse_schema(MINIMAL), parse_schema(MINIMAL))
        self.assertEqual(from_text, [])
        self.assertEqual(from_object, [])

    def test_dialect_mismatch_is_rejected(self):
        with self.assertRaises(ValueError):
            diff.plan(schema(SQLITE, table("a", [col("id")])), schema(PG, table("a", [col("id")])))

    def test_output_is_deterministic(self):
        before = schema(
            PG,
            table("b", [col("id", "integer", nullable=False, pk=True), col("x", "text")], pk=["id"]),
            table("a", [col("id", "integer", nullable=False, pk=True)], pk=["id"]),
        )
        after = schema(
            PG,
            table("a", [col("id", "integer", nullable=False, pk=True), col("y", "text")], pk=["id"]),
            table("b", [col("id", "integer", nullable=False, pk=True)], pk=["id"], ix=[{"columns": ["id"]}]),
        )
        first = diff.plan(before, after)
        for _ in range(3):
            self.assertEqual(diff.plan(before, after), first)

    def test_phases_are_ordered_expand_backfill_contract(self):
        order = {phase: i for i, phase in enumerate(diff.PHASES)}
        changes = plan_dialect(
            PG,
            [table("a", [col("id", "integer", nullable=False, pk=True)], pk=["id"])],
            [table("a", [col("id", "integer", nullable=False, pk=True), col("n", "text", nullable=False)],
                   pk=["id"])],
        )
        phases = [c["phase"] for c in changes]
        self.assertEqual(phases, sorted(phases, key=order.get))
        self.assertIn("expand", phases)
        self.assertIn("contract", phases)

    def test_to_sql_emits_one_statement_per_change(self):
        changes = plan_dialect(
            SQLITE,
            [table("a", [col("id", "integer", nullable=False, pk=True)], pk=["id"])],
            [table("a", [col("id", "integer", nullable=False, pk=True), col("n", "text"),
                         col("m", "text", nullable=False, default=literal("x"))], pk=["id"])],
        )
        script = diff.to_sql(changes)
        self.assertEqual(len(changes), 2)
        self.assertEqual(script.count(";"), len(changes))
        self.assertIn("--> statement-breakpoint", script)
        self.assertFalse(any(chunk.strip().endswith(";;") for chunk in script.splitlines() if chunk.strip()))

    def test_summary_counts_statements(self):
        changes = plan_dialect(
            PG,
            [table("a", [col("id", "integer", nullable=False, pk=True), col("gone", "text")], pk=["id"])],
            [table("a", [col("id", "integer", nullable=False, pk=True)], pk=["id"])],
        )
        summary = diff.summary(changes)
        self.assertEqual(summary["statements"], len(changes))
        self.assertEqual(summary["destructive"], 1)
        self.assertEqual(summary["tables_affected"], ["a"])
        self.assertTrue(summary["destructive_statements"][0].startswith("ALTER TABLE"))

    def test_empty_before_schema_creates_everything(self):
        changes = diff.plan(
            empty(SQLITE),
            schema(
                SQLITE,
                table("parent", [col("id", "integer", nullable=False, pk=True)], pk=["id"]),
                table("child", [col("id", "integer", nullable=False, pk=True), col("p", "integer")],
                      pk=["id"], fk=[{"columns": ["p"], "references": {"table": "parent", "columns": ["id"]}}]),
            ),
        )
        self.assertEqual([c["kind"] for c in changes], ["create_table", "create_table"])
        self.assertFalse(any(c["destructive"] for c in changes))


class ParsingTest(unittest.TestCase):
    def test_column_shorthand_and_aliases(self):
        parsed = parse_schema(schema(
            SQLITE,
            table("t", ["id integer", {"name": "v", "type": "text", "notNull": True, "default": "0"}],
                  primaryKey={"name": "pk", "columns": ["id"]}),
        ))
        self.assertEqual(parsed.table("t").column("id").type, "integer")  # "id integer" shorthand
        column = parsed.table("t").column("v")
        self.assertEqual(column.type, "text")
        self.assertFalse(column.nullable)
        self.assertEqual(column.default, Default("expr", "0"))
        self.assertEqual(parsed.table("t").primary_key.name, "pk")

    def test_column_level_primary_key_and_unique(self):
        parsed = parse_schema(schema(SQLITE, table("t", [
            col("id", "integer", nullable=False, pk=True),
            col("email", "text", unique=True),
        ])))
        self.assertEqual(parsed.table("t").primary_key.columns, ("id",))
        self.assertTrue(parsed.table("t").indexes[0].unique)

    def test_index_aliases(self):
        parsed = parse_schema(schema(SQLITE, table("t", [
            col("id", "integer", nullable=False), col("a", "text"), col("b", "text"),
        ], ix=[["a", "b"], {"name": "uniq", "columns": [{"path": "a"}], "unique": True}])))
        names = [i.name for i in parsed.table("t").indexes]
        self.assertIn("uniq", names)
        self.assertIn("t_a_b_index", names)  # derived, deterministic

    def test_foreign_key_target_columns_are_inferred(self):
        parsed = parse_schema(schema(PG,
            table("p", [col("id", "integer", nullable=False, pk=True)], pk=["id"]),
            table("c", [col("p_id", "integer")], fk=[{"columns": ["p_id"], "references": {"table": "p"}}]),
        ))
        self.assertEqual(parsed.table("c").foreign_keys[0].ref_columns, ("id",))

    def test_referential_actions_are_normalised(self):
        parsed = parse_schema(schema(SQLITE,
            table("p", [col("id", "integer", nullable=False, pk=True)], pk=["id"]),
            table("c", [col("p_id", "integer")], fk=[{
                "columns": ["p_id"], "references": {"table": "p", "columns": ["id"]},
                "onDelete": "set null", "on_update": "CASCADE"}]),
        ))
        fk = parsed.table("c").foreign_keys[0]
        self.assertEqual((fk.on_delete, fk.on_update), ("SET NULL", "CASCADE"))

    def test_document_round_trips(self):
        original = schema(SQLITE,
            table("p", [col("id", "integer", nullable=False, pk=True), col("e", "text", nullable=False,
                          default={"literal": ""})], pk=["id"], ix=[{"name": "ix_e", "columns": ["e"], "unique": True}]),
            table("c", [col("id", "integer", nullable=False, pk=True), col("p_id", "integer")], pk=["id"],
                  fk=[{"name": "fk_p", "columns": ["p_id"], "references": {"table": "p", "columns": ["id"]},
                       "onDelete": "cascade"}]),
        )
        again = parse_schema(original).document()
        self.assertEqual(parse_schema(again), parse_schema(original))

    def test_unknown_dialect_is_rejected(self):
        with self.assertRaises(diff.SchemaError):
            parse_schema({"dialect": "mysql", "tables": []})

    def test_missing_dialect_is_rejected(self):
        with self.assertRaises(diff.SchemaError):
            parse_schema({"tables": []})

    def test_d1_and_pg_aliases_map_to_a_supported_dialect(self):
        self.assertEqual(parse_schema({"dialect": "d1", "tables": []}).dialect, SQLITE)
        self.assertEqual(parse_schema({"dialect": "pg", "tables": []}).dialect, PG)

    def test_duplicate_tables_and_columns_are_rejected(self):
        with self.assertRaises(diff.SchemaError):
            parse_schema(schema(SQLITE, table("t", [col("a")]), table("t", [col("a")])))
        with self.assertRaises(diff.SchemaError):
            parse_schema(schema(SQLITE, table("t", [col("a"), col("a")])))

    def test_unknown_column_references_are_rejected(self):
        for bad in (
            schema(SQLITE, table("t", [col("id")], pk=["nope"])),
            schema(SQLITE, table("t", [col("id")], ix=[{"columns": ["nope"]}])),
            schema(SQLITE, table("t", [col("id")], fk=[{"columns": ["nope"], "references": {"table": "t"}}])),
            schema(SQLITE,
                   table("p", [col("id", "integer", nullable=False)], pk=["id"]),
                   table("c", [col("p")], fk=[{"columns": ["p"], "references": {"table": "p", "columns": ["ghost"]}}])),
        ):
            with self.assertRaises(diff.SchemaError):
                parse_schema(bad)

    def test_injection_shaped_identifiers_are_rejected(self):
        for bad in (
            schema(SQLITE, table("t", [col("a"), col("a")])),
            schema(SQLITE, table('t"; DROP TABLE users; --', [col("id")])),
            schema(SQLITE, table("t", [col("b` c")])),
            schema(SQLITE, table("public.t", [col("id")])),
            schema(SQLITE, table("t", [col("a"), col("b")], ix=[{"name": "x'x", "columns": ["a"]}])),
        ):
            with self.assertRaises(diff.SchemaError):
                parse_schema(bad)

    def test_empty_table_and_missing_type_are_rejected(self):
        with self.assertRaises(diff.SchemaError):
            parse_schema(schema(SQLITE, table("t", [])))
        with self.assertRaises(diff.SchemaError):
            parse_schema(schema(SQLITE, table("t", [{"name": "a"}])))

    def test_autoincrement_needs_an_integer_type(self):
        with self.assertRaises(diff.SchemaError):
            parse_schema(schema(PG, table("t", [col("id", "text", auto=True)], pk=["id"])))
        with self.assertRaises(diff.SchemaError):
            parse_schema(schema(SQLITE, table("t", [col("id", "integer", auto=True), col("k", "integer")],
                                          pk=["k"])))

    def test_sqlite_autoincrement_needs_a_not_null_rowid_key(self):
        with self.assertRaises(diff.SchemaError):
            # A nullable column cannot be the rowid alias SQLite AUTOINCREMENT counts on.
            parse_schema(schema(SQLITE, table("t", [col("id", "integer", auto=True)], pk=["id"])))
        parsed = parse_schema(schema(SQLITE, table("t", [col("id", "integer", nullable=False, auto=True)],
                                            pk=["id"])))
        self.assertTrue(parsed.tables[0].columns[0].auto_increment)
        # PostgreSQL spells identity in the column, not in the key, so no key is required.
        parse_schema(schema(PG, table("t", [col("id", "integer", auto=True), col("k", "integer")], pk=["k"])))

    def test_autoincrement_survives_the_document_round_trip(self):
        document = schema(SQLITE, table("t", [col("id", "integer", nullable=False, auto=True)], pk=["id"]))
        parsed = parse_schema(document)
        self.assertEqual(parsed.document(), parse_schema(json.dumps(parsed.document())).document())
        self.assertTrue(parsed.tables[0].columns[0].auto_increment)

    def test_bad_default_shape_is_rejected(self):
        with self.assertRaises(diff.SchemaError):
            parse_schema(schema(SQLITE, table("t", [{"name": "a", "type": "text", "default": {"bogus": 1}}])))

    def test_literal_defaults_render_per_dialect(self):
        document = schema(SQLITE, table("t", [col("a", "text", default={"literal": "it's"}),
                                             col("b", "boolean", default={"literal": True}),
                                             col("c", "text", default={"expr": "CURRENT_TIMESTAMP"})]))
        parsed = parse_schema(document)
        columns = parsed.table("t").columns
        self.assertEqual(columns[0].default.sql(SQLITE), "'it''s'")
        self.assertEqual(columns[0].default.sql(PG), "'it''s'")
        self.assertEqual(columns[1].default.sql(SQLITE), "1")
        self.assertEqual(columns[1].default.sql(PG), "TRUE")
        self.assertEqual(columns[2].default.key, Default("expr", "CURRENT_TIMESTAMP").key)


class TypeNormTest(unittest.TestCase):
    def test_postgres_aliases_compare_equal(self):
        for source, target in [("int", "integer"), ("INT4", "Integer"), ("bool", "boolean"),
                               ("int8", "bigint"), ("float8", "double precision"),
                               ("character varying(30)", "varchar(30)"), ("DECIMAL(10, 2)", "numeric(10,2)")]:
            self.assertEqual(canonical_type(PG, source), canonical_type(PG, target), source)

    def test_sqlite_affinity_rule_is_the_documented_fallback(self):
        # SQLite's own substring rules, which the canonical form only falls back to.
        self.assertEqual(sqlite_affinity("VARYING CHARACTER(255)"), "TEXT")
        self.assertEqual(sqlite_affinity("MEDIUMINT"), "INTEGER")
        self.assertEqual(sqlite_affinity("DOUBLE"), "REAL")
        self.assertEqual(sqlite_affinity(""), "BLOB")
        self.assertEqual(sqlite_affinity("BOOLEAN"), "NUMERIC")
        self.assertEqual(sqlite_affinity("BYTEA"), "NUMERIC")

    def test_varchar_without_length_is_text(self):
        self.assertEqual(canonical_type(PG, "varchar"), "text")
        self.assertEqual(canonical_type(PG, "character varying(10)"), "varchar(10)")

    def test_sqlite_collapses_to_affinity(self):
        self.assertEqual(canonical_type(SQLITE, "VARCHAR(255)"), "TEXT")
        self.assertEqual(canonical_type(SQLITE, "bigint"), "INTEGER")
        self.assertEqual(canonical_type(SQLITE, "double precision"), "REAL")
        self.assertEqual(canonical_type(SQLITE, "bytea"), "BLOB")
        self.assertEqual(canonical_type(SQLITE, "boolean"), "INTEGER")
        self.assertEqual(canonical_type(SQLITE, "blob"), "BLOB")
        self.assertEqual(canonical_type(SQLITE, "unknown_kind"), "NUMERIC")

    def test_sqlite_ignores_unenforced_length_changes(self):
        self.assertEqual(type_change(SQLITE, "varchar(50)", "varchar(255)"), "equal")
        self.assertNotEqual(type_change(PG, "varchar(50)", "varchar(255)"), "equal")

    def test_type_change_classification(self):
        cases = {
            ("integer", "bigint"): "widen",
            ("bigint", "integer"): "narrow",
            ("varchar(255)", "varchar(50)"): "narrow",
            ("varchar(50)", "text"): "widen",
            ("text", "varchar(50)"): "narrow",
            ("numeric(10,2)", "numeric(12,2)"): "widen",
            ("numeric(12,2)", "numeric(10,2)"): "narrow",
            ("text", "uuid"): "cast",
            ("timestamp", "timestamptz"): "cast",
            ("date", "timestamp"): "widen",
            ("boolean", "integer"): "cast",
        }
        for (source, target), expected in cases.items():
            self.assertEqual(type_change(PG, source, target), expected, f"{source} -> {target}")

    def test_serial_is_detected_as_auto_increment(self):
        self.assertTrue(is_auto_increment(PG, column("id", "bigserial", nullable=False)))
        self.assertFalse(is_auto_increment(PG, column("n", "bigint", nullable=False)))
        self.assertTrue(is_auto_increment(PG, column("n", "bigint", nullable=False, auto=True)))

    def test_emit_type_maps_generic_names(self):
        self.assertEqual(emit_type(PG, column("id", "serial", nullable=False, auto=True)), "serial")
        self.assertEqual(emit_type(PG, column("n", "bigint", nullable=False, auto=True)), "bigserial")
        self.assertEqual(emit_type(PG, column("n", "bigint", nullable=False)), "bigint")
        self.assertEqual(emit_type(PG, column("t", "timestamptz")), "timestamptz")
        self.assertEqual(emit_type(SQLITE, column("id", "serial", nullable=False, auto=True)), "INTEGER")
        self.assertEqual(emit_type(SQLITE, column("t", "varchar(255)")), "varchar(255)")


if __name__ == "__main__":
    unittest.main()
