#!/usr/bin/env python3
"""Exercise the local SQLite engine independently of Borm's adapter."""
from contextlib import closing
import json
import sqlite3


def verify(db):
    def rows(sql, args, expected):
        actual = db.execute(sql, args).fetchall()
        if actual != expected:
            raise ValueError(f"{sql} returned {actual!r}, expected {expected!r}")
        return actual

    rows("SELECT sqlite_version()", (), [(sqlite3.sqlite_version,)])
    db.executescript("""
        PRAGMA foreign_keys = ON;
        CREATE TABLE post(id INTEGER PRIMARY KEY, title TEXT NOT NULL);
        CREATE TABLE tag(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL);
        CREATE TABLE post_tag(post_id INTEGER REFERENCES post, tag_id INTEGER REFERENCES tag,
                              PRIMARY KEY(post_id, tag_id));
        INSERT INTO post VALUES(2,'junctions'),(3,'catalog'),(5,'untagged');
        INSERT INTO tag VALUES(1,'sql'),(2,'index');
        INSERT INTO post_tag VALUES(2,1),(2,2),(3,1);
    """)
    rows("PRAGMA foreign_keys", (), [(1,)])
    rows("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name",
         (), [('post',), ('post_tag',), ('tag',)])
    parents = rows("SELECT id FROM post WHERE id >= ?1 ORDER BY id", (2,), [(2,), (3,), (5,)])
    ids = tuple(row[0] for row in parents)
    junction = """SELECT pt.post_id, t.name FROM post_tag pt JOIN tag t ON pt.tag_id=t.id
                  WHERE pt.post_id IN (?1,?2,?3) ORDER BY pt.post_id, t.name"""
    children = rows(junction, ids, [(2, "index"), (2, "sql"), (3, "sql")])
    grouped = {key: [] for key in ids}
    for key, tag in children:
        grouped[key].append(tag)
    for key in ids:
        rows("SELECT name FROM tag WHERE id IN (SELECT tag_id FROM post_tag WHERE post_id=?) ORDER BY name",
             (key,), [(tag,) for tag in grouped[key]])
    rows("""SELECT id, upper(title) FROM post WHERE id=?2 UNION ALL
            SELECT id, lower(title) FROM post WHERE id=?1 ORDER BY id""",
         (3, 2), [(2, "JUNCTIONS"), (3, "catalog")])
    for invalid in ((2, 1), (99, 1)):
        try:
            db.execute("INSERT INTO post_tag VALUES (?,?)", invalid)
        except sqlite3.IntegrityError:
            continue
        raise ValueError(f"invalid link accepted: {invalid}")
    rows("PRAGMA integrity_check", (), [("ok",)])
    plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + junction, ids)]
    return dict(sqlite=sqlite3.sqlite_version, children=grouped, plan=plan, compound=True)


if __name__ == "__main__":
    with closing(sqlite3.connect(":memory:")) as connection:
        print(json.dumps(verify(connection)))
