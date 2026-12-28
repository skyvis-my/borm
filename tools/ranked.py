"""Run the bounded relation query on actual SQLite rows."""
from pathlib import Path
import sqlite3
import sys

with sqlite3.connect(":memory:") as db:
    db.executescript(Path("examples/catalog/relations.sql").read_text())
    rows = db.execute(sys.stdin.read(), (1, 2, 3)).fetchall()
    grouped = {author: [post for post, owner in rows if owner == author] for author in (1, 2, 3)}
    if len(rows) != 4 or grouped != {1: [13, 12], 2: [23, 22], 3: []}:
        raise AssertionError(rows)
