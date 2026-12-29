# The workerd harness

```sh
make d1-worker
```

Spawns a **local** `workerd serve` with a real D1 binding, POSTs to it over `127.0.0.1`, and
asserts. The database lives in a `mkdtemp` `--data-dir` that is removed in a `finally`. No network
beyond loopback, no remote D1, no wrangler deploy.

```
wrangler.json   binding DB, database bf_d1, no_bundle, compatibility_date 2026-12-01
worker.mjs      Worker entry: imports the bundled .wasm, wraps env.DB in a counting Proxy
bf_d1.mjs       the host: request decode, D1 call, response encode
harness.mjs     the driver: starts workerd, runs 19 cases + cross-cutting checks
```

Versions this was run against: `workerd 2026-12-23` (v8 16.1.169.4), `node v25.9.0`. D1 requires
`--experimental` on this build.

## Why the checks are split in two

Verdicts come from Blood. The *numbers* the verdicts talk about — round trips, host calls,
whether a column name crossed the boundary, the exact bytes of an envelope — are measured in JS.
A module that graded its own homework would pass by agreeing with itself, so:

- `worker.mjs` wraps `env.DB` in nested Proxies that tally `withSession`, `prepare`, `bind`,
  `batch`, `all`, `run`, `raw`. `roundTrips` is counted at the call that actually awaits.
- `harness.mjs` loads the **same** wasm a second time under node and re-runs `case_verify` on the
  bytes workerd returned, and re-runs `case_request` and compares the result byte-for-byte.
  That is the parity claim: one build, two runtimes, identical verdicts and identical envelopes.
- Rollback is asserted against the **database** (`SELECT count(*) … WHERE id IN (800, 801)` → 0),
  not against the module's account of it.

## What the 95 checks cover

| Group | Checks |
|---|---|
| Module shape | imports nothing (0 imports), workerd and node agree on case count and wire version |
| 19 cases × Blood verdict | every case's assertions computed inside Blood, then re-computed under node |
| Byte parity | request envelope from workerd equals the one node encodes |
| Cost | exactly 1 round trip per atomic batch, 1 `batch()`, 1 `prepare()` and 1 `bind()` per statement regardless of value count (100 values → 1 bind), 1 `withSession()`; **0** host calls and **0** round trips for every preflight rejection |
| Positional rows | case 03 (positional) carries no `"payload"` string anywhere in the response envelope; case 04 (named) does |
| Atomicity | a failing batch writes nothing, confirmed by a fresh read |
| Independence | case 15 costs one await per statement, and the statements that succeeded survive |
| Sessions | case 12 ran inside a real session; the request carried the position it was given; the answer came back with a *different* one |
| Recovery | after a rolled-back atomic batch the **same session object** keeps serving batches, keeps the position the last commit gave it, and hands the driver a position that still continues a `bf_d1` session |
| Envelope | request consumed with no leftover bytes; binds arrive ordered by `?N` index with their types; a request with no session position encodes none |

Run it: the driver prints `PASS`/`FAIL` per check and exits non-zero on any failure.

## Artifact this run was made against

```
build/bf_d1.wasm  sha256 7fe64ddeb43349ef67940a25d76d6588d837731a63d899940f6d8fc78ed1fa3d
                  65,545 bytes, 0 imports, 19 cases, wire 0xD101
```

The build is reproducible from the committed sources; the hash is recorded so a green harness run
can be tied to a specific artifact rather than to "whatever was in `build/`".

## Verified against the engine, versus documented

Everything below was **observed** on `workerd 2026-12-23`. Where a comment in the code or a
default in `Limits` disagrees with the hosted documentation, that is stated here rather than
buried there.

| Claim | Status | What was seen |
|---|---|---|
| One `batch()` = one round trip, all-or-nothing | **verified** | 1 `batch()` call, 1 await; rolled-back rows absent on read-back |
| One `bind()` per statement regardless of value count | **verified** | 100 values → 1 `bind()` call |
| Positional rows need no column-name strings | **verified** | `results[0]` keys are always present, so the host projects `Object.keys()` into row arrays; the name list is emitted only for `Returns.RowsNamed` and is absent from the envelope otherwise |
| Bind ceiling per statement | **verified, differs from docs** | workerd answers `?1..?100` and rejects `?101` with "variable number must be between ?1 and ?100". Hosted docs say 99. `Limits.max_binds` is 100 because that is what this engine enforces — callers targeting a hosted database should **narrow** it, not rely on the engine |
| Bookmarks | **verified** | a fresh `withSession()` has **no** bookmark; `getBookmark()` only exists after the first statement, so the driver primes the session before asking |
| Bookmarks advance on reads | **verified** | a read-only batch moved the position; the new value differs from the one sent |
| Reusing a session after a failed atomic batch | **verified** (also on `workerd 2026-12-17`) | the chaos probe commits, then fails a batch whose first statement had already applied, then keeps the **same** session object: two further batches succeed, the rolled-back row stays absent and the new write lands, both read inside the session and confirmed outside it. `getBookmark()` does not throw across the failure and reports the position the last commit established — a rollback neither loses nor moves it. That position is accepted by `withSession()` on a later `bf_d1` request |
| Rows-read limit | **documented, not enforceable** | this build exposes neither `getRowsReadLimit()` nor a setter, and no `stmt.setMaxScanRows`. So `bf_d1` reads `meta.rows_read` back and fails in `run` with `RowLimitExceeded`. The guarantee is "the caller is told", **not** "the engine stopped scanning" |
| Independent (non-atomic) batches in one round trip | **not expressible** | `batch()` takes one argument and has no `noTransaction` mode. Independence costs one await per statement. Case 15 asserts that cost instead of hiding it |
| Compound SQL (`a; b`) | **verified, silently lossy** | D1 runs the tail and **discards the head's rows** without an error. Rejected in preflight via `sql.statement_count`, which is literal- and comment-aware so `';'` inside a string does not split |
| `bind(NaN)` | **verified, silently lossy** | answers `[[null]]`. Rejected in preflight (`PreflightBindValue`) |
| `bind(2^53)` integers | **verified, silently lossy** | low bits are dropped on the way in. `representable()` allows `±(2^53 − 1)` and refuses beyond |
| Blobs | **verified, surprising shape** | BLOB columns come back as a plain JS `Array` of numbers, not `Uint8Array`/`ArrayBuffer`. The host's `cellWriter` handles all three |
| Duplicate column aliases | **verified** | `SELECT 1 AS a, 2 AS a` collapses to one key in `results[0]`; positional projection is immune, named projection is not |
| `db.query()` | **unusable locally** | needs an unbundle-disabled path this configuration does not provide; everything goes through `prepare().bind().all/run/raw` |
| `WebAssembly.compile` in a Worker | **refused** | "Wasm code generation disallowed by embedder". The module must be a **bundled `.wasm` import**, so the driver stages it beside the Worker in a temporary directory |

## Notes on running workerd here

- `--experimental` is required for the D1 binding.
- `--data-dir <tmp>` is the correct flag on this build; `persist_to` in the config is not.
- A capnp config was tried and rejected: `embed` is undefined and `d1Databases` is not a field of
  the D1 outer-namespace entry. `wrangler.json` is what works.
- `cloudflare.config.json` pulls in esbuild and ignores the bindings, so it is not used.
- With `no_bundle: true`, workerd resolves `./bf_d1.wasm` relative to the staged Worker.
  The driver writes the same bytes it loads in Node.js.
