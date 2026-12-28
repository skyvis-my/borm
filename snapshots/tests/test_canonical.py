"""The canonical format: deterministic in, deterministic out."""

import pathlib
import tempfile
import unittest

import snapshots
from snapshots.tests import support as S


def reorder(value):
    """The same mapping with its keys emitted in the opposite order."""
    if isinstance(value, dict):
        return {key: reorder(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [reorder(item) for item in value]
    return value


class NativeFixtures(unittest.TestCase):
    def test_every_native_fixture_is_canonical_bytes(self):
        """The hand-authored fixtures are checked against the writer, so they document it."""
        for name in S.NATIVE_FIXTURES:
            with self.subTest(fixture=name):
                path = S.NATIVE / name
                schema = snapshots.load(path)
                self.assertEqual(path.read_text(encoding="utf-8"), snapshots.dumps(schema))

    def test_digests_are_distinct(self):
        digests = {snapshots.digest(S.native(name)) for name in S.NATIVE_FIXTURES}
        self.assertEqual(len(digests), len(S.NATIVE_FIXTURES))

    def test_format_of_reports_bloodflow(self):
        for name in S.NATIVE_FIXTURES:
            self.assertEqual(snapshots.format_of(S.read(S.NATIVE / name)), "bloodflow")


class Determinism(unittest.TestCase):
    def test_key_order_of_the_input_does_not_reach_the_output(self):
        for name in S.NATIVE_FIXTURES:
            with self.subTest(fixture=name):
                data = S.read(S.NATIVE / name)
                shuffled = snapshots.from_dict(reorder(data))
                self.assertEqual(snapshots.to_dict(shuffled), data)
                self.assertEqual(snapshots.digest(shuffled), snapshots.digest(S.native(name)))

    def test_determinism_across_reload(self):
        for name in S.DRIZZLE_FIXTURES:
            with self.subTest(fixture=name):
                first = snapshots.to_dict(S.latest(name))
                again = snapshots.to_dict(snapshots.loads(snapshots.dumps(S.latest(name))))
                self.assertEqual(first, again)

    def test_digest_survives_a_round_trip(self):
        for name in S.DRIZZLE_FIXTURES + S.NATIVE_FIXTURES:
            schema = S.latest(name) if name in S.DRIZZLE_FIXTURES else S.native(name)
            with self.subTest(fixture=name):
                self.assertEqual(snapshots.digest(schema), snapshots.digest(snapshots.loads(snapshots.dumps(schema))))

    def test_text_is_bytes_in_order(self):
        schema = S.latest("pg-v7-features")
        self.assertEqual(snapshots.dumps_bytes(schema).decode(), snapshots.dumps(schema))
        self.assertTrue(snapshots.dumps(schema).endswith("\n"))

    def test_dump_writes_what_dumps_returns(self):
        schema = S.latest("v10-entities-chain")
        with tempfile.TemporaryDirectory() as folder:
            target = pathlib.Path(folder) / "nested" / "out.snapshot.json"
            self.assertEqual(snapshots.dump(schema, target), target)
            self.assertEqual(target.read_text(encoding="utf-8"), snapshots.dumps(schema))

    def test_equal_schemas_share_a_digest_and_inequal_ones_do_not(self):
        self.assertEqual(snapshots.digest(S.latest("pg-v7-features")), snapshots.digest(S.latest("pg-v7-features")))
        self.assertNotEqual(
            snapshots.digest(S.entry("pg-v7-chain", 0).schema),
            snapshots.digest(S.entry("pg-v7-chain", 1).schema),
        )

    def test_provenance_is_not_serialized(self):
        schema = S.latest("pg-v7-features")
        self.assertIn("upstreamVersion", schema.provenance)
        self.assertNotIn("provenance", snapshots.to_dict(schema))
        clone = snapshots.loads(snapshots.dumps(schema))
        self.assertIsNone(clone.provenance)
        self.assertEqual(schema, clone)


class KeyOrder(unittest.TestCase):
    def test_top_level_keys_follow_the_specification(self):
        keys = list(snapshots.to_dict(S.latest("pg-v7-features")))
        self.assertEqual(
            keys,
            [
                "format",
                "formatVersion",
                "dialect",
                "id",
                "prevIds",
                "schemas",
                "enums",
                "tables",
                "views",
                "sequences",
                "roles",
                "policies",
                "renames",
            ],
        )

    def test_table_keys_follow_the_specification(self):
        table = snapshots.to_dict(S.latest("pg-v7-features").tables[0])
        self.assertEqual(
            list(table),
            [
                "name",
                "schema",
                "columns",
                "primaryKey",
                "indexes",
                "foreignKeys",
                "uniqueConstraints",
                "checkConstraints",
                "isRLSEnabled",
            ],
        )

    def test_column_keys_follow_the_specification(self):
        column = snapshots.to_dict(S.native("full").tables[0].columns[6])
        self.assertEqual(list(column)[:4], ["name", "type", "nullable", "default"])
        self.assertEqual(list(column["identity"]), sorted(column["identity"]))

    def test_entities_are_ordered_but_columns_are_declaration_order(self):
        schema = S.latest("pg-v7-features")
        self.assertEqual(
            [(t.schema, t.name) for t in schema.tables],
            [("core", "post_tags"), ("core", "users"), ("public", "orgs"), ("public", "posts")],
            "the fixture lists its tables in the order Kit wrote them",
        )
        users = schema.table("core.users")
        self.assertEqual(users.columns[0].name, "id")
        self.assertNotEqual(
            [c.name for c in users.columns],
            sorted(c.name for c in users.columns),
            "column order is identity and must not be sorted",
        )
        self.assertEqual([i.name for i in users.indexes], sorted(i.name for i in users.indexes))

    def test_empty_collections_are_written_as_arrays(self):
        data = snapshots.to_dict(S.native("basic"))
        for key in ("schemas", "enums", "views", "sequences", "roles", "policies", "renames"):
            self.assertEqual(data[key], [], key)


class Identity(unittest.TestCase):
    def test_column_identity_is_preserved_for_composite_keys(self):
        parts = S.latest("v10-entities-pair").table("inventory.parts")
        self.assertEqual([c.name for c in parts.columns], ["id", "widget_id", "stock"])
        self.assertEqual(parts.primaryKey.columns, ["id", "widget_id"])

    def test_schema_field_distinguishes_same_named_tables(self):
        schema = S.latest("pg-v7-features")
        names = [t.qualified_name for t in schema.tables]
        self.assertEqual(len(names), len(set(names)))
        self.assertIn("core.users", names)
        self.assertIn("public.users", [t.qualified_name for t in S.latest("v8-entities-chain").tables])

    def test_format_of_each_supported_document(self):
        self.assertEqual(snapshots.format_of(S.read(S.NATIVE / "basic.snapshot.json")), "bloodflow")
        self.assertEqual(
            snapshots.format_of(S.read(S.DRIZZLE / "pg-v7-features" / "meta" / "0000_snapshot.json")),
            "drizzle-nested",
        )
        self.assertEqual(
            snapshots.format_of(S.read(S.DRIZZLE / "v10-entities-chain" / "20261228093619_init" / "snapshot.json")),
            "drizzle-entities",
        )
        self.assertEqual(snapshots.format_of(S.read(S.DRIZZLE / "pg-v7-features" / "meta" / "_journal.json")), "journal")


if __name__ == "__main__":
    unittest.main()
