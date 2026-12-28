"""Migration directory bookkeeping: journal, snapshot listing, checksum sidecar.

`migrate` (scope 14) owns *applied* history in the database. This module only
tracks what the CLI generated on disk, in a layout that stays readable by
drizzle-kit (`meta/_journal.json`, `meta/NNNN_snapshot.json`, `*.sql`).
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .errors import InvalidError
from . import sqltext


def tag_of(name: str) -> str:
    match = re.match(r"^(\d+)", str(name))
    return match.group(1) if match else ""


def read_journal(meta_dir) -> dict:
    """Return `{"version", "dialect", "entries": [...]}`, or an empty journal."""
    path = Path(meta_dir) / sqltext.JOURNAL_NAME
    if not path.is_file():
        return {"version": str(_journal_version()), "dialect": "", "entries": []}
    document = sqltext.read_json(path)
    if not isinstance(document, dict) or not isinstance(document.get("entries"), list):
        raise InvalidError("%s: expected an object with an \"entries\" list" % path)
    document.setdefault("dialect", "")
    return document


def _journal_version() -> int:
    return 7


def write_journal(meta_dir, journal: dict) -> Path:
    path = Path(meta_dir) / sqltext.JOURNAL_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(journal, indent=2) + "\n", encoding="utf-8")
    return path


def new_entry(index: int, tag: str, dialect: str = "", checksum_value: str = "",
              when_ms: int = None, breakpoints: bool = True) -> dict:
    entry = {
        "idx": index,
        "version": str(_journal_version()),
        "when": int(time.time() * 1000) if when_ms is None else int(when_ms),
        "tag": tag,
        "breakpoints": breakpoints,
    }
    if dialect:
        entry["dialect"] = dialect
    if checksum_value:
        entry["checksum"] = checksum_value
    return entry


def add_entry(meta_dir, entry: dict, dialect: str = "") -> dict:
    journal = read_journal(meta_dir)
    entries = journal["entries"]
    if any(item.get("tag") == entry["tag"] for item in entries):
        raise InvalidError("%s: journal already has an entry tagged %r" % (meta_dir, entry["tag"]))
    entries.append(entry)
    journal["entries"] = sorted(entries, key=lambda item: item.get("idx", 0))
    if dialect and not journal.get("dialect"):
        journal["dialect"] = dialect
    write_journal(meta_dir, journal)
    return journal


def entry_for_tag(journal: dict, tag: str):
    for entry in journal.get("entries", []):
        if entry.get("tag") == tag:
            return entry
    return None


def snapshot_files(meta_dir) -> list:
    base = Path(meta_dir)
    if not base.is_dir():
        return []
    files = [f for f in base.glob("*_snapshot.json") if f.is_file()]
    return sorted(files, key=lambda f: (tag_of(f.stem) or "9999", f.name))


def latest_snapshot(meta_dir):
    files = snapshot_files(meta_dir)
    return files[-1] if files else None


def snapshot_tag(path) -> str:
    return tag_of(Path(path).stem)


def load_checksums(meta_dir) -> dict:
    document = sqltext.read_json(Path(meta_dir) / sqltext.CHECKSUM_NAME)
    if document is None:
        return {}
    if not isinstance(document, dict):
        raise InvalidError("%s: expected an object of name -> checksum" % (Path(meta_dir) / sqltext.CHECKSUM_NAME))
    files = document.get("files")
    if isinstance(files, dict):
        return {str(name): str(value) for name, value in files.items()}
    return {str(name): str(value) for name, value in document.items() if isinstance(value, str)}


def record_checksums(meta_dir, migrations, prune: bool = True) -> dict:
    path = Path(meta_dir) / sqltext.CHECKSUM_NAME
    values = load_checksums(meta_dir) if path.is_file() else {}
    names = set()
    for migration in migrations:
        names.add(migration["name"])
        values[migration["name"]] = migration["checksum"]
    if prune:
        values = {name: value for name, value in values.items() if name in names}
    sqltext.write_json(path, {"version": 1, "algorithm": "sha256", "files": values})
    return values


def read_checksum_doc(meta_dir):
    return sqltext.read_json(Path(meta_dir) / sqltext.CHECKSUM_NAME)


def integrity(migrations_dir, meta_dir=None, dialect: str = "") -> list:
    """Findings about the on-disk migration set: `[{severity, path, message}]`."""
    migrations_dir = Path(migrations_dir)
    meta_dir = Path(meta_dir) if meta_dir else migrations_dir / "meta"
    issues = []
    if not migrations_dir.exists():
        issues.append(_issue("warning", migrations_dir, "migration directory does not exist"))
        return issues
    if not migrations_dir.is_dir():
        issues.append(_issue("error", migrations_dir, "migration path is not a directory"))
        return issues
    migrations = sqltext.read_sql_files(migrations_dir)
    try:
        journal = read_journal(meta_dir)
    except InvalidError as exc:
        issues.append(_issue("error", Path(meta_dir) / sqltext.JOURNAL_NAME, exc.message))
        journal = {"entries": []}
    checksums = load_checksums(meta_dir)
    has_journal = (meta_dir / sqltext.JOURNAL_NAME).is_file()
    entries = journal.get("entries", [])
    seen_idx, seen_tag = set(), set()
    for position, entry in enumerate(entries):
        path_label = "%s.entries[%d]" % (Path(meta_dir) / sqltext.JOURNAL_NAME, position)
        if not isinstance(entry, dict):
            issues.append(_issue("error", path_label, "entry must be an object"))
            continue
        idx = entry.get("idx")
        tag = entry.get("tag")
        if not isinstance(idx, int):
            issues.append(_issue("error", path_label, "\"idx\" must be an integer"))
        elif idx in seen_idx:
            issues.append(_issue("error", path_label, "duplicate idx %s" % idx))
        else:
            if idx != position:
                issues.append(_issue("error", path_label, "non-contiguous idx %s (expected %s)" % (idx, position)))
            seen_idx.add(idx)
        if not tag:
            issues.append(_issue("error", path_label, "entry is missing \"tag\""))
        elif tag in seen_tag:
            issues.append(_issue("error", path_label, "duplicate tag %r" % tag))
        seen_tag.add(tag)
        matches = [m for m in migrations if m["stem"] == tag or m["name"] == "%s.sql" % tag]
        if not matches:
            issues.append(_issue("error", path_label, "no .sql file for tag %r" % tag))
            continue
        migration = matches[0]
        statements = migration["statements"]
        markers = migration["sql"].count(sqltext.BREAKPOINT)
        if not statements:
            issues.append(_issue("warning", migration["path"], "migration contains no executable statement"))
        elif entry.get("breakpoints") and len(statements) > 1 and not markers:
            # A single statement needs no separator, so only multi-statement files are checked.
            issues.append(_issue("warning", migration["path"],
                                 "journal expects statement breakpoints but the file has none"))
        elif not entry.get("breakpoints") and markers:
            issues.append(_issue("warning", migration["path"],
                                 "file has statement breakpoints but the journal entry says breakpoints=false"))
        recorded = entry.get("checksum")
        if recorded and recorded != migration["checksum"]:
            issues.append(_issue("error", migration["path"], "content changed after generation (journal checksum mismatch)"))
        sidecar = checksums.get(migration["name"])
        if sidecar and sidecar != migration["checksum"]:
            issues.append(_issue("error", migration["path"], "content changed after generation (checksums.json mismatch)"))
        snapshot_prefix = tag_of(tag)
        snapshot = meta_dir / ("%s_snapshot.json" % snapshot_prefix)
        has_snapshot = snapshot.is_file() or any(
            snapshot_tag(path) == snapshot_prefix or path.stem == tag for path in snapshot_files(meta_dir)
        )
        if has_snapshot:
            candidates = [path for path in snapshot_files(meta_dir)
                          if snapshot_tag(path) == snapshot_prefix or path.stem == tag] or [snapshot]
            document = sqltext.read_json(candidates[0])
            if document is None:
                issues.append(_issue("error", candidates[0], "invalid JSON snapshot"))
            elif not isinstance(document, dict):
                issues.append(_issue("error", candidates[0], "snapshot must be a JSON object"))
        elif has_journal:
            issues.append(_issue("warning", snapshot, "no snapshot recorded for this entry"))
    journal_tags = {entry.get("tag") for entry in entries if isinstance(entry, dict) and entry.get("tag")}
    journal_numbers = {tag_of(tag) for tag in journal_tags}
    for migration in migrations:
        if migration["tag"] not in journal_tags:
            issues.append(_issue("error", migration["path"], "migration file is not listed in the journal"))
        if not checksums.get(migration["name"]) and has_journal:
            issues.append(_issue("warning", migration["path"], "no checksum recorded in meta/%s" % sqltext.CHECKSUM_NAME))
    for snapshot in snapshot_files(meta_dir):
        if tag_of(snapshot.stem) not in journal_numbers:
            issues.append(_issue("warning", snapshot, "snapshot has no journal entry"))
    if dialect:
        for entry in entries:
            entry_dialect = entry.get("dialect")
            if entry_dialect and entry_dialect != dialect:
                issues.append(_issue("error", Path(meta_dir) / sqltext.JOURNAL_NAME,
                                     "entry %r targets %s but the project is %s"
                                     % (entry.get("tag"), entry_dialect, dialect)))
    return issues


def _issue(severity: str, path, message: str) -> dict:
    return {"severity": severity, "path": str(path), "message": message}


def reconcile(migrations_dir, meta_dir=None) -> dict:
    """Compact directory summary used by status/plan output."""
    migrations_dir = Path(migrations_dir)
    meta_dir = Path(meta_dir) if meta_dir else migrations_dir / "meta"
    migrations = sqltext.read_sql_files(migrations_dir)
    journal = read_journal(meta_dir) if (meta_dir / sqltext.JOURNAL_NAME).is_file() else {"entries": []}
    tags = [entry.get("tag") for entry in journal.get("entries", []) if isinstance(entry, dict)]
    return {
        "directory": str(migrations_dir),
        "files": len(migrations),
        "journalEntries": len(journal.get("entries", [])),
        "journalTags": tags,
        "latestTag": migrations[-1]["tag"] if migrations else None,
        "snapshots": len(snapshot_files(meta_dir)),
        "checksums": len(load_checksums(meta_dir)),
        "journalExists": (meta_dir / sqltext.JOURNAL_NAME).is_file(),
    }
