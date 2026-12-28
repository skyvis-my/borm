"""Test helpers: disposable migration directories and SQLite databases."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

def migration_dir(files: dict[str, str]) -> str:
    """Create a throwaway directory holding the named ``.sql`` files."""
    root = tempfile.mkdtemp(prefix="bfmig.")
    for name, content in files.items():
        path = os.path.join(root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
    return root


def write_file(root: str, name: str, content: str) -> str:
    path = os.path.join(root, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return path


def read_file(root: str, name: str) -> str:
    with open(os.path.join(root, name), encoding="utf-8") as fh:
        return fh.read()


def remove_file(root: str, name: str) -> None:
    os.remove(os.path.join(root, name))


def rows(conn, sql: str, params=()) -> list[tuple]:
    return conn.execute(sql, params).fetchall()


def table_exists(conn, name: str) -> bool:
    return bool(
        rows(conn, "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,))
    )


def history(conn) -> list[dict]:
    """History rows oldest first. Empty when the engine has never run here."""
    cols = ("migration_id", "checksum", "status", "kind", "started_at", "applied_at",
            "duration_ms", "attempts", "batch", "error")
    if not table_exists(conn, "_bloodflow_migrations"):
        return []
    got = rows(
        conn,
        "SELECT " + ", ".join(cols) + " FROM _bloodflow_migrations ORDER BY started_at, migration_id",
    )
    return [dict(zip(cols, row)) for row in got]


def history_ids(conn, status: str | None = None) -> list[str]:
    if status is None:
        return [r["migration_id"] for r in history(conn)]
    return [r["migration_id"] for r in history(conn) if r["status"] == status]


def progress(conn) -> list[tuple]:
    try:
        return rows(conn, "SELECT migration_id, cursor, passes FROM _bloodflow_backfill_progress")
    except sqlite3.OperationalError:
        return []


class SQLiteCase(unittest.TestCase):
    """Base class owning one temporary database file per test."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="bfdbs.")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.db_path = os.path.join(self.tmp, "app.db")
        self._conns: list[sqlite3.Connection] = []

    def conn(self, **kwargs) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, **kwargs)
        self._conns.append(conn)
        self.addCleanup(conn.close)
        return conn

    def new_migration_dir(self, files: dict[str, str]) -> str:
        root = migration_dir(files)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        return root
