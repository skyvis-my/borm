# bf_d1 — Blood on Cloudflare D1

Scope 10 of `docs/development/PLAN.md`. A Blood 0.0.26 package that compiles to a `wasm32-unknown-unknown`
cdylib and runs **inside a Cloudflare Worker** against the real `env.DB` D1 binding, plus the
minimal JS host that makes that possible.

Use `batch.exec(sql, binds)` for changes only and `batch.query(sql, binds)` for positional rows. Both queue statements until submission. Preflight checks placeholders and limits.

```
package.blood      manifest: name bf_d1, workspace toolchain 0.0.26, ffi symbols bf_d1_*
src/value.blood    D1's storage classes, and the only type set that crosses the boundary
src/sql.blood      ?NNN scanner, validation, densification, statement counting
src/statement.blood  Statement, Returns, Batch, BatchMode
src/limits.blood   per-round-trip guardrails
src/preflight.blood  every rejection that can be decided before bytes leave
src/envelope.blood   request encoding
src/response.blood   positional decode
src/session.blood    bookmark continuation
src/exchange.blood   the round trip itself, as a service
src/exports.blood    the Worker ABI (@export)
src/harness.blood    19 end-to-end cases, verdicts computed in Blood
src/*_tests.blood    native tests
js/bf_d1.mjs       host: copies bytes, calls D1, copies bytes back
js/worker.mjs      Worker entry, used by the harness
js/harness.mjs     driver that spawns workerd and asserts against it
js/HARNESS.md      what was verified against the engine, and what was not
```

## The contract

- **SQL is `?1`-numbered, binds are ordered.** `?NNN` is addressed by index, so
  `binds[N - 1]` is what `?N` receives regardless of the order the placeholders appear in the
  text. Anonymous `?`, `:name`, `@name` and `$$name` are refused in preflight; so is a gap in
  the numbering, because D1 would answer it with NULL rather than an error.
  `Statement.param` appends the placeholder for the value it also binds, so text and bind list
  cannot drift apart.
- **Rows come back positionally.** A result is `(row, column)`-addressed cells. No column-name
  string crosses the boundary unless the statement asked for names.
- **One atomic batch costs exactly one round trip**, with one `prepare()` and one `bind()` per
  statement no matter how many values it carries. This is measured in JS, not asserted by the
  module — see [js/HARNESS.md](js/HARNESS.md).

## The two-pass buffer convention

Every write-shaped export answers twice. The first call, with an empty output view, returns the
number of bytes the caller must supply; the second, with a buffer that size, writes the frame and
returns how many bytes it wrote. A negative return from *either* call is a rejection encoded as
`-1 - bf_d1.Code.num`, which the host decodes with `bf_d1.wasm.rejection`.

Preflight runs **before** the size is measured. Sizing first would report a positive length for a
batch that can never be written, so the host would allocate and only then learn the answer; the
rejection would arrive one call late. `src/abi_tests.blood` pins that ordering, because nothing on
the JS side can tell the difference apart from a wasted allocation.

## Building and testing

From the repository root, put `wasm-ld`, Node.js and `workerd` on PATH.
Alternatively, set `WORKERD` to the absolute path of the workerd executable.
Alternatively, set `WORKERD` to the executable path. The local binding
was tested with Node.js 25.9.0 and workerd 2026-12-23.

```sh
make native
make d1-worker
```

The second command compiles `build/bf_d1.wasm` and runs 95 checks.
The driver bundles the Worker and Wasm in a temporary directory with
a disposable D1 database, binds to loopback and cleans up on exit.
This verifies local workerd behavior only. Hosted limits may differ.

## Division of labour, and why it is forced

A wasm module on a Worker **cannot suspend**, and Blood 0.0.25 emits wasm without asyncify. So:

- **JS owns the `await`.** Exactly one `async` function in the host touches D1.
- **Blood owns everything that does not wait**: SQL scanning, preflight, envelope encoding,
  positional decoding, verdicts.

The boundary is two byte buffers and nothing else. `Exchange` is a service with two operations,
so "this code did not talk to the host" is a type-level fact rather than a review finding.

## Compiler limits met while writing this

These are constraints of Blood 0.0.25 as shipped, recorded so the next person does not rediscover
them:

1. **No asyncify on wasm.** `await` lives in JS. A Blood-side `async fn` over D1 is not
   expressible in this toolchain/target pair, which is the entire reason the host exists.
2. **A view cannot escape a struct field.** `Value.as_text` and `as_blob_view` work because they
   declare `from { v }`; free-standing `Option<view str>` returns had to be owned `str` or a span
   plus a comparison. Hence `Response.text()` (allocates) alongside `Response.text_eq()` and
   `Response.span()` (neither does) — the zero-copy read path for cells is comparison and span,
   not extraction.
3. **No type aliases.** `Response` is a real struct that keeps the raw envelope alive alongside
   the parsed index; there is no way to name a borrowed subset of it.
4. **`@derive(Copy)` is opt-in and lint-enforced.** Every plain-data record here
   (`Kind`, `Code`, `Cell`, `ResultMeta`, `Limits`, `Plan`, `Params`, `Span`) is `Copy`; `Value`,
   `Statement`, `Batch`, `Response`, `Session`, `D1Error` deliberately are not, because they own
   buffers.
5. **Untyped literals are refused, not inferred across operators.** `0xD1.to_i32() << 8` needs an
   annotated binding. Small, but it appears at every bit-packed ABI constant.
6. **`catch` arms type from the expression, not the function.** Getting `Option<str>` out of a
   fallible decode needs `try` plus `Result.ok()`; `f() catch { E => .None }` will not compile.
7. **`str` has no `+`.** Interpolation or `push` instead.
8. **Locals are mutable until borrowed** — no `let mut`. Easy to write from other languages, and
   the compiler says so clearly.
9. **An `@export` function cannot be called from a helper in its own package**, only from a root
   body (a test, `main`, or a native library root), and it cannot be passed as a `fn(...)` value.
   So the ABI cannot be wrapped in a test helper: `src/abi_tests.blood` writes every call out
   instead. A zero-length `mut []` literal is also not a passing buffer — the out slot needs real
   storage (`let probe: Vec<u8> = []`).

## What this module does not do

- It does not implement the D1 HTTP API, a local SQLite substitute, or any migration tooling.
- It cannot enforce the row-scan budget on the engine side; see
  [js/HARNESS.md](js/HARNESS.md)
  for the observed reason.
- Independent (non-atomic) batches are *reported* honestly as costing one await per statement.
  This binding's `batch()` has no `noTransaction` mode, so independence is not expressible as
  one round trip, and the module refuses to claim otherwise.
