"""Shared fixtures for the introspection tests.

All data here is synthetic and every database is disposable; nothing in this
package touches a production or shared instance.
"""

from __future__ import annotations

#: Exercises every structural feature the SQLite reader models: AUTOINCREMENT,
#: inline and named foreign keys with actions, a table CHECK constraint, an
#: expression-based and a partial index, a composite primary key, column-level
#: and table-level UNIQUE constraints, a generated column, a quoted odd name,
#: WITHOUT ROWID, STRICT, and the migration-history table that must be skipped.
SQLITE_DDL = """
CREATE TABLE authors (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  nickname TEXT COLLATE NOCASE,
  CHECK (length(name) > 0)
);
CREATE TABLE posts (
  id INTEGER NOT NULL,
  slug TEXT NOT NULL,
  author_id INTEGER NOT NULL REFERENCES authors(id) ON DELETE CASCADE,
  title TEXT NOT NULL DEFAULT 'untitled',
  meta TEXT DEFAULT (json_object('k', 1)),
  searches TEXT GENERATED ALWAYS AS (slug || '!') VIRTUAL,
  PRIMARY KEY (id, slug),
  CONSTRAINT fk_author FOREIGN KEY (author_id) REFERENCES authors(id) ON UPDATE SET NULL,
  UNIQUE (author_id, slug)
);
CREATE INDEX px ON posts (author_id) WHERE author_id > 5;
CREATE INDEX pe ON posts (lower(slug), author_id);
CREATE TABLE tags (
  post_id INTEGER NOT NULL,
  slug TEXT NOT NULL,
  name,
  PRIMARY KEY (post_id, slug),
  FOREIGN KEY (post_id, slug) REFERENCES posts (id, slug) ON DELETE CASCADE
);
CREATE TABLE "odd""name" ("a b" TEXT PRIMARY KEY, note TEXT);
CREATE TABLE rowidless (a TEXT PRIMARY KEY, b TEXT) WITHOUT ROWID;
CREATE TABLE strict_t (a TEXT NOT NULL, b INTEGER NOT NULL) STRICT;
CREATE TABLE _bloodflow_migrations (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE VIEW post_titles AS SELECT id, title FROM posts;
"""

#: Subset of :data:`SQLITE_DDL` limited to what the structural renderer can
#: reproduce when a host exposes the pragmas but not the ``sqlite_master`` text:
#: no CHECK constraints, generated columns, expression indexes or AUTOINCREMENT.
SQLITE_STRUCTURAL_DDL = """
CREATE TABLE authors (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  nickname TEXT
);
CREATE TABLE posts (
  id INTEGER NOT NULL,
  slug TEXT NOT NULL,
  author_id INTEGER NOT NULL REFERENCES authors(id) ON DELETE CASCADE,
  title TEXT NOT NULL DEFAULT 'untitled',
  weight REAL DEFAULT 0.0,
  PRIMARY KEY (id, slug),
  UNIQUE (author_id, slug)
);
CREATE TABLE tags (
  post_id INTEGER NOT NULL,
  slug TEXT NOT NULL,
  name TEXT,
  CONSTRAINT tags_pk PRIMARY KEY (post_id, slug),
  CONSTRAINT tags_fk FOREIGN KEY (post_id, slug) REFERENCES posts (id, slug)
    ON DELETE CASCADE ON UPDATE SET NULL MATCH SIMPLE
);
CREATE INDEX pa ON posts (author_id, title);
CREATE UNIQUE INDEX ps ON posts (slug);
CREATE TABLE _bloodflow_migrations (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
"""

#: The PostgreSQL equivalent of :data:`SQLITE_DDL`, using the features the
#: PostgreSQL reader models: identity, serial, stored generated columns, JSONB
#: and expression defaults, named and inline constraints, partial, expression
#: and non-btree indexes, and a multi-column foreign key.
POSTGRES_DDL = """
CREATE TABLE authors (
  id bigint GENERATED ALWAYS AS IDENTITY,
  name text NOT NULL,
  nickname text COLLATE "C",
  email character varying(255) NOT NULL,
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT authors_pkey PRIMARY KEY (id),
  CONSTRAINT authors_email_uq UNIQUE (email),
  CONSTRAINT authors_name_len CHECK (length(name) > 0)
);
CREATE TABLE posts (
  id serial NOT NULL,
  author_id bigint NOT NULL,
  slug text NOT NULL,
  title text NOT NULL DEFAULT 'untitled',
  view_count integer NOT NULL DEFAULT 0,
  meta jsonb NOT NULL DEFAULT '{}'::jsonb,
  searches text GENERATED ALWAYS AS (slug || '!') STORED,
  CONSTRAINT posts_pkey PRIMARY KEY (id, slug),
  CONSTRAINT posts_author_uq UNIQUE (author_id, slug),
  CONSTRAINT fk_author FOREIGN KEY (author_id) REFERENCES authors (id) ON UPDATE SET NULL,
  CONSTRAINT ck_views CHECK (view_count >= 0)
);
CREATE INDEX px ON posts (author_id) WHERE view_count > 5;
CREATE INDEX pe ON posts USING hash (md5(slug));
CREATE UNIQUE INDEX pu ON posts USING btree (lower(title) text_pattern_ops);
CREATE TABLE tags (
  post_id integer NOT NULL,
  slug text NOT NULL,
  name text,
  CONSTRAINT tags_pkey PRIMARY KEY (post_id, slug),
  CONSTRAINT tags_to_posts FOREIGN KEY (post_id, slug)
    REFERENCES posts (id, slug) ON DELETE CASCADE ON UPDATE NO ACTION
);
CREATE TABLE "odd""name" ("a b" text NOT NULL, note text, CONSTRAINT odd_pkey PRIMARY KEY ("a b"));
CREATE TABLE plain (a integer, b text);
CREATE TABLE _bloodflow_migrations (id integer NOT NULL, name text NOT NULL,
  CONSTRAINT migrations_pkey PRIMARY KEY (id));
CREATE VIEW post_titles AS SELECT id, title FROM posts;
"""

COLUMN_KEYS = {
    "name",
    "type",
    "nullable",
    "default",
    "generated",
    "identity",
    "sequence",
    "hidden",
}
TABLE_KEYS = {
    "name",
    "schema",
    "kind",
    "columns",
    "primaryKey",
    "indexes",
    "foreignKeys",
    "checkConstraints",
    "definition",
}
INDEX_KEYS = {
    "name",
    "columns",
    "unique",
    "primary",
    "origin",
    "partial",
    "predicate",
    "method",
    "expressions",
    "constraint",
    "definition",
}
FOREIGN_KEY_KEYS = {
    "name",
    "columns",
    "referencedSchema",
    "referencedTable",
    "referencedColumns",
    "onUpdate",
    "onDelete",
    "match",
    "deferrable",
    "deferred",
    "definition",
}


# ---------------------------------------------------------------------------
# Schema builders for the offline renderer and validator tests
# ---------------------------------------------------------------------------


def make_column(name, **kwargs):
    entry = {
        "name": name,
        "type": "text",
        "nullable": True,
        "default": None,
        "generated": None,
        "identity": None,
        "sequence": None,
        "hidden": False,
    }
    entry.update(kwargs)
    return entry


def make_index(name, columns=(), **kwargs):
    entry = {
        "name": name,
        "columns": list(columns),
        "unique": False,
        "primary": False,
        "origin": "explicit",
        "partial": False,
        "predicate": None,
        "method": None,
        "expressions": False,
        "constraint": None,
        "definition": None,
    }
    entry.update(kwargs)
    return entry


def make_foreign_key(columns, table, referenced=(), **kwargs):
    entry = {
        "name": None,
        "columns": list(columns),
        "referencedSchema": None,
        "referencedTable": table,
        "referencedColumns": list(referenced),
        "onUpdate": "NO ACTION",
        "onDelete": "NO ACTION",
        "match": None,
        "deferrable": None,
        "deferred": None,
        "definition": None,
    }
    entry.update(kwargs)
    return entry


def make_table(name, columns, schema_name="public", **kwargs):
    entry = {
        "name": name,
        "schema": schema_name,
        "kind": "table",
        "columns": columns,
        "primaryKey": kwargs.pop("primaryKey", []),
        "indexes": kwargs.pop("indexes", []),
        "foreignKeys": kwargs.pop("foreignKeys", []),
        "checkConstraints": None,
        "definition": None,
    }
    entry.update(kwargs)
    return entry


def make_schema(dialect, tables):
    return {"dialect": dialect, "tables": tables}

def table(schema: dict, name: str) -> dict:
    for entry in schema["tables"]:
        if entry["name"] == name:
            return entry
    raise AssertionError(f"table {name!r} missing from {[t['name'] for t in schema['tables']]}")


def column(table_entry: dict, name: str) -> dict:
    for entry in table_entry["columns"]:
        if entry["name"] == name:
            return entry
    raise AssertionError(f"column {name!r} missing")


def index(table_entry: dict, name: str) -> dict:
    for entry in table_entry["indexes"]:
        if entry["name"] == name:
            return entry
    raise AssertionError(f"index {name!r} missing")


def contract_view(schema: dict) -> dict:
    """Project a schema onto the keys the introspection contract guarantees.

    Used by the SQLite structural-fallback test, where ``definition`` is absent
    and therefore things only SQLite keeps in its stored DDL (CHECK text,
    AUTOINCREMENT, generated expressions) and constraint-derived index names
    cannot survive the rebuild.
    """
    tables = []
    for entry in schema["tables"]:
        tables.append(
            {
                "name": entry["name"],
                "primaryKey": entry["primaryKey"],
                "columns": [
                    {
                        "name": column["name"],
                        "type": column["type"],
                        "nullable": column["nullable"],
                        "default": column["default"],
                        "generated": None
                        if column["generated"] is None
                        else column["generated"]["mode"],
                    }
                    for column in entry["columns"]
                ],
                "indexes": [
                    {
                        "columns": one["columns"],
                        "unique": one["unique"],
                        "primary": one["primary"],
                        "origin": one["origin"],
                        "partial": one["partial"],
                    }
                    for one in entry["indexes"]
                ],
                "foreignKeys": [
                    {
                        "columns": one["columns"],
                        "referencedTable": one["referencedTable"],
                        "referencedColumns": one["referencedColumns"],
                        "onUpdate": one["onUpdate"],
                        "onDelete": one["onDelete"],
                    }
                    for one in entry["foreignKeys"]
                ],
            }
        )
    for entry in tables:
        entry["indexes"].sort(key=lambda one: (one["origin"], tuple(one["columns"])))
        entry["foreignKeys"].sort(key=lambda one: (tuple(one["columns"]), one["referencedTable"]))
    return {"dialect": schema["dialect"], "tables": tables}
