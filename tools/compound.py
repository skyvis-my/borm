"""Exercise the native SELECT renderer against SQLite's compound-query grammar."""
import sqlite3
import sys

with sqlite3.connect(":memory:") as db:
    db.executescript("CREATE TABLE notices(id INTEGER PRIMARY KEY); INSERT INTO notices VALUES (1),(2),(3);")
    rows = db.execute(sys.stdin.read(), (1, 2)).fetchall()
    if sorted(rows) != [(1,), (2,)]:
        raise AssertionError(rows)
