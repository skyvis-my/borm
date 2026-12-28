"""Execute the same numbered lookup used by the PostgreSQL catalog example."""
from pathlib import Path
import sqlite3
import sys

statement = sys.stdin.read()
if "?1" not in statement or "?5" not in statement or "O'Brien" in statement:
    raise AssertionError(statement)
with sqlite3.connect(":memory:") as db:
    db.executescript(Path("build/notices.sqlite.sql").read_text())
    db.executemany("INSERT INTO notices(id,title) VALUES (?,?)",
                   [(40, "O'Brien ✓"), (42, "O'Brien ✓"), (43, "other")])
    result = db.execute(statement, ("O'Brien ✓", 42, 41, 42, 41)).fetchall()
    if result != [(42, "O'Brien ✓", None)]:
        raise AssertionError(result)
    if db.execute(statement, ("other", 42, 41, 42, 41)).fetchall():
        raise AssertionError("title mismatch should return no rows")
