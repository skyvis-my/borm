"""Generate the negative fixtures under snapshots/fixtures/invalid/."""

import json
import pathlib
import shutil

BASE = pathlib.Path("snapshots/fixtures/invalid")
ORIGIN = "00000000-0000-0000-0000-000000000000"
ID_A = "11111111-1111-4111-8111-111111111111"
ID_B = "22222222-2222-4222-8222-222222222222"
ID_C = "44444444-4444-4444-8444-444444444444"
SEP = "\x00"


def w(rel, obj, raw=None):
    path = BASE / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw if raw is not None else json.dumps(obj, indent=2) + "\n")


def nested(vf=ID_A, prev=ORIGIN, version="7", dialect="postgresql", tables=None, meta=None):
    return {
        "version": version,
        "dialect": dialect,
        "id": vf,
        "prevId": prev,
        "tables": tables
        if tables is not None
        else {
            "public.users": {
                "name": "users",
                "schema": "",
                "columns": {
                    "id": {"name": "id", "type": "integer", "primaryKey": True, "notNull": True}
                },
                "indexes": {},
                "foreignKeys": {},
                "compositePrimaryKeys": {},
                "uniqueConstraints": {},
                "policies": {},
                "checkConstraints": {},
                "isRLSEnabled": False,
            }
        },
        "enums": {},
        "schemas": {},
        "views": {},
        "sequences": {},
        "roles": {},
        "_meta": meta or {"schemas": {}, "tables": {}, "columns": {}},
    }


def entity(vf=ID_A, prev=None, version="10", typ="base", rows=None, deltas=None):
    doc = {
        "type": typ,
        "version": version,
        "dialect": "postgres",
        "id": vf,
        "prevIds": prev if prev is not None else [ORIGIN],
        "footprints": {},
        "ddl": rows
        if rows is not None
        else [
            {"schema": "public", "name": "users", "isRlsEnabled": False, "entityType": "tables"},
            {
                "schema": "public",
                "table": "users",
                "name": "id",
                "type": "integer",
                "notNull": True,
                "dimensions": 0,
                "default": None,
                "typeSchema": None,
                "generated": None,
                "identity": None,
                "entityType": "columns",
            },
        ],
    }
    if deltas is not None:
        doc["deltas"] = deltas
    return doc


def key(*parts):
    return parts[0] + SEP + json.dumps(list(parts[1:]), separators=(",", ":"))


def main():
    shutil.rmtree(BASE, ignore_errors=True)
    BASE.mkdir(parents=True)

    # unreadable documents
    w("not-an-object.json", [1, 2, 3])
    w("bad-json.json", None, raw='{"dialect": "postgresql", "tables": {\n')
    w("unknown-format.json", {"format": "someone-elses.snapshot", "dialect": "postgresql", "tables": []})
    w(
        "newer-format-version.json",
        {"format": "bloodflow.snapshot", "formatVersion": 99, "dialect": "postgresql", "tables": []},
    )
    w(
        "unsupported-dialect.json",
        {"format": "bloodflow.snapshot", "formatVersion": 1, "dialect": "mssql", "tables": []},
    )
    w("unrecognized-document.json", {"note": "neither a snapshot nor a journal"})

    # unsupported upstream versions
    w("pg-nested-version-9.json", nested(version="9"))
    w("pg-nested-version-11.json", nested(version="11"))
    w("pg-nested-version-0.json", nested(version="0"))
    w("sqlite-nested-version-2.json", nested(version="2", dialect="sqlite"))
    w("mysql-nested-version-6.json", nested(version="6", dialect="mysql"))

    # malformed nested tables and columns
    w("nested-table-no-columns.json", nested(tables={"public.users": {"name": "users", "schema": ""}}))
    w("nested-table-not-an-object.json", nested(tables={"public.users": "users"}))
    w(
        "nested-column-no-type.json",
        nested(
            tables={
                "public.users": {
                    "name": "users",
                    "schema": "",
                    "columns": {"id": {"name": "id", "primaryKey": True, "notNull": True}},
                    "indexes": {},
                    "foreignKeys": {},
                    "compositePrimaryKeys": {},
                    "uniqueConstraints": {},
                }
            }
        ),
    )
    w(
        "nested-fk-no-target.json",
        nested(
            tables={
                "public.posts": {
                    "name": "posts",
                    "schema": "",
                    "columns": {
                        "author_id": {
                            "name": "author_id",
                            "type": "integer",
                            "primaryKey": False,
                            "notNull": True,
                        }
                    },
                    "indexes": {},
                    "foreignKeys": {
                        "posts_author_fk": {
                            "name": "posts_author_fk",
                            "tableFrom": "posts",
                            "columnsFrom": ["author_id"],
                            "tableTo": "",
                            "columnsTo": ["id"],
                            "onDelete": "no action",
                            "onUpdate": "no action",
                        }
                    },
                    "compositePrimaryKeys": {},
                    "uniqueConstraints": {},
                }
            }
        ),
    )

    # malformed entity rows
    w("entity-unknown-type.json", entity(rows=[{"entityType": "widgets", "name": "thing"}]))
    w(
        "entity-rows-not-a-list.json",
        None,
        raw=json.dumps(
            {
                "type": "base",
                "version": "10",
                "dialect": "postgres",
                "id": ID_A,
                "prevIds": [ORIGIN],
                "ddl": {"a": 1},
            },
            indent=2,
        )
        + "\n",
    )
    w(
        "nested-bad-rename-key.json",
        nested(meta={"schemas": {}, "tables": {'"public"."users"': 42}, "columns": {}}),
    )
    w(
        "nested-bad-rename-arity.json",
        nested(meta={"schemas": {}, "tables": {'"public"."users"': '"public"."a"."b"'}, "columns": {}}),
    )

    # delta negatives
    w(
        "delta-unknown-op.json",
        entity(
            typ="diff",
            prev=[ID_B],
            deltas=[{"op": "mutate", "key": key("columns", "public", "users", "id"), "set": {"notNull": False}}],
        ),
    )
    w(
        "delta-create-collision.json",
        entity(
            typ="diff",
            prev=[ID_B],
            deltas=[
                {
                    "op": "create",
                    "row": {
                        "entityType": "columns",
                        "schema": "public",
                        "table": "users",
                        "name": "id",
                        "type": "integer",
                        "notNull": False,
                        "dimensions": 0,
                    },
                }
            ],
        ),
    )
    w(
        "delta-alter-missing-key.json",
        entity(
            typ="diff",
            prev=[ID_B],
            deltas=[{"op": "alter", "key": key("columns", "public", "users", "ghost"), "set": {"default": "1"}}],
        ),
    )
    w(
        "delta-not-an-object.json",
        entity(typ="diff", prev=[ID_B], deltas=[42]),
    )
    w(
        "delta-alter-no-set.json",
        entity(typ="diff", prev=[ID_B], deltas=[{"op": "alter", "key": key("columns", "public", "users", "id")}]),
    )

    # canonical model negatives
    w(
        "duplicate-table.json",
        {
            "format": "bloodflow.snapshot",
            "formatVersion": 1,
            "dialect": "postgresql",
            "tables": [{"name": "users", "columns": []}, {"name": "users", "columns": []}],
        },
    )
    w(
        "column-missing-name.json",
        {
            "format": "bloodflow.snapshot",
            "formatVersion": 1,
            "dialect": "postgresql",
            "tables": [{"name": "users", "columns": [{"type": "text", "nullable": False, "default": None}]}],
        },
    )
    w(
        "pk-unknown-column.json",
        {
            "format": "bloodflow.snapshot",
            "formatVersion": 1,
            "dialect": "postgresql",
            "tables": [
                {
                    "name": "users",
                    "columns": [{"name": "id", "type": "integer", "nullable": False, "default": None}],
                    "primaryKey": {"columns": ["ghost"]},
                }
            ],
        },
    )
    w(
        "fk-undeclared-target.json",
        {
            "format": "bloodflow.snapshot",
            "formatVersion": 1,
            "dialect": "postgresql",
            "tables": [
                {
                    "name": "posts",
                    "columns": [
                        {"name": "author_id", "type": "integer", "nullable": False, "default": None}
                    ],
                    "foreignKeys": [
                        {
                            "name": "posts_author_fk",
                            "columns": ["author_id"],
                            "referencedTable": "users",
                            "referencedColumns": ["id"],
                            "onDelete": "NO ACTION",
                            "onUpdate": "NO ACTION",
                        }
                    ],
                }
            ],
        },
    )
    w(
        "fk-arity-mismatch.json",
        {
            "format": "bloodflow.snapshot",
            "formatVersion": 1,
            "dialect": "postgresql",
            "tables": [
                {
                    "name": "users",
                    "columns": [{"name": "id", "type": "integer", "nullable": False, "default": None}],
                    "primaryKey": {"columns": ["id"]},
                },
                {
                    "name": "posts",
                    "columns": [
                        {"name": "a", "type": "integer", "nullable": False, "default": None},
                        {"name": "b", "type": "integer", "nullable": False, "default": None},
                    ],
                    "foreignKeys": [
                        {
                            "name": "posts_ab_fk",
                            "columns": ["a", "b"],
                            "referencedTable": "users",
                            "referencedColumns": ["id"],
                            "onDelete": "NO ACTION",
                            "onUpdate": "NO ACTION",
                        }
                    ],
                },
            ],
        },
    )
    w(
        "policy-unknown-table.json",
        {
            "format": "bloodflow.snapshot",
            "formatVersion": 1,
            "dialect": "postgresql",
            "tables": [
                {"name": "users", "columns": [{"name": "id", "type": "integer", "nullable": False, "default": None}]}
            ],
            "policies": [
                {"name": "read_users", "table": "ghosts", "as": "PERMISSIVE", "for": "SELECT", "using": "true"}
            ],
        },
    )
    w(
        "rename-unknown-kind.json",
        {
            "format": "bloodflow.snapshot",
            "formatVersion": 1,
            "dialect": "postgresql",
            "tables": [],
            "renames": [{"kind": "index", "from": ["users"], "to": ["members"]}],
        },
    )
    w(
        "rename-bad-arity.json",
        {
            "format": "bloodflow.snapshot",
            "formatVersion": 1,
            "dialect": "postgresql",
            "tables": [],
            "renames": [{"kind": "column", "from": ["users"], "to": ["members"]}],
        },
    )

    # journal chain negatives
    def chain(name, entries, snapshots_by_tag, journal_extra=None, sql=True, dialect="postgresql"):
        root = BASE / name
        meta = root / "meta"
        meta.mkdir(parents=True)
        journal = {"version": "7", "dialect": dialect, "entries": entries}
        if journal_extra:
            journal.update(journal_extra)
        (meta / "_journal.json").write_text(json.dumps(journal, indent=2) + "\n")
        for tag, doc in snapshots_by_tag.items():
            (meta / f"{tag.split('_')[0]}_snapshot.json").write_text(json.dumps(doc, indent=2) + "\n")
            if sql:
                (root / f"{tag}.sql").write_text("-- generated by make_fixtures.py\n")

    # two snapshots claiming the same parent
    chain(
        "chain-parent-collision",
        [
            {"idx": 0, "version": "7", "when": 1_700_000_000_000, "tag": "0000_first", "breakpoints": True},
            {"idx": 1, "version": "7", "when": 1_700_000_100_000, "tag": "0001_second", "breakpoints": True},
            {"idx": 2, "version": "7", "when": 1_700_000_200_000, "tag": "0002_third", "breakpoints": True},
        ],
        {
            "0000_first": nested(ID_A, ORIGIN),
            "0001_second": nested(ID_B, ID_A),
            "0002_third": nested(ID_C, ID_A),
        },
    )

    # snapshot whose parent is not the previous entry
    chain(
        "chain-broken-link",
        [
            {"idx": 0, "version": "7", "when": 1_700_000_000_000, "tag": "0000_first", "breakpoints": True},
            {"idx": 1, "version": "7", "when": 1_700_000_100_000, "tag": "0001_second", "breakpoints": True},
        ],
        {
            "0000_first": nested(ID_A, ORIGIN),
            "0001_second": nested(ID_B, "99999999-9999-4999-8999-999999999999"),
        },
    )

    # dialect disagreement inside one series
    chain(
        "chain-dialect-mismatch",
        [
            {"idx": 0, "version": "7", "when": 1_700_000_000_000, "tag": "0000_first", "breakpoints": True},
            {"idx": 1, "version": "6", "when": 1_700_000_100_000, "tag": "0001_second", "breakpoints": True},
        ],
        {
            "0000_first": nested(ID_A, ORIGIN, version="7", dialect="postgresql"),
            "0001_second": nested(ID_B, ID_A, version="6", dialect="sqlite"),
        },
    )

    # journal declaring a dialect the snapshots contradict
    chain(
        "chain-journal-dialect",
        [
            {"idx": 0, "version": "7", "when": 1_700_000_000_000, "tag": "0000_first", "breakpoints": True},
        ],
        {"0000_first": nested(ID_A, ORIGIN)},
        journal_extra={"dialect": "mysql"},
    )

    # journal pointing at a snapshot that is not there
    (BASE / "chain-missing-snapshot" / "meta").mkdir(parents=True)
    (BASE / "chain-missing-snapshot" / "meta" / "_journal.json").write_text(
        json.dumps(
            {
                "version": "7",
                "dialect": "postgresql",
                "entries": [
                    {"idx": 0, "version": "7", "when": 1_700_000_000_000, "tag": "0000_ghost", "breakpoints": True}
                ],
            },
            indent=2,
        )
        + "\n"
    )

    # two SQL files for one tag
    root = BASE / "chain-ambiguous-sql"
    (root / "meta").mkdir(parents=True)
    (root / "meta" / "_journal.json").write_text(
        json.dumps(
            {
                "version": "7",
                "dialect": "postgresql",
                "entries": [
                    {"idx": 0, "version": "7", "when": 1_700_000_000_000, "tag": "0000_first", "breakpoints": True}
                ],
            },
            indent=2,
        )
        + "\n"
    )
    (root / "meta" / "0000_snapshot.json").write_text(json.dumps(nested(ID_A, ORIGIN), indent=2) + "\n")
    # the tag's own file is absent and two siblings share its index
    (root / "0000_alpha.sql").write_text("-- generated by make_fixtures.py\n")
    (root / "0000_beta.sql").write_text("-- generated by make_fixtures.py\n")

    # same snapshot id twice, and non-increasing timestamps (warning, not error)
    chain(
        "chain-duplicate-id",
        [
            {"idx": 0, "version": "7", "when": 1_700_000_000_000, "tag": "0000_first", "breakpoints": True},
            {"idx": 1, "version": "7", "when": 1_700_000_100_000, "tag": "0001_second", "breakpoints": True},
        ],
        {"0000_first": nested(ID_A, ORIGIN), "0001_second": nested(ID_A, ID_A)},
    )
    chain(
        "chain-stale-timestamps",
        [
            {"idx": 0, "version": "7", "when": 1_700_000_500_000, "tag": "0000_first", "breakpoints": True},
            {"idx": 1, "version": "7", "when": 1_700_000_400_000, "tag": "0001_second", "breakpoints": True},
            {"idx": 3, "version": "7", "when": 1_700_000_600_000, "tag": "0002_third", "breakpoints": True},
        ],
        {
            "0000_first": nested(ID_A, ORIGIN),
            "0001_second": nested(ID_B, ID_A),
            "0002_third": nested(ID_C, ID_B),
        },
    )

    # a journal that lists no migrations at all: loads, but has no latest state
    empty = BASE / "chain-empty-journal" / "meta"
    empty.mkdir(parents=True)
    (empty / "_journal.json").write_text(
        json.dumps({"version": "7", "dialect": "postgresql", "entries": []}, indent=2) + "\n"
    )

    # folder layout (Kit 1.x) whose delta has no parent in the series
    orphan = BASE / "folder-delta-orphan" / "20260101000000_widen"
    orphan.mkdir(parents=True)
    (orphan / "snapshot.json").write_text(
        json.dumps(
            entity(
                typ="diff",
                prev=["99999999-9999-4999-8999-999999999999"],
                deltas=[{"op": "alter", "key": key("columns", "public", "users", "id"), "set": {"type": "bigint"}}],
            ),
            indent=2,
        )
        + "\n"
    )
    (orphan / "migration.sql").write_text("-- generated by make_fixtures.py\n")

    # a folder that looks like a migration but holds no snapshot
    hollow = BASE / "folder-no-snapshot" / "20260101000000_init"
    hollow.mkdir(parents=True)
    (hollow / "migration.sql").write_text("-- generated by make_fixtures.py\n")

    print("invalid fixtures:", len(list(BASE.rglob("*.json"))))


if __name__ == "__main__":
    main()
