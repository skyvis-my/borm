"""Journal, snapshot listing, checksum sidecar and directory integrity."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cli import history
from cli import sqltext
from cli.errors import InvalidError


class HistoryTestCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="bloodflow-history-")
        self.root = Path(holder.name).resolve()
        self.migrations = self.root / "migrations"
        self.meta = self.migrations / "meta"
        self.migrations.mkdir(parents=True)
        self.meta.mkdir()
        self.addCleanup(holder.cleanup)

    def sql(self, tag, text="create table t (id text);", name=None):
        path = self.migrations / (name or "%s.sql" % tag)
        path.write_text(text, encoding="utf-8")
        return path

    def snapshot(self, tag, document=None):
        path = self.meta / ("%s_snapshot.json" % tag)
        path.write_text(json.dumps(document if document is not None
                                   else {"version": "7", "dialect": "sqlite", "data": {"tables": []}}),
                        encoding="utf-8")
        return path

    def messages(self, issues):
        return [(issue["severity"], issue["message"]) for issue in issues]

    def find(self, issues, fragment, severity=None):
        return [issue for issue in issues
                if fragment in issue["message"] and (severity is None or issue["severity"] == severity)]


class JournalTests(HistoryTestCase):
    def test_missing_journal_is_empty(self):
        journal = history.read_journal(self.meta)
        self.assertEqual({"version": "7", "dialect": "", "entries": []}, journal)

    def test_invalid_journal_is_rejected(self):
        (self.meta / "_journal.json").write_text('{"entries": 5}', encoding="utf-8")
        with self.assertRaises(InvalidError):
            history.read_journal(self.meta)
        (self.meta / "_journal.json").write_text('{"a": 1}', encoding="utf-8")
        with self.assertRaises(InvalidError):
            history.read_journal(self.meta)

    def test_new_entry_shape(self):
        entry = history.new_entry(0, "0000_init", dialect="sqlite", checksum_value="abc", when_ms=1700000000000)
        self.assertEqual({"idx": 0, "version": "7", "when": 1700000000000, "tag": "0000_init",
                          "breakpoints": True, "dialect": "sqlite", "checksum": "abc"}, entry)
        self.assertEqual("7", history.new_entry(1, "x")["version"])

    def test_add_entry_sorts_and_stamps_dialect(self):
        history.add_entry(self.meta, history.new_entry(1, "0001_b", when_ms=2))
        history.add_entry(self.meta, history.new_entry(0, "0000_a", when_ms=1), dialect="postgresql")
        journal = history.read_journal(self.meta)
        self.assertEqual(["0000_a", "0001_b"], [entry["tag"] for entry in journal["entries"]])
        self.assertEqual("postgresql", journal["dialect"])
        self.assertEqual("7", journal["version"])

    def test_add_entry_rejects_duplicate_tags(self):
        history.add_entry(self.meta, history.new_entry(0, "0000_a"))
        with self.assertRaises(InvalidError):
            history.add_entry(self.meta, history.new_entry(1, "0000_a"))

    def test_entry_for_tag(self):
        history.add_entry(self.meta, history.new_entry(0, "0000_a"))
        self.assertEqual(0, history.entry_for_tag(history.read_journal(self.meta), "0000_a")["idx"])
        self.assertIsNone(history.entry_for_tag(history.read_journal(self.meta), "nope"))

    def test_write_journal_creates_the_directory(self):
        target = self.root / "new" / "meta"
        history.write_journal(target, {"version": "7", "entries": []})
        self.assertTrue((target / "_journal.json").is_file())


class SnapshotTests(HistoryTestCase):
    def test_tag_of_and_snapshot_tag(self):
        self.assertEqual("0004", history.tag_of("0004_add_users"))
        self.assertEqual("0004", history.tag_of("0004"))
        self.assertEqual("", history.tag_of("add_users"))
        self.assertEqual("0004", history.snapshot_tag("meta/0004_snapshot.json"))

    def test_listing_and_latest_are_numeric(self):
        self.snapshot("0002")
        self.snapshot("0010")
        self.snapshot("0009")
        files = history.snapshot_files(self.meta)
        self.assertEqual(["0002_snapshot.json", "0009_snapshot.json", "0010_snapshot.json"],
                         [f.name for f in files])
        self.assertEqual("0010_snapshot.json", history.latest_snapshot(self.meta).name)

    def test_no_snapshots(self):
        self.assertEqual([], history.snapshot_files(self.meta))
        self.assertIsNone(history.latest_snapshot(self.meta))
        self.assertEqual([], history.snapshot_files(self.root / "missing"))

    def test_latest_snapshot_of_empty_schema(self):
        self.snapshot("0000", {"data": {"tables": []}})
        self.assertEqual("0000_snapshot.json", history.latest_snapshot(self.meta).name)


class ChecksumTests(HistoryTestCase):
    def test_record_and_load(self):
        migrations = [{"name": "0000_a.sql", "checksum": "aaa"}, {"name": "0001_b.sql", "checksum": "bbb"}]
        values = history.record_checksums(self.meta, migrations)
        self.assertEqual({"0000_a.sql": "aaa", "0001_b.sql": "bbb"}, values)
        document = json.loads((self.meta / "checksums.json").read_text(encoding="utf-8"))
        self.assertEqual({"version": 1, "algorithm": "sha256"}, {k: document[k] for k in ("version", "algorithm")})
        self.assertEqual(values, history.load_checksums(self.meta))

    def test_plain_map_is_also_accepted(self):
        (self.meta / "checksums.json").write_text('{"0000_a.sql": "x"}', encoding="utf-8")
        self.assertEqual({"0000_a.sql": "x"}, history.load_checksums(self.meta))

    def test_pruning_and_append(self):
        history.record_checksums(self.meta, [{"name": "0000_a.sql", "checksum": "aaa"}])
        history.record_checksums(self.meta, [{"name": "0001_b.sql", "checksum": "bbb"}], prune=False)
        self.assertEqual({"0000_a.sql": "aaa", "0001_b.sql": "bbb"}, history.load_checksums(self.meta))
        history.record_checksums(self.meta, [{"name": "0001_b.sql", "checksum": "bbb"}])
        self.assertEqual({"0001_b.sql": "bbb"}, history.load_checksums(self.meta))

    def test_invalid_sidecar(self):
        (self.meta / "checksums.json").write_text('["a"]', encoding="utf-8")
        with self.assertRaises(InvalidError):
            history.load_checksums(self.meta)
        self.assertEqual(["a"], history.read_checksum_doc(self.meta))  # raw document reader
        self.assertIsNone(history.read_checksum_doc(self.root / "nowhere"))

    def test_missing_sidecar_is_empty(self):
        self.assertEqual({}, history.load_checksums(self.meta))


class IntegrityTests(HistoryTestCase):
    def healthy(self, tag="0000_init", dialect="sqlite"):
        self.sql(tag, "create table a (id text);\n--> statement-breakpoint\ncreate table b (id text);")
        self.snapshot(tag[:4])
        entry = history.new_entry(0, tag, dialect=dialect, checksum_value=sqltext.checksum(
            self.migrations.joinpath(tag + ".sql").read_text(encoding="utf-8")))
        history.add_entry(self.meta, entry)
        history.record_checksums(self.meta, sqltext.read_sql_files(self.migrations))

    def test_clean_directory_has_no_findings(self):
        self.healthy()
        self.assertEqual([], history.integrity(self.migrations, self.meta, dialect="sqlite"))

    def test_missing_directory(self):
        issues = history.integrity(self.root / "nope")
        self.assertEqual([("warning", "migration directory does not exist")], self.messages(issues))

    def test_migration_file_not_in_journal(self):
        self.healthy()
        self.sql("0001_extra", "create table c (id text);")
        issues = history.integrity(self.migrations, self.meta)
        self.assertTrue(self.find(issues, "not listed in the journal", "error"))

    def test_journal_entry_without_file(self):
        self.healthy()
        (self.migrations / "0000_init.sql").unlink()
        issues = history.integrity(self.migrations, self.meta)
        self.assertTrue(self.find(issues, "no .sql file for tag", "error"))

    def test_non_contiguous_and_duplicate_idx(self):
        self.healthy()
        journal = history.read_journal(self.meta)
        journal["entries"].append(history.new_entry(7, "0007_ghost", when_ms=1))
        history.write_journal(self.meta, journal)
        issues = history.integrity(self.migrations, self.meta)
        self.assertTrue(self.find(issues, "non-contiguous idx 7", "error"))
        journal["entries"][1]["idx"] = 0
        history.write_journal(self.meta, journal)
        self.assertTrue(self.find(history.integrity(self.migrations, self.meta), "duplicate idx 0", "error"))

    def test_duplicate_and_missing_tags(self):
        self.healthy()
        journal = history.read_journal(self.meta)
        journal["entries"].append({"idx": 1, "version": "7", "when": 1, "tag": "0000_init"})
        history.write_journal(self.meta, journal)
        issues = self.messages(history.integrity(self.migrations, self.meta))
        self.assertTrue(any("duplicate tag" in message for _, message in issues))
        journal["entries"] = [dict(entry, tag=None) for entry in journal["entries"]]
        history.write_journal(self.meta, journal)
        self.assertTrue(any('missing "tag"' in message for _, message in
                            self.messages(history.integrity(self.migrations, self.meta))))

    def test_bad_entry_type(self):
        self.healthy()
        journal = history.read_journal(self.meta)
        journal["entries"].append("oops")
        history.write_journal(self.meta, journal)
        self.assertTrue(self.find(history.integrity(self.migrations, self.meta), "entry must be an object", "error"))

    def test_journal_checksum_mismatch(self):
        self.healthy()
        self.sql("0000_init", "create table a (id text); -- edited after generation\n")
        issues = history.integrity(self.migrations, self.meta)
        self.assertTrue(self.find(issues, "journal checksum mismatch", "error"))

    def test_sidecar_checksum_mismatch(self):
        self.healthy()
        doc = json.loads((self.meta / "checksums.json").read_text(encoding="utf-8"))
        doc["files"]["0000_init.sql"] = "0" * 64
        (self.meta / "checksums.json").write_text(json.dumps(doc), encoding="utf-8")
        self.assertTrue(self.find(history.integrity(self.migrations, self.meta), "checksums.json mismatch", "error"))

    def test_missing_snapshot_and_orphan_snapshot(self):
        self.healthy()
        (self.meta / "0000_snapshot.json").unlink()
        self.assertTrue(self.find(history.integrity(self.migrations, self.meta), "no snapshot recorded", "warning"))
        self.snapshot("0005")
        self.assertTrue(self.find(history.integrity(self.migrations, self.meta),
                                  "snapshot has no journal entry", "warning"))

    def test_invalid_snapshot_document(self):
        self.healthy()
        (self.meta / "0000_snapshot.json").write_text("nope", encoding="utf-8")
        self.assertTrue(self.find(history.integrity(self.migrations, self.meta), "invalid JSON snapshot", "error"))
        (self.meta / "0000_snapshot.json").write_text("[1]", encoding="utf-8")
        self.assertTrue(self.find(history.integrity(self.migrations, self.meta),
                                  "snapshot must be a JSON object", "error"))

    def test_breakpoint_expectation(self):
        self.healthy()
        self.sql("0000_init", "create table a (id text);\ncreate table b (id text);")
        issues = history.integrity(self.migrations, self.meta)
        self.assertTrue(self.find(issues, "journal expects statement breakpoints", "warning"))
        entry = history.read_journal(self.meta)["entries"][0]
        entry["breakpoints"] = False
        history.write_journal(self.meta, {"version": "7", "entries": [entry]})
        self.assertFalse(self.find(history.integrity(self.migrations, self.meta),
                                   "journal expects statement breakpoints"))

    def test_empty_migration_is_flagged(self):
        self.sql("0000_init", "-- nothing to do\n")
        self.snapshot("0000")
        history.add_entry(self.meta, history.new_entry(0, "0000_init", checksum_value=sqltext.checksum(
            (self.migrations / "0000_init.sql").read_text(encoding="utf-8"))))
        self.assertTrue(self.find(history.integrity(self.migrations, self.meta),
                                  "contains no executable statement", "warning"))

    def test_missing_sidecar_warns(self):
        self.healthy()
        (self.meta / "checksums.json").unlink()
        self.assertTrue(self.find(history.integrity(self.migrations, self.meta), "no checksum recorded", "warning"))

    def test_dialect_conflict(self):
        self.healthy(dialect="sqlite")
        self.assertTrue(self.find(history.integrity(self.migrations, self.meta, dialect="postgresql"),
                                  "targets sqlite but the project is postgresql", "error"))
        self.assertEqual([], history.integrity(self.migrations, self.meta, dialect="sqlite"))

    def test_broken_journal_is_reported_not_raised(self):
        self.sql("0000_init")
        (self.meta / "_journal.json").write_text('{"entries": 3}', encoding="utf-8")
        issues = history.integrity(self.migrations, self.meta)
        self.assertTrue(self.find(issues, 'expected an object with an "entries" list', "error"))

    def test_directory_without_journal_is_quiet_about_snapshots(self):
        self.sql("0000_init", "create table a (id text);")
        issues = history.integrity(self.migrations, self.meta)
        self.assertTrue(self.find(issues, "not listed in the journal", "error"))
        self.assertFalse(self.find(issues, "no snapshot recorded"))

    def test_meta_defaults_to_migrations_dir(self):
        self.healthy()
        self.assertEqual([], history.integrity(self.migrations))


class ReconcileTests(HistoryTestCase):
    def test_summary(self):
        self.sql("0000_a", "create table a (id text);")
        self.sql("0001_b", "create table b (id text);")
        self.snapshot("0000")
        history.add_entry(self.meta, history.new_entry(0, "0000_a"))
        history.record_checksums(self.meta, sqltext.read_sql_files(self.migrations))
        summary = history.reconcile(self.migrations, self.meta)
        self.assertEqual({"directory": str(self.migrations), "files": 2, "journalEntries": 1,
                          "journalTags": ["0000_a"], "latestTag": "0001_b", "snapshots": 1, "checksums": 2,
                          "journalExists": True}, summary)

    def test_empty_directory(self):
        summary = history.reconcile(self.root / "nope", self.root / "nope" / "meta")
        self.assertEqual(0, summary["files"])
        self.assertIsNone(summary["latestTag"])
        self.assertFalse(summary["journalExists"])


if __name__ == "__main__":
    unittest.main()
