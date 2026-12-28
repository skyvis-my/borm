# Borm schema checks

Build the CLI with `make cli-build` and run `./build/borm <command> --help`
for command options. Run the examples from a configured project.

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
