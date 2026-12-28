"""Ordered ``*.sql`` files, directives, journals and the atomic-write helpers."""

from __future__ import annotations

import json
import unittest

from d1kit import (
    Journal,
    JournalEntry,
    Migration,
    atomic_write_text,
    compute_checksum,
    load_journal,
    load_migrations,
    migrations_from_strings,
    order_from_filename,
    parse_directives,
    write_journal,
)
from d1kit.errors import (
    DuplicateMigrationOrderError,
    JournalError,
    MigrationFileError,
    MigrationSourceError,
)
from d1kit.journal import JOURNAL_FILE, journal_path, write_json_atomic
from d1kit.testing import make_migration_dir

from ._support import NoNetworkCase

INIT = """-- 0001_init.sql
-- d1kit: group=baseline
CREATE TABLE users (
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL
);
CREATE UNIQUE INDEX users_email ON users (email);
"""

SEED = """-- d1kit: group=baseline
INSERT INTO users (email) VALUES ('a@example.com');
INSERT INTO users (email) VALUES ('b@example.com');
"""

NOTES = """-- d1kit: idempotent
CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT);
"""

BAD = "INSERTZ INTO users VALUES (1);"


class MigrationObjectTest(unittest.TestCase):
    def test_checksum_is_sha256_of_raw_bytes(self) -> None:
        data = b"SELECT 1;\n"
        migration = Migration.from_bytes(data, name="0001_x")
        self.assertEqual(migration.checksum, compute_checksum(data))
        self.assertEqual(len(migration.checksum), 64)

    def test_crlf_change_is_a_different_checksum(self) -> None:
        a = Migration.from_bytes(b"SELECT 1;\r\n", name="0001_x")
        b = Migration.from_bytes(b"SELECT 1;\n", name="0001_x")
        self.assertNotEqual(a.checksum, b.checksum)

    def test_directives_only_read_above_first_statement(self) -> None:
        migration = Migration.from_bytes(
            b"-- d1kit: idempotent\nSELECT 1;\n-- d1kit: group=later\n", name="0001_x"
        )
        self.assertTrue(migration.idempotent)
        self.assertIsNone(migration.group)

    def test_directive_parsing(self) -> None:
        self.assertEqual(
            parse_directives("-- d1kit: group=g1\n-- d1kit: no-transaction\nSELECT 1;"),
            {"group": "g1", "no-transaction": ""},
        )

    def test_explicit_false_disables_a_flag(self) -> None:
        migration = Migration.from_bytes(
            b"-- d1kit: idempotent=false\n-- d1kit: no-transaction=0\nSELECT 1;", name="0001_x"
        )
        self.assertFalse(migration.idempotent)
        self.assertFalse(migration.no_transaction)

    def test_flags_from_directives(self) -> None:
        migration = Migration.from_bytes(
            b"-- d1kit: no-transaction\nALTER TABLE a DROP COLUMN b;", name="0002_drop"
        )
        self.assertTrue(migration.no_transaction)
        self.assertFalse(migration.idempotent)
        self.assertEqual(migration.order_no, 2)

    def test_empty_and_comment_only_files_are_rejected(self) -> None:
        for sql in ("", "-- just a comment\n", "\n\n"):
            with self.subTest(sql=sql), self.assertRaises(MigrationFileError):
                Migration.from_bytes(sql.encode(), name="0001_x")

    def test_non_utf8_rejected(self) -> None:
        with self.assertRaises(MigrationFileError):
            Migration.from_bytes(b"\xff\xfe\x00", name="0001_x")

    def test_order_from_filename(self) -> None:
        self.assertEqual(order_from_filename("0007_add_col.sql", 0), 7)
        self.assertEqual(order_from_filename("20240101_1000_name.sql", 0), 0)
        self.assertEqual(order_from_filename("no_number.sql", 5), 5)


class DirectoryLoadTest(NoNetworkCase):
    def test_files_sort_by_leading_order(self) -> None:
        source = self.migrations([
            ("0002_seed.sql", SEED),
            ("0001_init.sql", INIT),
            ("0003_notes.sql", NOTES),
        ], journal=False)
        self.assertEqual(source.names, ("0001_init", "0002_seed", "0003_notes"))
        self.assertEqual([m.order_no for m in source.migrations], [1, 2, 3])
        self.assertEqual(source.max_order, 3)
        source.raise_if_broken()

    def test_unnumbered_files_fall_back_to_load_position(self) -> None:
        source = self.migrations([("alpha.sql", "SELECT 1;"), ("beta.sql", "SELECT 2;")],
                                 journal=False)
        self.assertEqual([m.order_no for m in source.migrations], [1, 2])

    def test_duplicate_order_is_fatal(self) -> None:
        with self.assertRaises(DuplicateMigrationOrderError):
            self.migrations([("0001_a.sql", "SELECT 1;"), ("0001_b.sql", "SELECT 2;")],
                            journal=False)

    def test_missing_directory_and_empty_dir(self) -> None:
        with self.assertRaises(MigrationSourceError):
            load_migrations(self.tmp / "nope")
        (self.tmp / "empty").mkdir()
        with self.assertRaises(MigrationSourceError):
            load_migrations(self.tmp / "empty")

    def test_groups_keep_consecutive_files_together(self) -> None:
        source = self.migrations([
            ("0001_init.sql", INIT),
            ("0002_seed.sql", SEED),
            ("0003_notes.sql", NOTES),
        ], journal=False)
        self.assertEqual(
            [(group, tuple(m.name for m in members)) for group, members in source.groups()],
            [("baseline", ("0001_init", "0002_seed")), (None, ("0003_notes",))],
        )

    def test_statement_counts_ignore_trailing_comments(self) -> None:
        source = self.migrations([("0001_init.sql", INIT + "\n-- done\n")], journal=False)
        self.assertEqual(len(source.migrations[0].statements), 2)


    def test_use_journal_false_ignores_a_present_journal(self) -> None:
        directory = make_migration_dir(self.tmp / "mig", [("0002_b.sql", "SELECT 2;"),
                                                          ("0001_a.sql", "SELECT 1;")])
        source = load_migrations(directory, use_journal=False)
        self.assertFalse(source.journal_used)
        self.assertEqual(source.names, ("0001_a", "0002_b"))
        self.assertEqual(source.problems, ())

    def test_require_contiguous_reports_gaps(self) -> None:
        directory = make_migration_dir(self.tmp / "mig", [("0001_a.sql", "SELECT 1;"),
                                                          ("0004_b.sql", "SELECT 4;")],
                                       journal=False)
        loose = load_migrations(directory, require_contiguous=False)
        self.assertEqual(loose.problems, ())
        strict = load_migrations(directory, require_contiguous=True)
        self.assertTrue(any("not contiguous" in problem for problem in strict.problems))


class JournalTest(NoNetworkCase):
    def test_journal_drives_order(self) -> None:
        directory = make_migration_dir(
            self.tmp / "mig",
            [("0002_second.sql", "SELECT 2;"), ("0001_first.sql", "SELECT 1;")],
            journal_entries=[
                {"idx": 5, "version": "7", "when": 1, "tag": "0001_first", "breakpoints": True},
                {"idx": 4, "version": "7", "when": 1, "tag": "0002_second", "breakpoints": True},
            ],
        )
        source = load_migrations(directory)
        self.assertTrue(source.journal_used)
        self.assertEqual(source.names, ("0002_second", "0001_first"))
        self.assertEqual([m.order_no for m in source.migrations], [4, 5])

    def test_journal_file_mismatch_is_reported_as_problem(self) -> None:
        source = self.migrations(
            [("0001_a.sql", "SELECT 1;"), ("0002_b.sql", "SELECT 2;")],
            journal_entries=[{"idx": 0, "version": "7", "when": 1, "tag": "0001_a"}],
        )
        self.assertIn("0002_b.sql is not listed in the journal", " ".join(source.problems))
        with self.assertRaises(MigrationSourceError):
            source.raise_if_broken()

    def test_write_and_reload_round_trip(self) -> None:
        directory = self.tmp / "mig"
        directory.mkdir()
        journal = Journal(entries=()).add("0001_init", when=1700000000000)
        journal = Journal(dialect="sqlite", entries=journal.entries + (
            JournalEntry(idx=1, tag="0002_seed", when=1700000000001, breakpoints=True,
                         extra={"foo": "bar"}),
        ))
        write_journal(directory, journal)
        reloaded = load_journal(directory)
        self.assertEqual(reloaded.tags(), ("0001_init", "0002_seed"))
        self.assertEqual(reloaded.entries[1].extra.get("foo"), "bar")
        self.assertEqual(reloaded.validate(), [])

    def test_validate_reports_duplicates_and_gaps(self) -> None:
        journal = Journal(entries=(
            JournalEntry(idx=0, tag="a", when=1),
            JournalEntry(idx=0, tag="b", when=1),
        ))
        problems = journal.validate()
        self.assertIn("duplicate journal idx 0", problems)
        self.assertTrue(any("not contiguous" in p for p in problems))

    def test_add_rejects_duplicate_tag(self) -> None:
        journal = Journal(entries=()).add("x", when=1)
        with self.assertRaises(JournalError):
            journal.add("x", when=2)

    def test_malformed_journal_raises(self) -> None:
        directory = self.tmp / "mig"
        (directory / "meta").mkdir(parents=True)
        (directory / "meta" / JOURNAL_FILE).write_text("{not json", encoding="utf-8")
        with self.assertRaises(JournalError):
            load_journal(directory)

    def test_missing_journal_loads_empty(self) -> None:
        self.assertEqual(load_journal(self.tmp / "absent").entries, ())
        self.assertEqual(journal_path(self.tmp), self.tmp / "meta" / JOURNAL_FILE)

    def test_entry_json_shape(self) -> None:
        entry = JournalEntry.from_json(
            {"idx": 3, "version": "7", "when": 1700000000000, "tag": "0003_x",
             "breakpoints": True, "folder": "20260101_000000"}
        )
        self.assertEqual(entry.sql_filename, "0003_x.sql")
        self.assertEqual(entry.resolved_folder, "20260101_000000")
        self.assertEqual(entry.to_json()["tag"], "0003_x")


class AtomicWriteTest(NoNetworkCase):
    def test_text_write_replaces_atomically_and_leaves_no_temp(self) -> None:
        target = self.tmp / "deep" / "file.sql"
        atomic_write_text(target, "SELECT 1;")
        self.assertEqual(target.read_text(), "SELECT 1;")
        atomic_write_text(target, "SELECT 2;")
        self.assertEqual(target.read_text(), "SELECT 2;")
        leftovers = [p.name for p in target.parent.iterdir() if p.name.startswith(".file.sql")]
        self.assertEqual(leftovers, [])

    def test_json_write_is_valid_after_reload(self) -> None:
        target = self.tmp / "meta" / "x.json"
        write_json_atomic(target, {"entries": [{"idx": 0}]})
        self.assertEqual(json.loads(target.read_text())["entries"][0]["idx"], 0)

    def test_failed_write_keeps_previous_content(self) -> None:
        target = self.tmp / "meta" / "x.json"
        atomic_write_text(target, "old")
        try:
            write_json_atomic(target, {"bad": {1, 2}})  # not JSON-serialisable
        except TypeError:
            pass
        else:  # pragma: no cover - guard for a stdlib change
            self.fail("expected TypeError for a set value")
        self.assertEqual(target.read_text(), "old")


class FromStringsTest(unittest.TestCase):
    def test_orders_and_names(self) -> None:
        made = migrations_from_strings([("0001_a", "SELECT 1;"), ("b", "SELECT 2;")])
        self.assertEqual([(m.name, m.order_no) for m in made], [("0001_a", 1), ("b", 2)])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
