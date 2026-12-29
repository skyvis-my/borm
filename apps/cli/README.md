# Borm schema checks

Build the CLI with `make cli-build` and run `./build/borm <command> --help`
for command options. Run the examples from a configured project.

## Run a first query

Run `bin/borm quickstart` with Python 3, Make and the pinned Blood toolchain.
This checkout command fetches dependencies, checks newly generated SQLite
sources against the example, then binds an email and decodes one user in
memory. It leaves project files and configured databases alone.

## Use the checkout CLI

Start in the checkout root with `sqlite3` and `psql` on PATH. This example uses a temporary SQLite project.

```sh
make cli-build
export PATH="$PWD/bin:$PATH"
cd "$(mktemp -d)"
export BORM_DB_URL=dev.db
borm init --dialect sqlite
borm check
borm generate
borm migrate
borm drift
borm verify
borm studio --query 'SELECT 1 AS probe'
```

Use `borm verify --live` to require a comparison with the configured database.
It exits with code 3 if the connection URL is missing or the comparison fails.
After an interrupted migration publication, rerun `borm generate` with the
same project and directory. Keep the SQL, snapshot, checksums and journal
together when moving or merging generated migrations.

Use `borm studio` to serve the local inspector on loopback. The inspector
handles one request at a time and defaults to read-only queries.
For PostgreSQL, use `init --dialect postgresql`, provide a disposable database
URL through the environment and give `verify --scratch-url` a separate empty
database. PostgreSQL `drift --against replay` creates and drops its own scratch
database, so the role needs `CREATEDB`. The default snapshot comparison
requires no such privilege. Run `make cli-check` in the checkout to test both workflows.

## Rename review in previews

`borm plan` and `borm generate --dry-run` list the rename candidates the diff planner
scored under `renameSuggestions`. Each candidate reports its kind, confidence, whether a
tied alternative makes it `ambiguous`, whether `--rename` or `--renames` named that exact
pair (`selected`), and the flag that selects it. Candidates are advice: an unselected
table or column still plans a drop and a create, and an ambiguous pair is never
`recommended`, so no rename reaches a migration without an explicit selection.
`plan --sql-only` and a generation that writes files keep their previous output.

## Snapshot and journal versions

`borm generate` writes each snapshot as `"format": "borm.snapshot"` with
`"formatVersion": 1`, and stamps every journal entry with journal version `7`.
Those are the only supported versions: the snapshot reader rejects any other
`formatVersion`, and `borm generate` copies the journal header through unchanged,
so a header naming another version keeps circulating.

`borm.json` also carries a `snapshotVersion` key, which `borm init` scaffolds as
the number `7`. All project commands reject other values, including the string
`"7"`. Existing projects may omit this key.

An explicit `--config DIR` looks only in that directory for `borm.json` or
`borm.config.json`. Omit the flag to search parent directories. With `--json`,
usage errors return a JSON object on stdout and exit 2. Combine `--json` with
`--help` or `--version` for a JSON object containing `help` or `version`.
PostgreSQL accepts `postgresql`, `postgres` and `pg`.

`borm check` additionally warns when `_journal.json` keeps a header version other
than `7` while its entries are stamped `7`. Rerunning `borm generate` preserves
that header, so edit it back to `"7"` yourself. The warning does not fail a plain
run; use `borm check --strict` to make it do so.

## SQLite rebuilds

When a project omits both `checkConstraints` and `checks`, `borm push` carries
existing CHECK rules into the replacement table and any requested snapshot.
An explicit list must account for the existing rules. To change the expression
of a named constraint, use its existing name. Use a reviewed custom migration
to remove a rule.

During a table swap, Borm keeps the stored views and checks that they resolve
before committing. If the database contains views, `push --dry-run` rehearses
the rebuild on a temporary database copy. Allow disk space for that copy.
An unrelated broken view can also block a rebuild.

`borm push --json` reports the statements it prepared under `sql`, next to the
plan steps. A preview and an apply report the same script, so automation can
review the `PRAGMA` toggles and view probes that the per-step SQL omits. The
SQLite executor wraps those statements in one transaction; MySQL runs them one
at a time.

## PostgreSQL index recovery

A failed concurrent index build can leave a catalog entry. Run
`borm drift --against schema --json` and review the proposed repair. An
invalid unique index may still enforce uniqueness. Resolve duplicate rows
before rebuilding it and review any destructive steps before approval.

## MySQL drift

`borm drift --against schema` compares the live catalog with the configured
project schema. `borm drift --against snapshot` uses the latest snapshot in
the migration metadata directory and is the default. The command exits
with code 4 on drift. Use `--zero-on-drift` to return 0 while retaining the
report. MySQL rejects `--against replay` with exit code 3.

Use client configuration for credentials and a password-free URL such as
`mysql://root@localhost/example`.

## Verification

Run `make cli-check` for SQLite and PostgreSQL and `make mysql-push` for
the disposable MySQL 8 integration tests.
