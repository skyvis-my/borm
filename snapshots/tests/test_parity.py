"""The same schema through different Kit generations, and every difference named.

These tests exist so that a change in the importer cannot quietly change what a snapshot means.
Each pair below describes the same database in two upstream formats; the listed paths are the
whole difference, and each one traces to a specific thing drizzle-kit does differently.
"""

import unittest

import snapshots
from snapshots.tests import support as S

#: pair -> every canonical path that differs, with the reason for it.
PAIRS = {
    ("pg-v7-pair", "v8-entities-pair"): {
        "/tables[0]/primaryKey/name": "Kit 0.x named the key after its columns; Kit 1.x reports the "
        "database's own parts_pkey",
        "/tables[1]/columns[2]/identity/schema": "1.x identity rows leave the schema implicit when it "
        "is the table's own",
        "/tables[1]/columns[3]/type": "0.x writes 'numeric(12, 4)' with a space; 1.x writes it tight",
        "/tables[1]/columns[5]/default": "0.x keeps a boolean default as JSON true; 1.x quotes it",
        "/views[0]/columns": "upToV8 deletes view columns; 1.x never writes them",
        "/views[1]/columns": "upToV8 deletes view columns; 1.x never writes them",
    },
    ("pg-v7-pair", "v10-entities-pair"): {
        "/roles[0]/bypassRls": "a v8 role row may omit the options the later reader defaults",
        "/roles[0]/canLogin": "a v8 role row may omit the options the later reader defaults",
        "/roles[0]/connLimit": "a v8 role row may omit the options the later reader defaults",
        "/roles[0]/replication": "a v8 role row may omit the options the later reader defaults",
        "/roles[0]/superuser": "a v8 role row may omit the options the later reader defaults",
        "/tables[0]/foreignKeys[0]/name": "0.x names an inferred constraint _fk, the database _fkey",
        "/tables[0]/primaryKey/name": "Kit 0.x named the key after its columns",
        "/tables[1]/checkConstraints[0]/value": "0.x qualifies the check expression with the table name",
        "/tables[1]/columns[2]/identity/schema": "1.x identity rows leave the schema implicit",
        "/tables[1]/columns[3]/type": "numeric spacing differs between generations",
        "/tables[1]/columns[5]/default": "0.x keeps a boolean default unquoted",
        "/views[0]/columns": "1.x does not list view columns",
        "/views[1]/columns": "1.x does not list view columns",
    },
    ("v8-entities-pair", "v10-entities-pair"): {
        "/roles[0]/bypassRls": "the v8 fixture was written before the role options were carried",
        "/roles[0]/canLogin": "the v8 fixture was written before the role options were carried",
        "/roles[0]/connLimit": "the v8 fixture was written before the role options were carried",
        "/roles[0]/replication": "the v8 fixture was written before the role options were carried",
        "/roles[0]/superuser": "the v8 fixture was written before the role options were carried",
        "/tables[0]/foreignKeys[0]/name": "the v8 row kept the name Kit inferred at generation time",
        "/tables[1]/checkConstraints[0]/value": "the v8 row kept the qualified expression",
    },
    ("pg-v6-rename", "v8-entities-chain"): {
        "/tables[0]/columns[3]/default": "0.x keeps a boolean default unquoted",
        "/tables[1]/columns[4]/type": "numeric spacing differs between generations",
        "/tables[1]/columns[5]/default": "0.x keeps a boolean default unquoted",
    },
}



def paths(pair):
    return {path for path, _, _ in S.divergence(*pair)}


class Parity(unittest.TestCase):
    def test_every_difference_is_written_down(self):
        for pair, known in PAIRS.items():
            with self.subTest(pair=pair):
                found = paths(pair)
                self.assertEqual(found, set(known), f"undocumented drift in {pair}")
                self.assertEqual(len(known), len(set(known)))
                for reason in known.values():
                    self.assertTrue(len(reason) > 15, reason)

    def test_the_differences_are_stable_across_reruns(self):
        for pair in PAIRS:
            with self.subTest(pair=pair):
                self.assertEqual(S.divergence(*pair), S.divergence(*pair))

    def test_what_does_not_differ(self):
        """The parts of a schema the generations agree on, stated positively."""
        for left, right in PAIRS:
            with self.subTest(pair=(left, right)):
                a, b = S.latest(left), S.latest(right)
                self.assertEqual([t.qualified_name for t in a.tables], [t.qualified_name for t in b.tables])
                self.assertEqual([t.primaryKey.columns for t in a.tables], [t.primaryKey.columns for t in b.tables])
                self.assertEqual(
                    [[c.name for c in t.columns] for t in a.tables], [[c.name for c in t.columns] for t in b.tables]
                )
                self.assertEqual(S.index_names(a), S.index_names(b))
                self.assertEqual([(e.schema, e.name) for e in a.enums], [(e.schema, e.name) for e in b.enums])
                self.assertEqual(a.schemas, b.schemas)

    def test_the_pair_family_describes_the_same_shape(self):
        for name in ("pg-v7-pair", "v8-entities-pair", "v10-entities-pair"):
            with self.subTest(fixture=name):
                schema = S.latest(name)
                self.assertEqual([t.qualified_name for t in schema.tables], ["inventory.parts", "public.widgets"])
                self.assertEqual(len(schema.views), 2)
                self.assertEqual([r.name for r in schema.roles], ["reader"])

    def test_digests_do_not_cross_generations(self):
        """Canonical output keeps values verbatim, so the same schema hashes differently per format."""
        digests = {name: snapshots.digest(S.latest(name)) for name in ("pg-v7-pair", "v8-entities-pair", "v10-entities-pair")}
        self.assertEqual(len(set(digests.values())), 3, digests)

    def test_the_same_content_in_the_same_format_hashes_the_same(self):
        """The digest is a function of the canonical schema only, never of the file it came from."""
        self.assertEqual(
            snapshots.digest(S.entry("v8-entities-chain", 0).schema),
            snapshots.digest(S.entry("v8-entities-features", 0).schema),
        )
        self.assertEqual(
            snapshots.digest(S.entry("v10-entities-chain", 0).schema),
            snapshots.digest(S.entry("v10-entities-indexdeltas", 0).schema),
        )


class IndexDeltas(unittest.TestCase):
    """v9 and v10 describe one database; v10's second migration moves indexes around."""

    def test_the_index_moves(self):
        series = S.series("v10-entities-indexdeltas")
        self.assertEqual(paths(("v9-entities-features", "v10-entities-indexdeltas")), {
            "/tables[1]/indexes[1]/name",
            "/tables[2]/indexes#len",
            "/tables[3]/indexes#len",
            "/tables[3]/indexes[0]/columns[0]/expression",
            "/tables[3]/indexes[0]/concurrently",
            "/tables[3]/indexes[0]/name",
            "/tables[3]/indexes[0]/unique",
        })

    def test_concurrently_only_exists_in_v9(self):
        """Version 9 added index CONCURRENTLY to the row format and version 10 dropped it again."""
        v9 = S.entity("v9-entities-features", 0)
        indexes = [r for r in v9["ddl"] if r["entityType"] == "indexes"]
        self.assertIn("concurrently", indexes[0])
        self.assertTrue(any(r.get("concurrently") for r in indexes))
        for name in ("v8-entities-pair", "v10-entities-pair"):
            for row in S.rows(name, 0):
                self.assertNotIn("concurrently", row, name)
        self.assertTrue(any(i.concurrently for i in S.latest("v9-entities-features").table("public.orgs").indexes))
        self.assertFalse(any(i.concurrently for t in S.latest("v10-entities-indexdeltas").tables for i in t.indexes))


class Renames(unittest.TestCase):
    def test_the_two_rename_fixtures_report_the_same_rename(self):
        """The nested _meta map and the 1.x arrow strings have to agree."""
        nested = S.latest("pg-v6-rename").renames
        entities = S.latest("v8-entities-chain").renames
        self.assertEqual(nested, entities)
        self.assertEqual([r.kind for r in nested], ["column", "table"])

    def test_the_base_states_are_the_same_database(self):
        nested, entities = S.entry("pg-v6-rename", 0).schema, S.entry("v8-entities-chain", 0).schema
        self.assertEqual([t.qualified_name for t in nested.tables], [t.qualified_name for t in entities.tables])
        self.assertEqual(nested.id, entities.id, "make_derived.py kept the ids")
        self.assertNotEqual(snapshots.digest(nested), snapshots.digest(entities), "but not the bytes")

    def test_a_later_kit_left_the_rename_metadata_out(self):
        """Real gap: the Kit that wrote version 7 recorded no renames in _meta, so the importer
        cannot report them; the v6 fixture's map was filled in by hand (fixtures/README.md)."""
        self.assertEqual(S.read(S.documents("pg-v7-rename")[1])["_meta"], {"columns": {}, "schemas": {}, "tables": {}})
        self.assertEqual(S.latest("pg-v7-rename").renames, [])
        self.assertEqual(
            S.read(S.documents("pg-v6-rename")[1])["_meta"]["tables"],
            {'"public"."posts"': '"public"."articles"'},
        )


class Naming(unittest.TestCase):
    """Where a name came from, when the two formats disagree."""

    def test_inferred_names(self):
        nested, entities = S.latest("pg-v7-pair"), S.latest("v10-entities-pair")
        self.assertEqual(nested.table("inventory.parts").primaryKey.name, "parts_id_widget_id_pk")
        self.assertEqual(entities.table("inventory.parts").primaryKey.name, "parts_pkey")
        self.assertEqual(nested.table("inventory.parts").foreignKeys[0].name, "parts_widget_id_widgets_id_fk")
        self.assertEqual(entities.table("inventory.parts").foreignKeys[0].name, "parts_widget_id_widgets_id_fkey")

    def test_inference_is_recorded_rather_than_guessed(self):
        for name in ("pg-v7-pair", "v10-entities-pair"):
            with self.subTest(fixture=name):
                self.assertFalse(S.latest(name).table("inventory.parts").primaryKey.explicit)

    def test_unique_constraints_carry_no_inference_flag(self):
        """The row format has no nameExplicit for uniques, so the model does not invent one."""
        for name in ("pg-v7-pair", "v10-entities-pair"):
            with self.subTest(fixture=name):
                unique = S.latest(name).table("public.widgets").uniqueConstraints[0]
                self.assertEqual(unique.name, "widgets_sku_key")
                self.assertFalse(unique.nulls_not_distinct)

    def test_named_constraints_agree_across_the_family(self):
        for left, right in PAIRS:
            with self.subTest(pair=(left, right)):
                a, b = S.latest(left), S.latest(right)
                self.assertEqual(
                    sorted((t.name, u.name) for t in a.tables for u in t.uniqueConstraints),
                    sorted((t.name, u.name) for t in b.tables for u in t.uniqueConstraints),
                )


if __name__ == "__main__":
    unittest.main()
