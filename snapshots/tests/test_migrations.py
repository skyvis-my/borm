"""Migration series: journal layout, 1.x folder layout, and the links between them."""

import json
import pathlib
import tempfile
import unittest

import snapshots
from snapshots.tests import support as S

#: Entries per fixture, from the journals and folder names on disk.
SIZE = {
    "mysql-v5": 1,
    "pg-v5-features": 1,
    "pg-v6-rename": 2,
    "pg-v7-chain": 2,
    "pg-v7-features": 1,
    "pg-v7-pair": 1,
    "pg-v7-rename": 2,
    "sqlite-v6": 2,
    "v10-entities-chain": 3,
    "v10-entities-indexdeltas": 2,
    "v10-entities-pair": 1,
    "v8-entities-chain": 2,
    "v8-entities-features": 1,
    "v8-entities-pair": 1,
    "v9-entities-features": 1,
}

#: ``meta/_journal.json`` version, which moves independently of the snapshot version.
JOURNAL_VERSION = {
    "mysql-v5": "7",
    "pg-v5-features": "5",
    "pg-v6-rename": "6",
    "pg-v7-chain": "7",
    "pg-v7-features": "7",
    "pg-v7-pair": "7",
    "pg-v7-rename": "7",
    "sqlite-v6": "7",
}

#: What each Kit wrote as its snapshot version, per entry.
SNAPSHOT_VERSION = {
    "mysql-v5": ["5"],
    "pg-v5-features": ["5"],
    "pg-v6-rename": ["6", "6"],
    "pg-v7-chain": ["7", "7"],
    "pg-v7-features": ["7"],
    "pg-v7-pair": ["7"],
    "pg-v7-rename": ["7", "7"],
    "sqlite-v6": ["6", "6"],
    "v10-entities-chain": ["10", "10", "10"],
    "v10-entities-indexdeltas": ["10", "10"],
    "v10-entities-pair": ["10"],
    "v8-entities-chain": ["8", "8"],
    "v8-entities-features": ["8"],
    "v8-entities-pair": ["8"],
    "v9-entities-features": ["9"],
}


class Layouts(unittest.TestCase):
    def test_the_two_layouts_are_detected(self):
        for name in S.JOURNAL_LAYOUT:
            with self.subTest(fixture=name):
                self.assertEqual(S.series(name).layout, "journal")
        for name in S.FOLDER_LAYOUT:
            with self.subTest(fixture=name):
                self.assertEqual(S.series(name).layout, "folder")

    def test_the_journal_version_is_kept_as_written(self):
        for name, version in JOURNAL_VERSION.items():
            with self.subTest(fixture=name):
                self.assertEqual(S.series(name).journal_version, version)

    def test_a_folder_layout_series_has_no_journal(self):
        for name in S.FOLDER_LAYOUT:
            with self.subTest(fixture=name):
                series = S.series(name)
                self.assertIsNone(series.journal_version)
                self.assertTrue(all(e.when is None for e in series.entries), "no timestamps to read")

    def test_loading_the_journal_file_finds_the_same_series(self):
        for name in S.JOURNAL_LAYOUT:
            with self.subTest(fixture=name):
                from_journal = snapshots.load(S.DRIZZLE / name / "meta" / "_journal.json")
                self.assertEqual(snapshots.digest(from_journal), snapshots.digest(S.latest(name)))

    def test_load_migrations_refuses_a_single_document(self):
        path = S.DRIZZLE / "pg-v7-features" / "meta" / "0000_snapshot.json"
        with self.assertRaises(snapshots.MalformedSnapshotError) as caught:
            snapshots.load_migrations(path)
        self.assertIn("is a single document", str(caught.exception))

    def test_load_migrations_refuses_a_file_that_is_not_a_directory(self):
        with self.assertRaises(snapshots.MalformedSnapshotError):
            snapshots.load_migrations(S.DRIZZLE / "pg-v7-features" / "0000_init.sql")


class Entries(unittest.TestCase):
    def test_sizes(self):
        for name, size in SIZE.items():
            with self.subTest(fixture=name):
                series = S.series(name)
                self.assertEqual(len(series), size)
                self.assertEqual(len(series.entries), size)
                self.assertEqual([e.idx for e in series], list(range(size)), "idx is the position")
                self.assertEqual(series[-1] is series.entries[-1], True)
                self.assertEqual([e.name for e in series], [e.tag for e in series])

    def test_the_series_iterates_in_order(self):
        series = S.series("pg-v7-chain")
        self.assertEqual([e.tag for e in series], ["0000_base", "0001_rework"])
        self.assertEqual(len(list(iter(series))), 2)

    def test_tags_and_sql_files(self):
        for name in S.JOURNAL_LAYOUT:
            with self.subTest(fixture=name):
                for entry in S.series(name).entries:
                    self.assertEqual(entry.tag, f"{entry.idx:04d}_{entry.tag.split('_', 1)[1]}")
                    self.assertEqual(entry.sql_path.name, f"{entry.tag}.sql")
                    self.assertEqual(entry.snapshot_path.name, f"{entry.idx:04d}_snapshot.json")
        for name in S.FOLDER_LAYOUT:
            with self.subTest(fixture=name):
                for entry in S.series(name).entries:
                    self.assertEqual(entry.snapshot_path.name, "snapshot.json")
                    self.assertEqual(entry.sql_path.name, "migration.sql")
                    self.assertEqual(entry.tag, entry.snapshot_path.parent.name)

    def test_snapshot_versions(self):
        for name, versions in SNAPSHOT_VERSION.items():
            with self.subTest(fixture=name):
                self.assertEqual([e.version for e in S.series(name).entries], versions)

    def test_breakpoints_default_to_true(self):
        for name in S.DRIZZLE_FIXTURES:
            self.assertTrue(all(e.breakpoints for e in S.series(name).entries), name)

    def test_sql_is_read_lazily_from_the_file(self):
        entry = S.entry("pg-v7-chain", 0)
        self.assertEqual(
            entry.sql(),
            (S.DRIZZLE / "pg-v7-chain" / "0000_base.sql").read_text(encoding="utf-8"),
        )
        self.assertIn('CREATE SCHEMA "core"', entry.sql())
        self.assertIn("--> statement-breakpoint", S.entry("pg-v7-chain", 1).sql())

    def test_the_derived_fixtures_say_so_in_their_sql(self):
        """make_derived.py has no Kit to ask, and a placeholder must not read as real SQL."""
        text = S.entry("v9-entities-features", 0).sql()
        self.assertTrue(text.startswith("-- derived fixture"), text[:40])
        self.assertIn("no SQL was generated", text)

    def test_dialects(self):
        expected = {"mysql-v5": "mysql", "sqlite-v6": "sqlite"}
        for name in S.DRIZZLE_FIXTURES:
            with self.subTest(fixture=name):
                self.assertEqual(S.series(name).dialect, expected.get(name, "postgresql"))

    def test_no_real_fixture_warns(self):
        for name in S.DRIZZLE_FIXTURES:
            with self.subTest(fixture=name):
                self.assertEqual(S.series(name).warnings, [])


class Links(unittest.TestCase):
    def test_the_first_snapshot_follows_the_origin_id(self):
        self.assertEqual(snapshots.ORIGIN_ID, "00000000-0000-0000-0000-000000000000")
        for name in S.DRIZZLE_FIXTURES:
            with self.subTest(fixture=name):
                self.assertEqual(S.series(name).entries[0].prevIds, [snapshots.ORIGIN_ID])

    def test_each_snapshot_follows_the_one_before_it(self):
        for name in S.DRIZZLE_FIXTURES:
            series = S.series(name)
            for previous, current in zip(series.entries, list(series.entries)[1:]):
                with self.subTest(fixture=name, tag=current.tag):
                    self.assertEqual(current.prevIds, [previous.schema.id])

    def test_ids_are_unique_within_a_series(self):
        for name in S.DRIZZLE_FIXTURES:
            ids = [e.schema.id for e in S.series(name).entries]
            self.assertEqual(len(ids), len(set(ids)), name)

    def test_the_rename_series_reuses_the_same_ids_as_its_1_x_twin(self):
        """make_derived.py kept the ids so that cross-generation chains stay comparable."""
        self.assertEqual(
            S.entry("pg-v6-rename", 0).schema.id, S.entry("v8-entities-chain", 0).schema.id
        )
        self.assertEqual(
            S.entry("pg-v6-rename", 1).schema.id, S.entry("v8-entities-chain", 1).schema.id
        )

    def test_the_v8_and_v10_chains_share_a_base_state(self):
        self.assertEqual(
            snapshots.digest(S.entry("v8-entities-chain", 0).schema),
            snapshots.digest(S.entry("v8-entities-features", 0).schema),
        )
        self.assertEqual(
            snapshots.digest(S.entry("v10-entities-indexdeltas", 0).schema),
            snapshots.digest(S.entry("v10-entities-chain", 0).schema),
        )

    def test_the_round_trip_keeps_the_identity(self):
        """``id`` and ``prevIds`` are serialized, so a chain can be re-derived from canonical JSON."""
        for name in ("pg-v7-chain", "v10-entities-chain"):
            schema = S.latest(name)
            clone = snapshots.loads(snapshots.dumps(schema))
            with self.subTest(fixture=name):
                self.assertEqual(clone.id, schema.id)
                self.assertEqual(clone.prevIds, schema.prevIds)
                self.assertEqual(snapshots.digest(clone), snapshots.digest(schema))


class Latest(unittest.TestCase):
    def test_load_on_a_folder_is_the_last_entry(self):
        for name in S.DRIZZLE_FIXTURES:
            with self.subTest(fixture=name):
                self.assertEqual(S.series(name).latest, S.series(name).entries[-1].schema)
                self.assertEqual(snapshots.digest(snapshots.load(S.DRIZZLE / name)), snapshots.digest(S.latest(name)))

    def test_load_on_one_snapshot_is_that_entry_alone(self):
        for name in S.DRIZZLE_FIXTURES:
            for index, path in enumerate(S.documents(name)):
                if S.read(path).get("type") == "diff":
                    continue  # a delta needs its folder; covered in test_entities
                with self.subTest(fixture=name, index=index):
                    loaded = snapshots.load(path)
                    self.assertEqual(loaded.id, S.entry(name, index).schema.id)
                    self.assertEqual(snapshots.digest(loaded), snapshots.digest(S.entry(name, index).schema))

    def test_an_empty_series_has_no_latest(self):
        series = S.series("pg-v7-features")
        self.assertEqual(len(series), 1)
        empty = snapshots.MigrationSeries(dialect="postgresql", entries=[])
        self.assertEqual(len(empty), 0)
        with self.assertRaises(snapshots.SnapshotChainError) as caught:
            empty.latest
        self.assertIn("has no entries", str(caught.exception))


class ChainWalk(unittest.TestCase):
    """Every link error the loader can find, exercised on the invalid fixtures."""

    def check(self, name, needle):
        with self.subTest(fixture=name):
            with self.assertRaises(snapshots.SnapshotChainError) as caught:
                snapshots.load_migrations(S.INVALID / name)
            self.assertIn(needle, str(caught.exception))
            return str(caught.exception)

    def test_parent_collision_is_reported_with_both_files(self):
        data = [json.loads(p.read_text()) for p in sorted((S.INVALID / "chain-parent-collision" / "meta").glob("*_snapshot.json"))]
        shared = data[1]["prevId"]
        self.assertEqual(data[2]["prevId"], shared)
        message = self.check("chain-parent-collision", "both point at parent")
        self.assertIn("0002_snapshot.json", message)
        self.assertIn("0001_snapshot.json", message)
        self.assertIn(shared, message)

    def test_a_broken_link_names_both_ends(self):
        message = self.check("chain-broken-link", "but the previous snapshot is")
        self.assertIn("99999999-9999-4999-8999-999999999999", message)
        self.assertIn(S.entry("pg-v7-features", 0).schema.id[:8] if False else "11111111-1111-4111-8111-111111111111", message)

    def test_one_snapshot_cannot_claim_two_parents(self):
        self.check("chain-duplicate-id", "used more than once")

    def test_the_dialect_must_hold_across_the_series(self):
        self.check("chain-dialect-mismatch", "uses dialect 'sqlite' but the series is 'postgresql'")

    def test_the_journal_dialect_is_checked_against_the_snapshot(self):
        self.check("chain-journal-dialect", "the journal declares dialect 'mysql'")

    def test_a_journal_entry_without_a_snapshot(self):
        self.check("chain-missing-snapshot", "journal entry '0000_ghost'")

    def test_an_ambiguous_sql_file(self):
        self.check("chain-ambiguous-sql", "0000 matches several SQL files")

    def test_an_empty_journal_loads_and_then_has_no_latest(self):
        series = snapshots.load_migrations(S.INVALID / "chain-empty-journal")
        self.assertEqual(len(series), 0)
        self.assertEqual(series.warnings, [])
        with self.assertRaises(snapshots.SnapshotChainError):
            series.latest

    def test_a_delta_without_its_parents_in_the_folder(self):
        self.check("folder-delta-orphan", "delta snapshot whose parent state")

    def test_a_folder_with_nothing_loadable(self):
        self.check("folder-no-snapshot", "has neither meta/_journal.json nor")

    def test_the_warning_style_cases_load_with_exactly_the_expected_notes(self):
        series = snapshots.load_migrations(S.INVALID / "chain-stale-timestamps")
        self.assertEqual(len(series), 3)
        self.assertEqual(len(series.warnings), 2, series.warnings)
        self.assertIn("does not follow the previous entry's timestamp", series.warnings[0])
        self.assertIn("'0002_third' has idx 3 at position 2", series.warnings[1])

    def test_breakpoints_are_not_a_chain_condition(self):
        """Every Kit journal here sets breakpoints; the loader records it per entry."""
        for folder in ("chain-stale-timestamps", "chain-broken-link"):
            with self.subTest(folder=folder):
                try:
                    series = snapshots.load_migrations(S.INVALID / folder)
                except snapshots.SnapshotChainError:
                    continue
                self.assertTrue(all(e.breakpoints for e in series.entries))

    def test_the_journal_of_a_valid_series_is_the_order_authority(self):
        """Entries are read in journal order, not file-name order."""
        journal = S.read(S.DRIZZLE / "sqlite-v6" / "meta" / "_journal.json")
        self.assertEqual([e["tag"] for e in journal["entries"]], ["0000_init", "0001_alter"])
        self.assertEqual([e.tag for e in S.series("sqlite-v6").entries], ["0000_init", "0001_alter"])

    def test_a_multi_parent_delta_warns_and_merges_both_states(self):
        """Kit 1.x records several ``prevIds`` for a squashed migration; both parents are replayed."""
        base = S.entity("v10-entities-pair", 0)
        origin, first, second = base["id"], "aaaa1111-1111-4111-8111-111111111111", "bbbb2222-2222-4222-8222-222222222222"
        docs = {
            "20260101000000_base": {
                "version": "10", "type": "base", "dialect": "postgres",
                "id": origin, "prevIds": base["prevIds"], "ddl": S.rows("v10-entities-pair", 0),
            },
            "20260101000100_beta": {
                "version": "10", "type": "diff", "dialect": "postgres",
                "id": first, "prevIds": [origin],
                "deltas": [{"op": "create", "row": {"entityType": "schemas", "name": "beta"}}],
            },
            "20260101000200_merge": {
                "version": "10", "type": "diff", "dialect": "postgres",
                "id": second, "prevIds": [first, origin],
                "deltas": [{"op": "create", "row": {"entityType": "schemas", "name": "gamma"}}],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            for tag, document in docs.items():
                folder = root / tag
                folder.mkdir()
                (folder / "snapshot.json").write_text(json.dumps(document), encoding="utf-8")
            series = snapshots.load_migrations(root)

        self.assertEqual(len(series), 3)
        self.assertEqual(
            series.warnings, [f"20260101000200_merge merges 2 parents: {first}, {origin}"]
        )
        merged = series.entries[-1].schema
        self.assertEqual(merged.schemas, ["beta", "gamma", "inventory"])
        self.assertEqual([t.qualified_name for t in merged.tables], ["inventory.parts", "public.widgets"])
        # Merging only the base state would have lost beta, which the first parent added.
        self.assertEqual(series.entries[1].schema.schemas, ["beta", "inventory"])


class Provenance(unittest.TestCase):
    def test_each_entry_keeps_where_it_came_from(self):
        nested = S.entry("pg-v7-features", 0).schema.provenance
        self.assertEqual(nested["kind"], "drizzle-nested")
        self.assertEqual(nested["upstreamVersion"], "7")
        self.assertEqual(nested["dialect"], "postgresql")
        self.assertTrue(nested["path"].endswith("pg-v7-features/meta/0000_snapshot.json"))

        entity = S.entry("v10-entities-chain", 1).schema.provenance
        self.assertEqual(entity["kind"], "drizzle-entities")
        self.assertEqual(entity["snapshotType"], "diff")
        self.assertEqual(entity["upstreamVersion"], "10")

        native = S.native("full").provenance
        self.assertIsNone(native)

    def test_provenance_does_not_affect_identity(self):
        schema = S.latest("pg-v7-features")
        clone = snapshots.loads(snapshots.dumps(schema))
        self.assertNotEqual(schema.provenance, clone.provenance)
        self.assertEqual(snapshots.digest(schema), snapshots.digest(clone))


if __name__ == "__main__":
    unittest.main()
