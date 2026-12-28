"""Import of Drizzle Kit 0.x nested snapshots (pg v1-7, sqlite v3-6, mysql v1-5)."""

import unittest

import snapshots
from snapshots.tests import support as S


class Dialect(unittest.TestCase):
    def test_aliases(self):
        for raw in ("pg", "postgres", "postgresql", " PostgreSQL "):
            self.assertEqual(snapshots.normalize_dialect(raw), "postgresql", raw)
        for raw in ("sqlite", "turso", "libsql", "d1", "better-sqlite", "bun-sqlite"):
            self.assertEqual(snapshots.normalize_dialect(raw), "sqlite", raw)
        self.assertEqual(snapshots.normalize_dialect("mysql"), "mysql")

    def test_unknown_alias_is_an_unsupported_dialect(self):
        with self.assertRaises(snapshots.UnsupportedDialectError) as caught:
            snapshots.normalize_dialect("mssql")
        self.assertEqual(caught.exception.dialect, "mssql")
        with self.assertRaises(snapshots.MalformedSnapshotError):
            snapshots.normalize_dialect("   ")

    def test_fixture_dialects(self):
        expected = {
            "mysql-v5": "mysql",
            "sqlite-v6": "sqlite",
        }
        for name in S.DRIZZLE_FIXTURES:
            self.assertEqual(S.series(name).dialect, expected.get(name, "postgresql"), name)

    #: What each Kit run wrote, in the snapshot and in its journal. The spelling changed
    #: between majors, which is why the dialect is normalized instead of matched.
    SPELLINGS = {
        "mysql-v5": ("mysql", "mysql"),
        "pg-v5-features": ("pg", "pg"),
        "pg-v6-rename": ("postgresql", "postgresql"),
        "pg-v7-chain": ("postgresql", "postgresql"),
        "pg-v7-features": ("postgresql", "postgresql"),
        "pg-v7-pair": ("postgresql", "postgresql"),
        "pg-v7-rename": ("postgresql", "postgresql"),
        "sqlite-v6": ("sqlite", "sqlite"),
    }

    def test_kit_spells_the_dialect_differently_across_versions(self):
        for name, (snapshot, journal) in self.SPELLINGS.items():
            with self.subTest(fixture=name):
                meta = S.DRIZZLE / name / "meta"
                self.assertEqual(S.read(meta / "0000_snapshot.json")["dialect"], snapshot)
                self.assertEqual(S.read(meta / "_journal.json")["dialect"], journal)
                self.assertEqual(S.series(name).dialect, snapshots.normalize_dialect(snapshot))

    def test_the_one_x_dialect_spelling_is_singular(self):
        """drizzle-kit 1.x writes "postgres" where 0.x wrote "postgresql"."""
        for name in ("v8-entities-chain", "v10-entities-chain"):
            with self.subTest(fixture=name):
                raw = S.read(sorted((S.DRIZZLE / name).glob("*/snapshot.json"))[0])
                self.assertEqual(raw["dialect"], "postgres")
                self.assertEqual(S.series(name).dialect, "postgresql")


class Versions(unittest.TestCase):
    def test_supported_ranges(self):
        self.assertEqual(list(snapshots.NESTED_VERSIONS["postgresql"]), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(list(snapshots.NESTED_VERSIONS["sqlite"]), [3, 4, 5, 6])
        self.assertEqual(list(snapshots.NESTED_VERSIONS["mysql"]), [1, 2, 3, 4, 5])
        self.assertEqual(snapshots.ENTITY_VERSIONS, (8, 9, 10))

    def test_provenance_keeps_the_upstream_version(self):
        for name, version in [
            ("mysql-v5", "5"),
            ("pg-v5-features", "5"),
            ("pg-v6-rename", "6"),
            ("sqlite-v6", "6"),
        ]:
            with self.subTest(fixture=name):
                first = S.entry(name, 0).schema.provenance
                self.assertEqual(first["upstreamVersion"], version)
                self.assertEqual(first["kind"], "drizzle-nested")


class TablesAndColumns(unittest.TestCase):
    def setUp(self):
        self.schema = S.latest("pg-v7-features")

    def test_table_schema_comes_from_the_key_when_the_row_leaves_it_empty(self):
        self.assertEqual([t.qualified_name for t in self.schema.tables],
                         ["core.post_tags", "core.users", "public.orgs", "public.posts"])
        raw = S.read(S.DRIZZLE / "pg-v7-features" / "meta" / "0000_snapshot.json")["tables"]
        self.assertEqual(raw["public.orgs"]["schema"], "")
        self.assertEqual(raw["core.users"]["schema"], "core")
        self.assertEqual(self.schema.table("public.orgs").schema, "public")

    def test_mysql_and_sqlite_rows_have_no_schema_field_at_all(self):
        for name in ("mysql-v5", "sqlite-v6"):
            with self.subTest(fixture=name):
                raw = S.read(S.DRIZZLE / name / "meta" / "0000_snapshot.json")["tables"]
                self.assertTrue(all("schema" not in row for row in raw.values()))
                self.assertTrue(all(t.schema is None for t in S.latest(name).tables))

    def test_notnull_becomes_nullable_and_default_is_kept_verbatim(self):
        users = self.schema.table("core.users")
        by_name = {c.name: c for c in users.columns}
        self.assertFalse(by_name["email"].nullable)
        self.assertTrue(by_name["name"].nullable)
        self.assertEqual(by_name["role"].default, "'member'")
        self.assertEqual(by_name["balance"].default, "'0.00'")
        self.assertEqual(by_name["logins" if "logins" in by_name else "login_count"].default, 0)
        self.assertEqual(by_name["id"].default, "gen_random_uuid()")

    def test_types_are_not_rewritten(self):
        by_name = {c.name: c for c in self.schema.table("core.users").columns}
        self.assertEqual(by_name["balance"].type, "numeric(10, 2)")
        self.assertEqual(by_name["updated_at"].type, "timestamp (3)")
        self.assertEqual(self.schema.table("public.orgs").columns[2].type, "timestamp with time zone")

    def test_enum_columns_carry_their_type_schema(self):
        by_name = {c.name: c for c in self.schema.table("core.users").columns}
        self.assertEqual((by_name["role"].type, by_name["role"].type_schema), ("user_role", "public"))
        self.assertEqual((by_name["state"].type, by_name["state"].type_schema), ("post_state", "core"))

    def test_array_columns_carry_dimensions(self):
        tags = self.schema.table("core.users").column("tags")
        self.assertEqual((tags.type, tags.dimensions, tags.default), ("text[]", 1, "'{}'"))

    def test_generated_columns(self):
        full_name = self.schema.table("core.users").column("full_name")
        self.assertEqual(full_name.generated, {"kind": "stored", "as": "coalesce(name, email)"})
        self.assertIsNone(self.schema.table("core.users").column("email").generated)

    def test_boolean_defaults_stay_booleans(self):
        published = self.schema.table("public.posts").column("published")
        self.assertIs(published.default, False)

    def test_autoincrement_is_a_mysql_field_and_a_pg_type(self):
        """Postgres 0.x snapshots say "serial" in the type; only MySQL writes the flag."""
        pg = S.latest("pg-v5-features").table("users")
        self.assertEqual(pg.columns[0].type, "serial")
        self.assertTrue(all(c.autoincrement is None for c in pg.columns))
        self.assertTrue(all("autoincrement" not in c for c in S.read(S.DRIZZLE / "pg-v5-features" / "meta" / "0000_snapshot.json")["tables"]["users"]["columns"].values()))
        mysql = S.latest("mysql-v5").table("users")
        self.assertTrue(mysql.column("id").autoincrement)
        self.assertFalse(mysql.column("email").autoincrement)

    def test_unique_constraints_are_read_in_every_dialect(self):
        users = S.latest("pg-v5-features").table("users")
        self.assertEqual([u.name for u in users.uniqueConstraints], ["users_email_unique"])
        self.assertEqual([u.name for u in S.latest("mysql-v5").table("posts").uniqueConstraints], ["slug_uq"])

    def test_missing_type_is_malformed(self):
        """Covered by fixtures/invalid/nested-column-no-type.json; checked here on the model."""
        with self.assertRaises(snapshots.MalformedSnapshotError):
            snapshots.from_drizzle({"version": "7", "dialect": "pg", "tables": {"public.t": {"name": "t", "columns": {"a": {"name": "a"}}}}})


class Keys(unittest.TestCase):
    def test_primary_key_names_are_classified_not_recovered(self):
        v7 = S.latest("pg-v7-features")
        self.assertFalse(v7.table("core.users").primaryKey.explicit)
        self.assertEqual(v7.table("core.post_tags").primaryKey.name, "post_tags_post_id_tag_id_pk")
        self.assertFalse(v7.table("core.post_tags").primaryKey.explicit, "composite pg keys use <table>_<cols>_pk")

    def test_a_name_outside_the_generated_patterns_is_reported_as_explicit(self):
        mysql = S.latest("mysql-v5")
        self.assertTrue(mysql.table("users").primaryKey.explicit)
        self.assertFalse(mysql.table("posts").primaryKey.explicit, "posts_id_slug_pk matches <table>_<cols>_pk")

    def test_explicit_is_only_written_when_true(self):
        data = snapshots.to_dict(S.latest("mysql-v5").table("users").primaryKey)
        self.assertIn("explicit", data)
        data = snapshots.to_dict(S.latest("mysql-v5").table("posts").primaryKey)
        self.assertNotIn("explicit", data)

    def test_no_kit_writes_a_primary_keys_field(self):
        """Single-column keys arrive as a column flag, composite ones as compositePrimaryKeys."""
        for name in S.JOURNAL_LAYOUT:
            with self.subTest(fixture=name):
                raw = S.read(S.DRIZZLE / name / "meta" / "0000_snapshot.json")["tables"]
                self.assertTrue(all("primaryKeys" not in row for row in raw.values()))
        raw = S.read(S.DRIZZLE / "pg-v7-pair" / "meta" / "0000_snapshot.json")["tables"]["inventory.parts"]
        self.assertEqual([n for n, c in raw["columns"].items() if c.get("primaryKey")], ["id"])
        self.assertEqual(list(raw["compositePrimaryKeys"]), ["parts_id_widget_id_pk"])
        parts = S.latest("pg-v7-pair").table("inventory.parts")
        self.assertEqual(parts.primaryKey.columns, ["id", "widget_id"], "the composite carries the key")

    def test_column_order_is_the_source_order(self):
        posts = S.latest("pg-v7-features").table("public.posts")
        self.assertEqual([c.name for c in posts.columns],
                         ["id", "title", "slug", "author_id", "published", "published_at"])

    def test_is_derived_name_patterns(self):
        yes = [
            ("users_pkey", "users", ["id"], "pk", None),
            ("posts_id_slug_pk", "posts", ["id", "slug"], "pk", None),
            ("users_email_unique", "users", ["email"], "unique", None),
            ("users_email_idx", "users", ["email"], "index", None),
            ("posts_author_id_users_id_fk", "posts", ["author_id"], "fk", ("users", ["id"])),
            ("posts_author_id_users_id_fkey", "posts", ["author_id"], "fk", ("users", ["id"])),
        ]
        for name, table, columns, kind, referenced in yes:
            self.assertTrue(
                snapshots.is_derived_name(name, table, columns, kind, referenced=referenced), name
            )
        for name, table, columns, kind, referenced in [
            ("my_key", "users", ["id"], "pk", None),
            ("slug_uq", "posts", ["slug"], "unique", None),
            ("weird", "posts", ["author_id"], "fk", ("users", ["id"])),
            ("users_pkey", "users", ["id"], "unknown-kind", None),
            (None, "users", ["id"], "pk", None),
            ("x", "users", ["id"], "fk", None),
        ]:
            self.assertFalse(
                snapshots.is_derived_name(name, table, columns, kind, referenced=referenced), str(name)
            )


class Constraints(unittest.TestCase):
    def test_foreign_keys_upper_case_their_actions_and_keep_the_target_schema(self):
        posts = S.latest("pg-v7-features").table("public.posts")
        fk = posts.foreignKeys[0]
        self.assertEqual(fk.name, "posts_author_id_users_id_fk")
        self.assertEqual((fk.columns, fk.referenced_table, fk.referenced_columns), (["author_id"], "users", ["id"]))
        self.assertEqual(fk.referenced_schema, "core")
        self.assertEqual((fk.on_delete, fk.on_update), ("SET NULL", "NO ACTION"))

    def test_sqlite_and_mysql_leave_the_referenced_schema_empty(self):
        for name in ("sqlite-v6", "mysql-v5"):
            with self.subTest(fixture=name):
                for table in S.latest(name).tables:
                    for fk in table.foreignKeys:
                        self.assertIsNone(fk.referenced_schema)

    def test_missing_actions_default_to_no_action(self):
        memberships = S.latest("sqlite-v6").table("memberships")
        self.assertEqual((memberships.foreignKeys[0].on_delete, memberships.foreignKeys[0].on_update),
                         ("NO ACTION", "NO ACTION"))

    def test_indexes_keep_expressions_ordering_and_opclass(self):
        users = S.latest("pg-v7-features").table("core.users")
        trgm = users.index("users_name_trgm")
        self.assertEqual(trgm.columns[0].expression, 'lower("name")')
        self.assertTrue(trgm.columns[0].is_expression)
        self.assertEqual(trgm.method, "btree")
        active = users.index("users_active_email")
        self.assertTrue(active.unique)
        self.assertEqual(active.where, '"core"."users"."role" = \'admin\'')
        composite = S.latest("pg-v7-features").table("public.posts").index("posts_author_idx")
        self.assertEqual([c.expression for c in composite.columns], ["author_id", 'lower("title")'])
        self.assertFalse(composite.columns[0].is_expression)

    def test_unique_constraints_record_nulls_not_distinct(self):
        email_unique = S.latest("pg-v7-features").table("core.users").uniqueConstraints[0]
        self.assertEqual((email_unique.name, email_unique.columns, email_unique.nulls_not_distinct),
                         ("email_unique", ["email"], True))

    def test_check_constraints_keep_the_expression_as_introspected(self):
        orgs = S.latest("pg-v7-features").table("public.orgs")
        self.assertEqual(orgs.checkConstraints[0].name, "orgs_slug_len")
        self.assertEqual(orgs.checkConstraints[0].value, 'char_length("orgs"."slug") > 0')


class OtherEntities(unittest.TestCase):
    def test_schemas_enums_views_sequences_roles(self):
        schema = S.latest("pg-v7-features")
        self.assertEqual(schema.schemas, ["core", "reporting"])
        self.assertEqual([(e.schema, e.name, e.values) for e in schema.enums],
                         [("core", "post_state", ["draft", "live", "archived"]),
                          ("public", "user_role", ["admin", "moderator", "member"])])
        self.assertEqual([(v.schema, v.name, v.materialized, len(v.columns)) for v in schema.views],
                         [("core", "active_users", False, 1), ("reporting", "user_stats", True, 1)])
        seq = schema.sequences[0]
        self.assertEqual((seq.schema, seq.name, seq.start_with, seq.increment_by, seq.cache_size, seq.cycle),
                         ("public", "tag_seq", 100, 5, 3, False))
        self.assertEqual([r.name for r in schema.roles], ["analyst"])
        self.assertEqual(schema.roles[0].to_dict(),
                         {"name": "analyst", "createDb": False, "createRole": False, "inherit": True})

    def test_v5_enums_have_no_schema_and_v6_added_one(self):
        self.assertEqual([(e.schema, e.name) for e in S.latest("pg-v5-features").enums], [(None, "user_role")])
        self.assertEqual([(e.schema, e.name) for e in S.latest("pg-v6-rename").enums], [("public", "user_role")])

    def test_v5_enum_column_has_no_type_schema(self):
        role = S.latest("pg-v5-features").table("users").column("role")
        self.assertIsNone(role.type_schema)
        self.assertEqual(S.latest("pg-v6-rename").table("public.users").column("role").type_schema, "public")

    def test_row_level_security_is_postgres_only(self):
        self.assertIs(S.latest("pg-v7-features").table("core.users").is_rls_enabled, False)
        self.assertTrue(all(t.is_rls_enabled is None for t in S.latest("sqlite-v6").tables))
        self.assertTrue(all(t.is_rls_enabled is None for t in S.latest("mysql-v5").tables))

    def test_policies_are_read_but_never_linked_to_a_table(self):
        """No supported Kit emitted policy rows in these fixtures; see fixtures/README.md."""
        for name in S.DRIZZLE_FIXTURES:
            self.assertEqual(S.latest(name).policies, [], name)


class Renames(unittest.TestCase):
    def test_v6_meta_rename_keys_are_parsed(self):
        renames = S.entry("pg-v6-rename", 1).schema.renames
        self.assertEqual(renames, [
            snapshots.Rename("column", ("public", "posts", "author_id"), ("public", "articles", "writer_id")),
            snapshots.Rename("table", ("public", "posts"), ("public", "articles")),
        ])

    def test_the_default_schema_is_added_to_a_short_key(self):
        schema = snapshots.from_drizzle(
            {
                "version": "7",
                "dialect": "pg",
                "tables": {"public.t": {"name": "t", "columns": {"a": {"name": "a", "type": "text"}}}},
                "_meta": {"schemas": {}, "tables": {'"posts"': '"articles"'}, "columns": {}},
            }
        )
        self.assertEqual(schema.renames, [snapshots.Rename("table", ("public", "posts"), ("public", "articles"))])

    def test_kit_0_31_leaves_meta_empty_on_renames(self):
        """A real gap in the upstream format, recorded rather than papered over."""
        self.assertEqual([len(e.schema.renames) for e in S.series("pg-v7-rename")], [0, 0])
        journal = S.read(S.DRIZZLE / "pg-v7-rename" / "meta" / "_journal.json")
        self.assertTrue(journal["entries"])
        second = S.read(S.DRIZZLE / "pg-v7-rename" / "meta" / "0001_snapshot.json")
        self.assertEqual(second["_meta"], {"schemas": {}, "tables": {}, "columns": {}})


if __name__ == "__main__":
    unittest.main()
