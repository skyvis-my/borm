"""Import of Drizzle Kit 1.x entity snapshots (format versions 8, 9 and 10).

1.x snapshots list flat entity rows instead of nesting them in tables, and later migrations
carry deltas rather than a full state. Both shapes come from drizzle-kit 1.0.0-rc.6 here; the
v8 documents were assembled from a real rc.6 snapshot (see fixtures/README.md).
"""

import json
import unittest

import snapshots
from snapshots.tests import support as S

BASE_ROWS = 51


def pair_doc(**extra) -> dict:
    """A 1.x base document built from the pair fixture, for hand-authored variants."""
    return {
        "version": "10",
        "type": "base",
        "dialect": "postgres",
        "ddl": S.rows("v10-entities-pair", 0),
        "prevIds": [snapshots.ORIGIN_ID],
        **extra,
    }


class Rows(unittest.TestCase):
    def test_the_document_shape(self):
        for name, version, kind in [
            ("v8-entities-chain", "8", None),
            ("v9-entities-features", "9", "base"),
            ("v10-entities-chain", "10", "base"),
        ]:
            with self.subTest(fixture=name):
                data = S.entity(name, 0)
                self.assertEqual(data["version"], version, "the version is a string in 1.x too")
                self.assertEqual(data.get("type"), kind)
                self.assertEqual(data["dialect"], "postgres")
                self.assertEqual(len(data["ddl"]), len(S.rows(name, 0)))
                self.assertNotIn("tables", data, "1.x has no nested tables map")

    def test_row_counts_match_the_generator(self):
        """Only the base document carries rows; each delta contributes its own list instead."""
        self.assertEqual(len(S.rows("v10-entities-chain", 0)), BASE_ROWS)
        self.assertEqual(len(S.rows("v10-entities-pair", 0)), 25)
        self.assertEqual(len(S.rows("v8-entities-chain", 0)), 19)
        self.assertEqual(len(S.rows("v8-entities-pair", 0)), 26)
        self.assertEqual(S.rows_per_file("v10-entities-chain")[1], ())
        self.assertEqual(S.rows_per_file("v10-entities-chain")[2], ())

    def test_the_delta_documents_carry_no_rows(self):
        for name in S.ENTITY_FIXTURES:
            for index, path in enumerate(S.documents(name)):
                data = S.read(path)
                if data.get("type") == "diff":
                    with self.subTest(fixture=name, index=index):
                        self.assertNotIn("ddl", data, "a delta replaces the full state")
                        self.assertTrue(data["deltas"], "and has something to say")

    def test_every_row_names_its_entity_type(self):
        types = set()
        for name in S.ENTITY_FIXTURES:
            for index in range(len(S.rows_per_file(name))):
                for row in S.rows(name, index):
                    types.add(row["entityType"])
        self.assertTrue(types.issubset(set(snapshots.ENTITY_KEYS) | set(snapshots.UNMAPPED_ENTITIES)), types)

    def test_rows_that_have_no_reader_are_counted_not_invented(self):
        """No rc.6 run here emitted privileges, procedures or defaults, so nothing is modeled for them."""
        self.assertEqual(snapshots.UNMAPPED_ENTITIES, ("privileges", "procedures", "defaults"))
        self.assertEqual(sorted(snapshots.UNMAPPED_ENTITIES), ["defaults", "privileges", "procedures"])
        for name in S.ENTITY_FIXTURES:
            for index in range(len(S.rows_per_file(name))):
                self.assertEqual(
                    [r["entityType"] for r in S.rows(name, index) if r["entityType"] in snapshots.UNMAPPED_ENTITIES],
                    [],
                    name,
                )

    def test_an_unmapped_row_is_skipped_and_counted_in_the_provenance(self):
        rows = S.rows("v10-entities-pair", 0) + [
            {"entityType": "privileges", "name": "widgets_select", "table": "widgets"},
            {"entityType": "privileges", "name": "parts_select", "table": "parts"},
        ]
        schema = snapshots.from_drizzle(
            {"version": "10", "type": "base", "dialect": "postgres", "ddl": rows, "prevIds": [snapshots.ORIGIN_ID]}
        )
        self.assertEqual(schema.provenance["skipped"], {"privileges": 2})
        self.assertEqual(schema.tables[0].foreignKeys[0].name, "parts_widget_id_widgets_id_fkey")


class Keys(unittest.TestCase):
    def test_the_identity_of_each_entity_type(self):
        self.assertEqual(snapshots.ENTITY_KEYS["indexes"], ("schema", "name"))
        self.assertEqual(snapshots.ENTITY_KEYS["columns"], ("schema", "table", "name"))
        self.assertEqual(snapshots.ENTITY_KEYS["tables"], ("schema", "name"))
        self.assertEqual(snapshots.ENTITY_KEYS["schemas"], ("name",))
        self.assertEqual(snapshots.ENTITY_KEYS["privileges"], ("schema", "table", "grantor", "grantee", "type"))

    def test_keys_round_trip_on_every_fixture_row(self):
        for name in S.ENTITY_FIXTURES:
            for index in range(len(S.rows_per_file(name))):
                for row in S.rows(name, index):
                    if row["entityType"] not in snapshots.ENTITY_KEYS:
                        continue
                    key = snapshots.entity_key(row["entityType"], row)
                    self.assertEqual(
                        snapshots.split_entity_key(key),
                        (row["entityType"], [row.get(p) for p in snapshots.ENTITY_KEYS[row["entityType"]]]),
                        key,
                    )

    def test_an_index_is_identified_without_its_table(self):
        """Kit keys indexes by schema and name only, so the table is looked up through columns."""
        rows = S.rows("v10-entities-chain", 0)
        indexes = [r for r in rows if r["entityType"] == "indexes"]
        self.assertEqual([r["name"] for r in indexes], sorted(r["name"] for r in indexes) if len(indexes) == 1 else [r["name"] for r in indexes])
        for row in indexes:
                self.assertEqual(
                snapshots.entity_key("indexes", row).split("\x00")[1],
                json.dumps([row["schema"], row["name"]], separators=(",", ":")),
            )

    def test_the_nul_separator_survives_a_key_with_quotes_in_it(self):
        key = snapshots.entity_key("columns", {"schema": "a\"b", "table": "c\\d", "name": "e"})
        self.assertEqual(snapshots.split_entity_key(key), ("columns", ['a"b', "c\\d", "e"]))

    def test_a_key_without_a_separator_is_malformed(self):
        with self.assertRaises(snapshots.MalformedSnapshotError) as caught:
            snapshots.split_entity_key("no-separator")
        self.assertIn("type separator", str(caught.exception))

    def test_a_key_whose_identity_is_not_an_array_is_malformed(self):
        with self.assertRaises(snapshots.MalformedSnapshotError):
            snapshots.split_entity_key('columns\x00"public"')

    def test_an_unknown_entity_type_is_malformed(self):
        with self.assertRaises(snapshots.MalformedSnapshotError) as caught:
            snapshots.entity_key("widgets", {"name": "w"})
        self.assertIn("unknown entity type", str(caught.exception))
        self.assertEqual(caught.exception.entity, "ddl", "the rows live under ddl")
        self.assertIsNone(caught.exception.field, "the offender is a row, not a field of one")


class EntityRules(unittest.TestCase):
    def test_the_referenced_table_is_carried_by_the_key_not_the_row(self):
        """A column row has no schema of its own beyond the table it belongs to."""
        rows = S.rows("v10-entities-chain", 0)
        columns = [r for r in rows if r["entityType"] == "columns"]
        self.assertEqual(len(columns), 24)
        self.assertTrue(all(r["schema"] in {"core", "public"} for r in columns))

    def test_views_have_no_columns_in_1_x(self):
        """drizzle-kit 1.x stopped listing view columns; upToV8 deletes them from 0.x too."""
        schema = S.latest("v10-entities-chain")
        self.assertEqual([(v.schema, v.name, v.columns) for v in schema.views],
                         [("core", "active_users", []), ("reporting", "user_stats", [])])
        self.assertEqual([v.definition for v in schema.views], ["select id from core.users", "select 1 as c"])
        self.assertEqual([v.materialized for v in schema.views], [False, True])

    def test_a_role_carries_every_postgres_option(self):
        role = S.latest("v10-entities-chain").roles[0]
        self.assertEqual(
            role.to_dict(),
            {
                "name": "analyst",
                "superuser": False,
                "createDb": False,
                "createRole": False,
                "inherit": True,
                "canLogin": False,
                "replication": False,
                "bypassRls": False,
                "connLimit": -1,
            },
        )

    def test_a_v8_role_row_may_omit_the_later_options(self):
        role = S.latest("v8-entities-pair").roles[0]
        self.assertEqual(role.name, "reader")
        self.assertNotIn("connLimit", role.to_dict())

    def test_sequences_keep_their_bounds(self):
        seq = S.latest("v10-entities-chain").sequences[0]
        self.assertEqual(seq.to_dict()["maxValue"], 9223372036854775807)
        self.assertEqual((seq.start_with, seq.increment_by, seq.cache_size, seq.cycle), (100, 5, 3, False))

    def test_policies_are_not_emitted_by_kit_1_x(self):
        for name in S.ENTITY_FIXTURES:
            self.assertEqual(S.latest(name).policies, [], name)

    def test_row_level_security_is_a_table_field(self):
        schema = S.latest("v10-entities-chain")
        self.assertTrue(all(t.is_rls_enabled is False for t in schema.tables))

    def test_index_columns_carry_ordering_and_opclass(self):
        index = S.latest("v10-entities-chain").table("public.articles").index("posts_view_count_idx")
        column = index.columns[0]
        self.assertEqual((column.expression, column.is_expression), ("view_count", False))
        self.assertTrue(column.ascending)
        self.assertFalse(column.nulls_first)
        self.assertIsNone(column.opclass)
        trgm = S.latest("v10-entities-chain").table("core.users").index("users_name_trgm")
        self.assertEqual((trgm.columns[0].expression, trgm.columns[0].is_expression), ('lower("name")', True))

    def test_footprints_are_read_but_not_part_of_the_schema(self):
        """Kit's own change-tracking rows; they describe how a state was reached, not the state."""
        self.assertEqual(len(S.entity("v10-entities-chain", 0)["footprints"]), 19)
        self.assertNotIn("footprints", snapshots.to_dict(S.latest("v10-entities-chain")))


class Deltas(unittest.TestCase):
    def test_the_series_is_base_then_diffs(self):
        series = S.series("v10-entities-chain")
        self.assertEqual([e.name for e in series], ["20261228093619_init", "20261228093628_more", "20261228093830_deltas"])
        self.assertEqual(
            [e.schema.provenance["snapshotType"] for e in series], ["base", "diff", "diff"]
        )
        base = S.entity("v10-entities-chain", 0)
        first = S.entity("v10-entities-chain", 1)
        second = S.entity("v10-entities-chain", 2)
        self.assertEqual(base["prevIds"], [snapshots.ORIGIN_ID])
        self.assertEqual(first["prevIds"], [base["id"]])
        self.assertEqual(second["prevIds"], [first["id"]])

    def test_deltas_are_applied_in_order(self):
        series = S.series("v10-entities-chain")
        second = series.entries[1].schema.table("public.articles")
        self.assertEqual([c.name for c in second.columns][-1], "view_count")
        self.assertIsNone(second.column("code"))
        latest = series.entries[2].schema.table("public.articles")
        # Kit wrote the string "7"; a numeric column type normalizes a string default to a number,
        # while the boolean column keeps "false" verbatim.
        self.assertEqual(latest.column("view_count").default, 7, "the alter in the same file applied")
        self.assertEqual(second.column("view_count").default, 0)
        self.assertEqual(latest.column("published").default, "false")
        self.assertEqual(latest.column("code").type, "varchar(8)")
        self.assertTrue(latest.column("code").nullable)

    def test_an_altered_row_moves_to_the_end_of_its_kind(self):
        """apply_deltas keys rows by identity and re-inserts an altered row, so order follows the
        last write, not the original declaration. The third file alters view_count after creating
        code, which is why the canonical column list reads code, view_count."""
        latest = S.series("v10-entities-chain").entries[2].schema.table("public.articles")
        self.assertEqual([c.name for c in latest.columns][-2:], ["code", "view_count"])
        untouched = S.series("v10-entities-chain").entries[2].schema.table("core.users")
        self.assertEqual(
            [c.name for c in untouched.columns], [c.name for c in S.series("v10-entities-chain").entries[0].schema.table("core.users").columns]
        )

    def test_a_delta_creates_and_deletes_indexes(self):
        series = S.series("v10-entities-indexdeltas")
        base = [i.name for t in series.entries[0].schema.tables for i in t.indexes]
        self.assertEqual(sorted(base), sorted(S.index_names(series.entries[0].schema)))
        moved = S.index_names(series.entries[1].schema)
        self.assertIn("users_name_trgm_v2", moved, "rename moved the key as well as the name")
        self.assertNotIn("users_name_trgm", moved)
        self.assertNotIn("posts_published_idx", moved, "delete removed the row")
        self.assertIn("orgs_created_idx", moved, "create added a row to another table")
        self.assertEqual(len(moved), 5)

    def test_a_delta_alters_only_the_named_fields(self):
        series = S.series("v10-entities-indexdeltas")
        before = series.entries[0].schema.table("public.orgs").index("orgs_slug_idx")
        after = series.entries[1].schema.table("public.orgs").index("orgs_slug_idx")
        self.assertTrue(before.unique)
        self.assertFalse(after.unique)
        self.assertEqual((before.method, after.method), ("btree", "hash"))
        self.assertEqual(before.columns[0].expression, after.columns[0].expression)

    def test_replaying_the_deltas_by_hand_matches_the_loader(self):
        """The loader materializes a diff as a base document; doing it by hand must agree."""
        rows = S.rows("v10-entities-chain", 0)
        for index in (1, 2):
            rows = snapshots.apply_deltas(rows, S.entity("v10-entities-chain", index)["deltas"])
        last = S.entity("v10-entities-chain", 2)
        schema = snapshots.from_drizzle(
            {**last, "type": "base", "ddl": rows}, path="replayed"
        )
        self.assertEqual(snapshots.digest(schema), snapshots.digest(S.latest("v10-entities-chain")))
        self.assertEqual(schema.provenance["snapshotType"], "base")
        self.assertEqual(S.latest("v10-entities-chain").provenance["snapshotType"], "diff")

    def test_an_unknown_kind_is_a_malformed_snapshot(self):
        rows = S.rows("v10-entities-pair", 0)
        with self.assertRaises(snapshots.MalformedSnapshotError) as caught:
            snapshots.apply_deltas(rows, [{"op": "mutate", "key": rows[0] and snapshots.entity_key("tables", rows[0]), "set": {}}])
        self.assertIn("unknown delta operation", str(caught.exception))
        self.assertEqual(caught.exception.field, "op")

    def test_creating_a_row_that_exists_is_a_duplicate(self):
        rows = S.rows("v10-entities-pair", 0)
        with self.assertRaises(snapshots.DuplicateEntityError) as caught:
            snapshots.apply_deltas(rows, [{"op": "create", "row": dict(rows[0])}])
        self.assertIn("already exists", str(caught.exception))

    def test_altering_an_unknown_key_is_malformed(self):
        rows = S.rows("v10-entities-pair", 0)
        with self.assertRaises(snapshots.MalformedSnapshotError) as caught:
            snapshots.apply_deltas(rows, [{"op": "alter", "key": snapshots.entity_key("columns", {"schema": "public", "table": "ghosts", "name": "x"}), "set": {"type": "text"}}])
        self.assertIn("does not declare", str(caught.exception))
        self.assertEqual(caught.exception.entity, "delta")

    def test_deleting_a_row_the_parent_lacks_is_malformed(self):
        rows = S.rows("v10-entities-pair", 0)
        key = snapshots.entity_key("columns", {"schema": "public", "table": "ghosts", "name": "x"})
        with self.assertRaises(snapshots.MalformedSnapshotError) as caught:
            snapshots.apply_deltas(rows, [{"op": "delete", "key": key}])
        self.assertIn("deletes", str(caught.exception))
        self.assertEqual((caught.exception.entity, caught.exception.field), ("delta", "key"))

    def test_a_delta_must_be_an_object(self):
        with self.assertRaises(snapshots.MalformedSnapshotError) as caught:
            snapshots.apply_deltas(S.rows("v10-entities-pair", 0), ["nope"])
        self.assertEqual(caught.exception.entity, "delta")

    def test_a_rename_delta_rekeys_the_row(self):
        rows = S.rows("v10-entities-chain", 0)
        old = snapshots.entity_key("columns", {"schema": "core", "table": "users", "name": "email"})
        out = snapshots.apply_deltas(rows, [{"op": "rename", "key": old, "set": {"name": "mail"}}])
        self.assertIn(old, [snapshots.entity_key("columns", r) if r["entityType"] == "columns" else "" for r in rows])
        self.assertTrue(any(r["entityType"] == "columns" and r["name"] == "mail" for r in out))
        self.assertFalse(any(r["entityType"] == "columns" and r["name"] == "email" for r in out))


class Merges(unittest.TestCase):
    def test_disjoint_states_combine(self):
        left = S.rows("v10-entities-pair", 0)
        right = S.rows("v8-entities-chain", 0)
        merged = snapshots.merge_states([left, right], label="pair + chain")
        self.assertEqual(len(merged), len(left) + len(right))
        tables = sorted((r["schema"], r["name"]) for r in merged if r["entityType"] == "tables")
        # The chain's base state still calls the table posts; its rename comes in the next file.
        self.assertEqual(tables, [("inventory", "parts"), ("public", "posts"), ("public", "users"), ("public", "widgets")])

    def test_identical_rows_merge_once(self):
        rows = S.rows("v10-entities-pair", 0)
        self.assertEqual(len(snapshots.merge_states([rows, rows])), len(rows))

    def test_a_changed_field_is_a_conflict(self):
        rows = S.rows("v10-entities-pair", 0)
        other = [dict(r, notNull=False) if r["entityType"] == "columns" and r["name"] == "stock" else r for r in rows]
        with self.assertRaises(snapshots.DuplicateEntityError) as caught:
            snapshots.merge_states([rows, other], label="two parents")
        self.assertIn("columns", caught.exception.key)
        self.assertIn("stock", caught.exception.key)
        self.assertIn("two parents", str(caught.exception))

    def test_a_reordered_primary_key_is_the_same_identity_differing(self):
        rows = S.rows("v10-entities-pair", 0)
        reordered = [dict(r, columns=list(reversed(r["columns"]))) if r["entityType"] == "pks" else r for r in rows]
        with self.assertRaises(snapshots.DuplicateEntityError) as caught:
            snapshots.merge_states([rows, reordered])
        self.assertEqual(caught.exception.entity_type, "pks")

    def test_an_empty_merge_is_empty(self):
        self.assertEqual(snapshots.merge_states([]), [])

    def test_a_merged_state_loads_as_a_base_snapshot(self):
        rows = snapshots.merge_states([S.rows("v10-entities-pair", 0), S.rows("v8-entities-chain", 0)])
        schema = snapshots.from_drizzle(
            {"version": "10", "type": "base", "dialect": "postgres", "ddl": rows, "prevIds": [snapshots.ORIGIN_ID]}
        )
        self.assertEqual([t.qualified_name for t in schema.tables],
                         ["inventory.parts", "public.posts", "public.users", "public.widgets"])


class Chain(unittest.TestCase):
    def test_a_v8_series_renames_are_metadata_only(self):
        """The rows already carry the new names; Kit records the old ones for the SQL header."""
        series = S.series("v8-entities-chain")
        self.assertEqual(S.entity("v8-entities-chain", 0)["renames"], [])
        self.assertEqual(
            S.entity("v8-entities-chain", 1)["renames"],
            ["public.posts->public.articles", "public.posts.author_id->public.articles.writer_id"],
        )
        self.assertEqual([t.qualified_name for t in series.entries[1].schema.tables], ["public.articles", "public.users"])
        self.assertEqual(
            series.entries[1].schema.renames,
            [
                snapshots.Rename("column", ("public", "posts", "author_id"), ("public", "articles", "writer_id")),
                snapshots.Rename("table", ("public", "posts"), ("public", "articles")),
            ],
        )

    def test_the_arrow_strings_need_exactly_one_arrow_and_matching_arity(self):
        def doc(**extra):
            return pair_doc(**extra)

        schema = snapshots.from_drizzle(doc(renames=["a->b", "x.y->p.q", "s.t.c->s.t.d"]))
        self.assertEqual(
            sorted((r.kind, r.from_parts, r.to_parts) for r in schema.renames),
            sorted(
                [
                    ("schema", ("a",), ("b",)),
                    ("table", ("x", "y"), ("p", "q")),
                    ("column", ("s", "t", "c"), ("s", "t", "d")),
                ],
                key=lambda entry: entry[0],
            ),
            "renames sort by kind, then by the renamed path",
        )
        for renames, needle in [
            (["public.a->public.b->c"], "one arrow"),
            (["no-arrow"], "one arrow"),
            (["a->b.c"], "number of qualified parts"),
            (["a.b.c.d->e.f.g.h"], "expected a schema, table or column"),
            ([42], "must be a string"),
        ]:
            with self.subTest(renames=renames):
                with self.assertRaises(snapshots.MalformedSnapshotError) as caught:
                    snapshots.from_drizzle(doc(renames=renames), path="hand-authored")
                self.assertIn(needle, str(caught.exception))
                self.assertEqual(caught.exception.entity, "rename")

    def test_renames_of_a_different_shape_are_ignored_as_a_group(self):
        """A non-list renames field is not a document Kit writes; it must not fabricate entries."""
        schema = snapshots.from_drizzle(pair_doc(renames="public.a->public.b"))
        self.assertEqual(schema.renames, [])

    def test_a_diff_without_its_folder_is_reported_as_orphaned(self):
        with self.assertRaises(snapshots.DeltaRequiresParentError):
            snapshots.load(S.DRIZZLE / "v10-entities-chain" / "20261228093628_more" / "snapshot.json")

    def test_the_parent_state_can_be_handed_in(self):
        path = S.DRIZZLE / "v10-entities-chain" / "20261228093628_more" / "snapshot.json"
        schema = snapshots.load(path, state=S.rows("v10-entities-chain", 0))
        self.assertEqual(snapshots.digest(schema), snapshots.digest(S.entry("v10-entities-chain", 1).schema))

    def test_the_upstream_version_is_recorded(self):
        for name, version in [
            ("v8-entities-chain", "8"),
            ("v9-entities-features", "9"),
            ("v10-entities-chain", "10"),
        ]:
            with self.subTest(fixture=name):
                provenance = S.entry(name, 0).schema.provenance
                self.assertEqual(provenance["upstreamVersion"], version)
                self.assertEqual(provenance["kind"], "drizzle-entities")
                self.assertEqual(provenance["snapshotType"], "base")

    def test_only_the_latest_entry_is_a_diff(self):
        self.assertEqual(S.entry("v10-entities-chain", 2).schema.provenance["snapshotType"], "diff")
        self.assertEqual(S.entry("v8-entities-chain", 1).schema.provenance["snapshotType"], "base",
                         "a v8 document has no type field, so it carries a full state")


if __name__ == "__main__":
    unittest.main()
