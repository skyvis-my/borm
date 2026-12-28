"""Build the derived fixtures under snapshots/fixtures/drizzle/.

Every fixture outside this directory is a file Drizzle Kit wrote. These two are the
exception: they are assembled from a real Kit 1.0.0-rc.6 snapshot so that the parts of
the 1.x format no supported schema happened to exercise get covered anyway.

* ``v9-entities-features``  -- the 1.x base snapshot plus ``concurrently`` on two index
  rows, which is the only difference between generation 9 and 10 (``upToV10`` drops it).
* ``v10-entities-indexdeltas`` -- a delta snapshot whose operations address index rows.
  Indexes are identified by ``(schema, name)`` without the table, so these keys are the
  regression test for that identity.

Run from the repository root: ``python3 snapshots/fixtures/make_derived.py``.
"""

import json
import pathlib
import shutil

FIXTURES = pathlib.Path("snapshots/fixtures/drizzle")
SOURCE = FIXTURES / "v10-entities-chain" / "20261228093619_init" / "snapshot.json"

V9_DIR = FIXTURES / "v9-entities-features" / "20261228110000_init"
DELTA_DIR = FIXTURES / "v10-entities-indexdeltas"
DELTA_BASE = DELTA_DIR / "20261228110100_base"
DELTA_DIFF = DELTA_DIR / "20261228110101_indexmoves"

MIGRATION_SQL = "-- derived fixture: no SQL was generated for this snapshot\n"


def key(*parts):
    """A 1.x entity key: the type, a NUL, then the identity as compact JSON."""
    return parts[0] + "\x00" + json.dumps(list(parts[1:]), separators=(",", ":"), ensure_ascii=False)


def write(path, document):
    path.mkdir(parents=True, exist_ok=True)
    (path / "snapshot.json").write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    (path / "migration.sql").write_text(MIGRATION_SQL)


def index_row(schema, table, name, column, *, unique=False, method="btree", concurrently=None):
    row = {
        "schema": schema,
        "table": table,
        "name": name,
        "nameExplicit": True,
        "columns": [{"value": column, "isExpression": False, "asc": True, "nullsFirst": False, "opclass": None}],
        "isUnique": unique,
        "where": None,
        "with": "",
        "method": method,
        "entityType": "indexes",
    }
    if concurrently is not None:
        row["concurrently"] = concurrently
    return row


def main():
    source = json.loads(SOURCE.read_text())
    rows = [dict(row) for row in source["ddl"]]

    # --- v9: the base snapshot with index CONCURRENTLY restored ---------------------
    v9 = [dict(row) for row in rows]
    for row in v9:
        if row.get("entityType") != "indexes":
            continue
        if row["name"] == "orgs_slug_idx":
            row["concurrently"] = True
        elif row["name"] == "posts_author_idx":
            row["concurrently"] = False
    write(
        V9_DIR,
        {
            "type": "base",
            "version": "9",
            "dialect": source["dialect"],
            "id": source["id"],
            "prevIds": list(source["prevIds"]),
            "footprints": source.get("footprints", []),
            "ddl": v9,
        },
    )

    # --- v10 delta chain over index rows -------------------------------------------
    if DELTA_DIR.exists():
        shutil.rmtree(DELTA_DIR)
    write(
        DELTA_BASE,
        {
            "type": "base",
            "version": "10",
            "dialect": source["dialect"],
            "id": source["id"],
            "prevIds": list(source["prevIds"]),
            "footprints": source.get("footprints", []),
            "ddl": rows,
        },
    )
    write(
        DELTA_DIFF,
        {
            "type": "diff",
            "version": "10",
            "dialect": source["dialect"],
            "id": "7f0b1c2d-3e4f-4a5b-9c6d-7e8f90a1b2c3",
            "prevIds": [source["id"]],
            "footprints": [],
            "deltas": [
                {
                    "op": "rename",
                    "key": key("indexes", "core", "users_name_trgm"),
                    "set": {"name": "users_name_trgm_v2"},
                },
                {
                    "op": "alter",
                    "key": key("indexes", "public", "orgs_slug_idx"),
                    "set": {"isUnique": False, "method": "hash"},
                },
                {"op": "delete", "key": key("indexes", "public", "posts_published_idx")},
                {"op": "create", "row": index_row("public", "orgs", "orgs_created_idx", "created_at")},
            ],
        },
    )

    names = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir())
    print("drizzle fixtures:", len(names))
    for name in names:
        print("   ", name)


if __name__ == "__main__":
    main()
