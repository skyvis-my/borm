# Native SQLite engine

Run `make toolchain` from the checkout root before using Blood directly.
The [preparation script](prepare) fetches the [locked sources](upstream/package.lock)
with Blood, copies production files into ignored directories and applies
[the patch](correlation.patch) with `patch`. It leaves the shared cache intact.
Edit the patch, then rerun `make toolchain` to refresh the generated sources.

The workspace keeps the public `bsqlite` name. The upstream `sql.sqlite` test
adapter depends on the stock engine, so we build it against the same patched
engine under `bf_sqlite_layer`. Blood reserves the `sql` namespace for the
external package. The upstream [MIT license](LICENSE) covers both packages.

## Correlated predicates

Stock Blood 0.0.27 fails both correlation tests below. It can lift a single equality into a lookup. When that fails,
the [planner patch](correlation.patch) lets single-source SELECTs use the
existing per-row executor for correlated `EXISTS` and `NOT EXISTS` in WHERE.
The scan collects candidate rows. The executor binds each child result before
testing the outer predicate and applying ordering, offset and limit. This
can execute a subquery per candidate and retains the engine's execution limits.
Existing restrictions on grouped, aggregate, window and compound outer queries
still apply.

Run `blood test product_example.local` for the tenant self-join and
`blood test -k 'correlated range filters'` for bound ranges and pagination.
When upgrading Blood, rerun these tests against stock sources before deciding
whether to retain the patch.
