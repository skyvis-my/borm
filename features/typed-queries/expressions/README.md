# bf_expressions

Typed SQL expressions for Borm (docs/development/PLAN.md work area 2): predicates, operators, aliases, named
parameters, functions, aggregates, casts, `CASE`, ordering, safe raw SQL interpolation, identifier
quoting, and dialect rendering — with the SQL string and the ordered typed binds kept separate.

- Language/toolchain: Blood `0.0.26` (`BLOOD_TOOLCHAIN=0.0.26 blood test|check|lint`).
- Dependency: the Blood `sql` package only (`sql.Val`, `sql.ToVal`, `sql.Dialect`, `sql.DialectCaps`,
  `sql.validate_ident`, `sql.MAX_IDENT_LEN`, `sql.Query`). No other runtime dependency, no host access.
- Package: `package.blood` declares `caps: [.Clock]` because `sql` requires it; this package's own code
  is pure (`test_caps: []`).

## The contract

Every fragment renders to a `Built`:

```blood
pub struct Built {
    pub sql: str,           // text only; no values are ever inlined
    pub binds: Vec<sql.Val> // ordered; bind i is the value for placeholder i+1
}
```

Placeholder numbering is emitted by this package, per dialect:

| Dialect | Text | Example |
| --- | --- | --- |
| PostgreSQL | `$1, $2, …` | `SELECT … WHERE "age" > $1 AND "id" IN ($2, $3)` |
| SQLite | `?1, ?2, …` | `SELECT … WHERE "age" > ?1 AND "id" IN (?2, ?3)` |
| MySQL 8 | `?, ?, …` | <code>SELECT … WHERE `age` > ? AND `id` IN (?, ?)</code> |

Numbering follows append order and is assigned at render time, so the same fragment rendered for two
dialects yields two strings that each line up with the same ordered `binds` vector. `sql`'s own
`Query.build` writes SQLite parameters positionally (`?`), which is why rendering lives here; see
[Expr.to_query](#bridging-to-sqlquery) for what the bridge does and does not preserve.

```blood
let e: bf_expressions.Expr = bf_expressions.splice([
    bf_expressions.column("age")?,
    bf_expressions.text(" > "),
    bf_expressions.bind(18i64),
])
let pg: bf_expressions.Built = e.render(bf_expressions.Dialect.Postgres)?   // "age" > $1
let lite: bf_expressions.Built = e.render(bf_expressions.Dialect.Sqlite)?   // "age" > ?1
assert pg.binds[0] == sql.int(18i64)
```

## What is here

| File | Contents |
| --- | --- |
| `error.blood` | `Error` — one enum for construction and render failures |
| `dialect.blood` | `Dialect`, `DialectCaps` reads, limits, `Built` |
| `expr.blood` | `Expr`, `Piece`, `splice`/`text`/`join_exprs`/`parens`, `SqlBuilder`, `Expr.render` |
| `ident.blood` | `Ident`, `column`, `qualified`, `is_identifier`, quoting |
| `value.blood` | `ToExpr`, `bind`, `bind_val`, `value` |
| `predicates.blood` | `Pred`, comparisons, null/boolean tests, patterns, `IN`, `BETWEEN`, `EXISTS`, `AND`/`OR` |
| `ops.blood` | `add` `sub` `mul` `div` `rem` `neg` `concat`, null-safe `IS [NOT] DISTINCT FROM` |
| `alias.blood` | `Expr.aliased`, `table_alias`, `table_ref` |
| `params.blood` | `param`, `Params`, `Expr.fill`, `Expr.filled`, `Expr.param_names` |
| `funcs.blood` | aggregates, scalar functions, `func`/`func_qualified`, `now`, `cast`, `case` |
| `order.blood` | `Dir`, `Nulls`, `asc`/`desc`/`order`, `order_items` |
| `raw.blood` | `raw`, `raw_params`, `raw_named`, the `bf_expressions"…"` interpolator |
| `query.blood` | `Expr.to_query`, `Pred.to_query`, `Order.to_query` |

Errors are *deferred*: builder helpers are infallible and record the first failure on the fragment
(`Expr.is_ok` false, `Expr.error()` the reason). The recorded error propagates through composition and
surfaces at `Expr.render` / `Expr.to_query`. Fallible entry points (`Ident.of`, `param`, `raw_named`,
`coalesce`, `case`, `func`, `Expr.fill`) also return `fails { Error }` for caller-supplied names.

## Dialect gating

Text that one dialect cannot accept is stored as an alternative rather than guessed:

- `ILIKE` and the raw `::` cast marker are PostgreSQL-only, `GLOB` is SQLite-only, and `IS UNKNOWN` is
  spelled by PostgreSQL and MySQL but not SQLite. Rendering a dialect with no spelling fails with
  `Error.DialectMismatch` instead of emitting invalid SQL. Its `supported` field lists every dialect
  that *does* spell the construct, read back from the stored arms rather than declared beside them, so
  `IS UNKNOWN` for SQLite reports `[Postgres, Mysql]` instead of naming one dialect as the only home of
  the syntax.
- `IS DISTINCT FROM` ↔ `IS NOT`, `IS NOT DISTINCT FROM` ↔ `IS`, `now()` ↔ `datetime('now')`, and every
  `Cast` type name are chosen at render time from the same fragment.
- `ORDER BY` always names the null placement, because the dialects disagree on the default (`sql`
  reports `nulls_first_on_asc` = false for PostgreSQL, true for SQLite) and a keyset cursor must sort
  identically on all three. PostgreSQL and SQLite emit an explicit `NULLS FIRST`/`NULLS LAST`; MySQL 8
  has no such clause, so the item is rewritten to a leading `expr IS NOT NULL` (first) or `expr IS NULL`
  (last) key followed by `expr DIR`. The expression is repeated, which binds its parameters twice for
  MySQL's anonymous `?` placeholders while the stored count stays at one.
- Identifiers are validated when built and quoted at render time. MySQL uses
  backticks. PostgreSQL and SQLite use double quotes. MySQL rejects a cast target it cannot express;
  explicit NULL ordering is rewritten for it (above) rather than refused.

## Raw SQL

`raw`, `raw_params`, `raw_named` and `bf_expressions"…"` accept trusted SQL text after a lexical scan
that refuses anything able to change statement structure. Literal text is passed through unchanged
(literals, quoted names, comments included); nothing is escaped, because escaping is what turns trusted
text into a hole.

Refused outside a quoted run or comment: `;` (`StatementSeparator`), every backslash (`Backslash`, so
behaviour never depends on `standard_conforming_strings`), `$` and `?` (`ForeignPlaceholder`, which also
covers PostgreSQL dollar-quoting and driver placeholders), and any unterminated `'…"…/*…` run — including
a `--` comment that would swallow whatever is spliced after it (`Unterminated`). A `/* */` comment must be
closed and does not nest.

- `raw(src)` treats `:name` as an error (`UnboundParameter`) — no silent value capture.
- `raw_params(src)` makes each `:name` a hole (the `:` is consumed; it is not emitted).
- `raw_named(src, params)` fills them from a `Params`.
- `::` is accepted and gated to PostgreSQL. `:` before a digit (`arr[1:2]`) stays literal text.
- An interpolation inside a literal, comment, or in-progress name records `InterpolatedInLiteral`; one
  that emits nothing records `EmptyList`. A chunk boundary never hides a literal: `'a' ${x}` is allowed,
  `'a ${x}` is not.

Tag note: Blood names an interpolator after its namespace, so the tag is `bf_expressions"…"`, not
`expr"…"`.

## Performance

Required by docs/development/PLAN.md's performance contract, and pinned by tests:

- One buffer per render: `Expr.render` and `SqlBuilder` build the statement text and bind vector in a
  single pass; `SqlBuilder` composes several fragments into one string when a caller wants to avoid
  intermediate `Built` values.
- Statement shape is knowable before rendering: `Expr.is_dynamic()` is true when literal text depends on
  data or an unresolved hole remains, and false for a structure-only fragment (columns, constants,
  dialect-gated text). `Expr.to_query` sets `PrepareMode.Never` for dynamic fragments so a per-row
  statement shape cannot thrash the prepared cache, and leaves `Auto` otherwise.
- `Expr.fill`/`Expr.filled` turn a hole-filled fragment back into a static one, so a query built once and
  parameterised later stays cacheable.
- `raw` keeps each literal run as one owned `Piece.Text`, and `begin` honours the compiler's capacity
  hints (clamped) so a template allocates once.
- Bind count is checked against the dialect's real limit (`sql.DialectCaps.max_bind_params`: 32 767
  PostgreSQL, 32 766 SQLite) at render time — `Error.TooManyBinds` rather than a driver error mid-flight.

## Bridging to `sql.Query`

`Expr.to_query(d)` feeds pieces through `sql.begin` and `QueryBuilder.push_val`, so `sql` keeps its own
hole bookkeeping and the values stay typed end to end; nothing is re-parsed from a rendered string.
Dialect-gated text is resolved at this point (`sql.Query` has no deferred-text mechanism), so the
resulting `Query` is dialect-specific: build or execute it for the same `d`. PostgreSQL text matches
`Expr.render` byte for byte; SQLite text comes back in the driver's positional form (`?, ?`) rather than
`?1, ?2`, with the same order and values.

## Gaps

- `Dialect.from_sql` supports PostgreSQL, SQLite and MySQL. It returns `None` for DuckDB.
- Expression result types and nullability are not tracked in the type system; `Pred` is a condition and
  `Expr` is a value fragment, but inference of projection types belongs to work area 3 (select) and
  static compilation to work area 6 (codegen).
- No `from_query` (`sql.Query` → `Expr`): a bridged query is one-way, since `sql` does not expose its
  pieces.
- The [products example](../../../examples/products/expressions.blood) exercises numbered parameters
  and a bound range query against PostgreSQL and SQLite. The D1 harness tests the Worker
  binding separately. It does not run this expression renderer.
- SQLite uses scalar `MAX` and `MIN` for multiple arguments. A NULL argument propagates on
  SQLite, while PostgreSQL ignores NULL arguments unless all arguments are NULL. A single
  argument stays scalar on both engines. SQLite `NULLS FIRST` and `NULLS LAST` require 3.30+.
- PostgreSQL truncates identifiers at 63 bytes while `sql.MAX_IDENT_LEN` allows 128; a long name is
  quoted (so both dialects keep case) but PostgreSQL still folds it, and this package does not detect the
  collision.
- Non-ASCII names and names containing `$` are refused (`Error.InvalidIdentifier`) rather than quoted,
  matching `sql.validate_ident`.
- Raw `:name` parameters must be ASCII identifiers; a name with a non-ASCII byte is refused
  (`InvalidParameterName`) instead of being quoted, so `WHERE "café" = :café` needs `param`/`Ident`.
- Placeholder reuse is not supported: one name filled twice becomes two placeholders and two binds, and
  `?NNN`-with-gaps SQLite syntax is never emitted (ordinals are always sequential).
- `Expr.render` counts each `Piece.Bind` against the limit; a fragment built from many sub-fragments is
  validated at render, not at construction, so an oversized `IN` list fails late by design.
- `std.Map` (used by `Params`) is unseeded: parameter names must be program-derived, not attacker-chosen.

## Running the checks

From the repository root, run `make native` to check the workspace, including the expression
tests. Run `make compound` for the SQLite execution probe and `make pg-matrix` for the
PostgreSQL 17, 18 and 19 probes.
