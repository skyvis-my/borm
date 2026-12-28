"""Exercise the native SELECT renderer against SQLite's compound-query grammar."""
import json
from pathlib import Path
import sqlite3
import sys

with sqlite3.connect(":memory:") as db:
    db.executescript(Path("build/notices.sqlite.sql").read_text())
    model, = json.loads(Path("build/notices.json").read_text())["tables"]
    columns = [row[1] for row in db.execute("PRAGMA table_info(notices)")]
    if columns != [col["name"] for col in model["columns"]] or model["primaryKey"]["columns"] != ["id"]:
        raise AssertionError(model)
    db.executemany("INSERT INTO notices(id,title) VALUES (?,?)", [(1,"a"),(2,"b"),(3,"c")])
    if db.execute("SELECT count(*) FROM notices WHERE priority=0 AND created_at IS NOT NULL").fetchone() != (3,):
        raise AssertionError("Missing server defaults")
    rows = db.execute(sys.stdin.read(), (1, 2)).fetchall()
    if sorted(rows) != [(1,), (2,)]:
        raise AssertionError(rows)
