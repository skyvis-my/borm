"""Negative fixtures: each file or folder must fail in exactly one named way.

This is the negative half of PLAN scope 12's matrix. Every case is a real path under
``fixtures/invalid/`` and every one is reached through the public API, so a regression here
means a caller would silently accept a broken snapshot. The expected substrings are the
messages this tool actually produces; they are part of the interface because users read them.
"""

import json
import pathlib
import unittest

import snapshots
from snapshots.tests import support as S

#: One document, one error, one phrase from its message.
CASES = [
    ("not-an-object.json", snapshots.MalformedSnapshotError, "must be a JSON object"),
    ("bad-json.json", snapshots.MalformedSnapshotError, "invalid JSON"),
    ("unknown-format.json", snapshots.FormatConflictError, "someone-elses.snapshot"),
    ("unrecognized-document.json", snapshots.MalformedSnapshotError, "unrecognized document"),
    ("newer-format-version.json", snapshots.UnsupportedVersionError, "formatVersion 99"),
    ("unsupported-dialect.json", snapshots.UnsupportedDialectError, "mssql"),
    ("pg-nested-version-9.json", snapshots.UnsupportedVersionError, "only read in the 1.x entity layout"),
    ("pg-nested-version-11.json", snapshots.UnsupportedVersionError, "newer than the 7"),
    ("pg-nested-version-0.json", snapshots.UnsupportedVersionError, "predates the 1 nested format"),
    ("sqlite-nested-version-2.json", snapshots.UnsupportedVersionError, "predates the 3 nested format"),
    ("mysql-nested-version-6.json", snapshots.UnsupportedVersionError, "newer than the 5"),
    ("nested-table-no-columns.json", snapshots.MalformedSnapshotError, "must declare a columns map"),
    ("nested-table-not-an-object.json", snapshots.MalformedSnapshotError, "must be an object"),
    ("nested-column-no-type.json", snapshots.MalformedSnapshotError, "needs a type"),
    ("nested-fk-no-target.json", snapshots.MalformedSnapshotError, "needs a referenced table"),
    ("nested-bad-rename-key.json", snapshots.MalformedSnapshotError, "must be a quoted path"),
    ("nested-bad-rename-arity.json", snapshots.MalformedSnapshotError, "has 3 parts, expected 2"),
    ("entity-unknown-type.json", snapshots.MalformedSnapshotError, "unknown entity type 'widgets'"),
    ("entity-rows-not-a-list.json", snapshots.MalformedSnapshotError, "must carry a ddl array"),
    ("duplicate-table.json", snapshots.DuplicateEntityError, "declared more than once"),
    ("column-missing-name.json", snapshots.MalformedSnapshotError, "'name' is required"),
    ("pk-unknown-column.json", snapshots.InvalidReferenceError, "undeclared column(s)"),
    ("fk-undeclared-target.json", snapshots.InvalidReferenceError, "undeclared table 'users'"),
    ("fk-arity-mismatch.json", snapshots.MalformedSnapshotError, "maps 2 column(s) onto 1"),
    ("policy-unknown-table.json", snapshots.InvalidReferenceError, "attached to undeclared table"),
    ("rename-unknown-kind.json", snapshots.MalformedSnapshotError, "'kind' must be schema, table or column"),
    ("rename-bad-arity.json", snapshots.MalformedSnapshotError, "expected 3"),
]

#: Delta documents, replayed against their own parent rows.
DELTA_CASES = [
    ("delta-unknown-op.json", snapshots.MalformedSnapshotError, "unknown delta operation 'mutate'"),
    ("delta-create-collision.json", snapshots.DuplicateEntityError, "which already exists"),
    ("delta-alter-missing-key.json", snapshots.MalformedSnapshotError, "does not declare"),
    ("delta-alter-no-set.json", snapshots.MalformedSnapshotError, "needs a set object"),
    ("delta-not-an-object.json", snapshots.MalformedSnapshotError, "a delta must be an object"),
]

CHAIN_CASES = [
    ("chain-parent-collision", snapshots.SnapshotChainError, "both point at parent"),
    ("chain-broken-link", snapshots.SnapshotChainError, "but the previous snapshot is"),
    ("chain-dialect-mismatch", snapshots.SnapshotChainError, "but the series is"),
    ("chain-journal-dialect", snapshots.SnapshotChainError, "the journal declares dialect"),
    ("chain-missing-snapshot", snapshots.SnapshotChainError, "which is not in"),
    ("chain-ambiguous-sql", snapshots.SnapshotChainError, "matches several SQL files"),
    ("chain-duplicate-id", snapshots.SnapshotChainError, "used more than once"),
    ("chain-empty-journal", snapshots.SnapshotChainError, "has no entries"),
    ("folder-delta-orphan", snapshots.SnapshotChainError, "whose parent state(s)"),
    ("folder-no-snapshot", snapshots.SnapshotChainError, "has neither meta/_journal.json nor"),
]

#: Codes are the machine-readable half of the contract.
CODES = {
    "malformed_snapshot": snapshots.MalformedSnapshotError,
    "unsupported_version": snapshots.UnsupportedVersionError,
    "unsupported_dialect": snapshots.UnsupportedDialectError,
    "duplicate_entity": snapshots.DuplicateEntityError,
    "invalid_reference": snapshots.InvalidReferenceError,
    "chain_error": snapshots.SnapshotChainError,
    "delta_requires_parent": snapshots.DeltaRequiresParentError,
    "format_conflict": snapshots.FormatConflictError,
}


def replay(name: str):
    """Load a delta document with the rows it carries as its own parent state."""
    path = S.INVALID / name
    data = S.read(path)
    return snapshots.from_drizzle(data, path=str(path), state=snapshots.snapshot_rows(data))


def loads_(name: str):
    return snapshots.load(S.INVALID / name)


def call(name: str):
    """How a fixture is reached: a delta needs its parent handed in, the rest load directly."""
    return replay if name.startswith("delta-") else loads_


#: ``(fixture, error, phrase, how to load it)`` for every single-document case.
CALLS = [(name, error, needle, call(name)) for name, error, needle in CASES + DELTA_CASES]


class Documents(unittest.TestCase):
    def test_each_document_fails_as_described(self):
        for name, error, needle, load_it in CALLS:
            with self.subTest(fixture=name):
                with self.assertRaises(error) as caught:
                    load_it(name)
                self.assertIn(needle, str(caught.exception))

    def test_every_error_names_the_file(self):
        """A diagnostic that does not say which of 32 files is broken is not a diagnostic."""
        for name, _, _, load_it in CALLS:
            with self.subTest(fixture=name):
                try:
                    load_it(name)
                except snapshots.SnapshotError as error:
                    self.assertEqual(error.path, str(S.INVALID / name))
                    self.assertTrue(str(error).startswith(str(S.INVALID / name)))
                else:
                    self.fail(f"{name} did not raise")

    def test_malformed_errors_blame_a_field_when_one_is_blameable(self):
        """The document-level cases have no field to name, so the message carries the path."""
        blames = {
            "column-missing-name.json": ("column", "name"),
            "delta-alter-missing-key.json": ("delta", "key"),
            "delta-alter-no-set.json": ("delta", "set"),
            "delta-not-an-object.json": ("delta", None),
            "delta-unknown-op.json": ("delta", "op"),
            "entity-rows-not-a-list.json": ("snapshot", "ddl"),
            "entity-unknown-type.json": ("ddl", "entityType"),
            "fk-arity-mismatch.json": ("foreignKey", "referencedColumns"),
            "nested-bad-rename-arity.json": ("rename", None),
            "nested-bad-rename-key.json": ("rename", None),
            "nested-column-no-type.json": ("column", "type"),
            "nested-fk-no-target.json": ("foreignKey", "tableTo"),
            "nested-table-no-columns.json": ("table", "columns"),
            "nested-table-not-an-object.json": ("table", None),
            "rename-bad-arity.json": ("rename", "from"),
            "rename-unknown-kind.json": ("rename", "kind"),
        }
        for name, (entity, field) in blames.items():
            with self.subTest(fixture=name):
                try:
                    call(name)(name)
                except snapshots.MalformedSnapshotError as error:
                    self.assertEqual((error.entity, error.field), (entity, field))
                else:
                    self.fail(f"{name} did not raise")
        for name in ("not-an-object.json", "bad-json.json", "unrecognized-document.json"):
            with self.subTest(fixture=name):
                try:
                    loads_(name)
                except snapshots.MalformedSnapshotError as error:
                    self.assertIsNone(error.entity)
                    self.assertIsNone(error.field)
                    self.assertTrue(str(error).startswith(str(S.INVALID / name)))

    def test_the_narrower_error_carries_the_thing_it_names(self):
        for name, expected in [
            ("pg-nested-version-11.json", ("version", "kind")),
            ("newer-format-version.json", ("version", "kind")),
            ("unsupported-dialect.json", ("dialect",)),
            ("duplicate-table.json", ("entity_type", "key")),
            ("delta-create-collision.json", ("entity_type", "key")),
        ]:
            with self.subTest(fixture=name):
                with self.assertRaises(snapshots.SnapshotError) as caught:
                    call(name)(name)
                for attribute in expected:
                    self.assertIsNotNone(getattr(caught.exception, attribute), attribute)

    def test_codes_are_unique_and_complete(self):
        self.assertEqual(len(set(CODES)), len(CODES))
        for code, error in CODES.items():
            self.assertEqual(error.code, code)
        self.assertTrue(issubclass(snapshots.SnapshotError, Exception))
        for _, error, _ in CASES + DELTA_CASES + CHAIN_CASES:
            self.assertIn(error.code, CODES, error.__name__)

    def test_a_delta_alone_asks_for_its_parent(self):
        for name, _, _ in DELTA_CASES:
            with self.subTest(fixture=name):
                with self.assertRaises(snapshots.DeltaRequiresParentError) as caught:
                    snapshots.load(S.INVALID / name)
                self.assertEqual(caught.exception.code, "delta_requires_parent")
                self.assertIn(name, str(caught.exception))

    def test_a_repairable_delta_repairs(self):
        """The negative fixtures are otherwise valid documents: fix the one wrong field."""
        path = S.INVALID / "delta-unknown-op.json"
        data = S.read(path)
        self.assertEqual(data["type"], "diff")
        self.assertEqual(data["deltas"][0]["op"], "mutate")
        data["deltas"][0]["op"] = "alter"
        schema = snapshots.from_drizzle(data, state=snapshots.snapshot_rows(data))
        self.assertTrue(schema.table("public.users").column("id").nullable, "the set body applied")

    def test_snapshot_rows_reads_the_base_rows_of_a_document(self):
        rows = snapshots.snapshot_rows(S.read(S.INVALID / "delta-unknown-op.json"))
        self.assertEqual([r["entityType"] for r in rows], ["tables", "columns"])

    def test_every_file_in_the_folder_is_claimed(self):
        """A new invalid fixture is only useful if a test runs it."""
        claimed = {name for name, _, _ in CASES + DELTA_CASES}
        present = {p.name for p in S.INVALID.iterdir() if p.is_file()}
        self.assertEqual(present - claimed, set())
        self.assertEqual(claimed - present, set())


class Chains(unittest.TestCase):
    def test_each_folder_fails_as_described(self):
        for name, error, needle in CHAIN_CASES:
            with self.subTest(fixture=name):
                with self.assertRaises(error) as caught:
                    snapshots.load_migrations(S.INVALID / name).latest
                self.assertIn(needle, str(caught.exception))

    def test_load_on_a_folder_reports_the_same_failure(self):
        for name, error, _ in CHAIN_CASES:
            with self.subTest(fixture=name):
                with self.assertRaises(error):
                    snapshots.load(S.INVALID / name)

    def test_stale_timestamps_warn_instead_of_failing(self):
        series = snapshots.load_migrations(S.INVALID / "chain-stale-timestamps")
        self.assertEqual(len(series), 3)
        self.assertEqual(len(series.warnings), 2, series.warnings)
        self.assertIn("does not follow the previous entry's timestamp", series.warnings[0])
        self.assertIn("'0002_third' has idx 3 at position 2", series.warnings[1])

    def test_a_journal_may_not_be_loaded_as_a_snapshot(self):
        journal = S.INVALID / "chain-parent-collision" / "meta" / "_journal.json"
        with self.assertRaises(snapshots.SnapshotChainError) as caught:
            snapshots.load_dict(json.loads(journal.read_text()), path=str(journal))
        self.assertIn("load_migrations", str(caught.exception))

    def test_every_folder_in_the_invalid_tree_is_claimed(self):
        claimed = {name for name, _, _ in CHAIN_CASES} | {"chain-stale-timestamps"}
        present = {p.name for p in S.INVALID.iterdir() if p.is_dir()}
        self.assertEqual(present, claimed)


class Boundaries(unittest.TestCase):
    """Failures that come from the API surface rather than a fixture file."""

    def test_a_missing_file(self):
        with self.assertRaises(snapshots.MalformedSnapshotError) as caught:
            snapshots.load(S.DRIZZLE / "pg-v7-features" / "meta" / "9999_snapshot.json")
        self.assertIn("no such snapshot", str(caught.exception))
        self.assertEqual(caught.exception.path, str(S.DRIZZLE / "pg-v7-features" / "meta" / "9999_snapshot.json"))

    def test_a_directory_that_holds_nothing_loadable(self):
        with self.assertRaises(snapshots.SnapshotChainError) as caught:
            snapshots.load_migrations(pathlib.Path(S.DRIZZLE))
        self.assertIn("has neither", str(caught.exception))

    def test_text_without_a_path_still_reports_what_is_wrong(self):
        with self.assertRaises(snapshots.MalformedSnapshotError) as caught:
            snapshots.loads('{"version": "7"}')
        self.assertIn("unrecognized document", str(caught.exception))
        self.assertIsNone(caught.exception.path)

    def test_a_format_field_on_a_drizzle_document_is_a_conflict(self):
        data = S.read(S.DRIZZLE / "pg-v7-features" / "meta" / "0000_snapshot.json")
        data["format"] = "someone-elses.snapshot"
        with self.assertRaises(snapshots.FormatConflictError) as caught:
            snapshots.load_dict(data, path="conflict.json")
        self.assertEqual(caught.exception.path, "conflict.json")


if __name__ == "__main__":
    unittest.main()
