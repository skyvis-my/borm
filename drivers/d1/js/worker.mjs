// Worker entry for the bf_d1 D1 harness. It holds the D1 binding and the wasm module; the
// driver only ever sends case numbers and gets verdicts back.
//
// The harness bundles the freshly compiled Wasm beside this module in a temporary directory.

import { BfD1, CodeName, decodeRequest, execute } from "./bf_d1.mjs"
import { certify } from "./cert.mjs"
import wasmModule from "./bf_d1.wasm"

let bf = null
let lastBookmark = null

/// Counts every crossing from JS into the D1 binding. `execute()` reports its own
/// round-trip count; this is the independent check that the number is not self-reported.
function counted(db) {
  const tally = {}
  const note = (name) => {
    tally[name] = (tally[name] ?? 0) + 1
  }
  const wrapStatement = (st) =>
    new Proxy(st, {
      get(target, prop) {
        const v = target[prop]
        if (typeof v !== "function") return v
        if (prop === "bind") {
          return (...args) => {
            note("bind")
            return wrapStatement(target.bind(...args))
          }
        }
        return async (...args) => {
          note(String(prop))
          return v.apply(target, args)
        }
      }
    })
  const wrapSession = (session) =>
    new Proxy(session, {
      get(target, prop) {
        const v = target[prop]
        if (typeof v !== "function") return v
        if (prop === "prepare") {
          return (sql, ...rest) => {
            note("prepare")
            return wrapStatement(target.prepare(sql, ...rest))
          }
        }
        if (prop === "batch") {
          return async (stmts) => {
            note("batch")
            return target.batch(stmts)
          }
        }
        if (prop === "getBookmark") return () => target.getBookmark()
        return v.bind(target)
      }
    })
  return {
    tally,
    db: new Proxy(db, {
      get(target, prop) {
        const v = target[prop]
        if (prop === "withSession") {
          return (bm) => {
            note("withSession")
            return wrapSession(target.withSession(bm))
          }
        }
        if (typeof v !== "function") return v
        return (...args) => {
          note(String(prop))
          return v.apply(target, args)
        }
      }
    })
  }
}

const b64enc = (bytes) => {
  let s = ""
  for (let i = 0; i < bytes.length; i += 0x8000) {
    s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000))
  }
  return btoa(s)
}
const b64dec = (text) => {
  const bin = atob(text)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
  return out
}

async function opLoad() {
  // No bytes over the wire: the module is a bundled Wasm module, as it must be on a real
  // Worker. What the driver checks against is this same instance's own output.
  bf = await BfD1.load(wasmModule)
  return { caseCount: bf.caseCount(), wireVersion: bf.wireVersion(), sources: { op: "load" } }
}

/// Asks Blood to build a request, runs it against D1, and hands Blood the answer to check.
async function opRun(body, env) {
  const c = body.case | 0
  const a0 = body.a0 | 0
  const bookmark = body.bookmark ?? (body.useLast ? lastBookmark : null)
  const req = bf.caseRequest(c, a0, bookmark)
  if (req.error) {
    // Rejected before the database was touched: zero host calls is the whole point.
    return { case: c, preflight: req.error, preflightCode: CodeName[req.error], roundTrips: 0, hostCalls: {} }
  }
  const view = decodeRequest(req.bytes)
  const { db, tally } = counted(env.DB)
  const out = await execute(db, req.bytes)
  if (body.useLast && out.bookmark) lastBookmark = out.bookmark
  const verdict = bf.caseVerify(c, a0, out.bytes)
  return {
    case: c,
    name: bf.caseName(c),
    verdict,
    roundTrips: out.roundTrips,
    hostCalls: tally,
    statements: view.statements.length,
    binds: view.statements.reduce((n, s) => n + s.values.length, 0),
    requestBytes: req.bytes.length,
    responseBytes: out.bytes.length,
    request: b64enc(req.bytes),
    response: b64enc(out.bytes),
    bookmark: out.bookmark ?? null,
    hostError: out.error ?? null
  }
}

async function opRollback(env) {
  const req = bf.rollbackRequest()
  if (req.error) return { preflight: req.error }
  const { db } = counted(env.DB)
  const out = await execute(db, req.bytes)
  return { verdict: bf.rollbackVerify(out.bytes), roundTrips: out.roundTrips, hostError: out.error ?? null }
}

/// Set-up writes the harness needs before a case can mean anything. These are deliberately
/// plain JS, not bf_d1 calls: a failure here must not be mistaken for a failure of the module.
async function opSetup(body, env) {
  for (const sql of body.statements) {
    await env.DB.prepare(sql).run()
  }
  return { ok: true }
}

/// A session position to continue from, for the continuation case.
///
/// Verified on this binding: a session that has not run anything yet has no bookmark at all
/// (`getBookmark()` is undefined). The position only exists once a statement has executed, so
/// establishing one costs a round trip and the harness pays it here rather than pretending.
async function opBookmark(env) {
  const session = env.DB.withSession()
  await session.batch([session.prepare("SELECT 1 AS prime").bind()])
  return { bookmark: session.getBookmark() ?? null }
}

/// Reads a session position without letting a refusal look like a null position.
function bookmarkOf(session) {
  try {
    return { bookmark: session.getBookmark() ?? null }
  } catch (error) {
    return { bookmark: null, threw: String(error?.message ?? error) }
  }
}

/// Chaos probe: commit, break an atomic batch in mid-flight, then keep using the same session.
///
/// Deliberately plain JS, like opSetup. `execute()` opens a fresh session per request, so the
/// module's own path never asks the question this does: whether a binding hands back a session that
/// still works after the batch it was given rolled back. The driver asserts the outcome against the
/// database rather than against this reply.
async function opChaos(body, env) {
  const { db, tally } = counted(env.DB)
  const session = db.withSession()
  const id = body.id | 0
  const seed = (row, name) =>
    session
      .prepare("INSERT INTO users (id, name, score, tags, payload) VALUES (?1, ?2, ?3, ?4, ?5)")
      .bind(row, name, row / 4, "a,b", new Uint8Array([1, 2, 3]))
  const count = (row) =>
    session.prepare("SELECT count(*) AS c FROM users WHERE id = ?1").bind(row)

  const first = bookmarkOf(session)
  // A committed batch comes first: a position only exists once something has run, and the thing
  // worth knowing is what a rollback does to a position the caller is already holding.
  await session.batch([seed(id - 1, "chaos-committed")])
  const committed = bookmarkOf(session)

  // The collision is the second statement, so the first write is already applied when the batch
  // fails: only an actual rollback makes `id` absent again.
  let broke = null
  try {
    await session.batch([seed(id, "chaos-first"), seed(id, "chaos-again")])
  } catch (error) {
    broke = String(error?.message ?? error)
  }
  const afterBreak = bookmarkOf(session)

  // Same session object, no second withSession(). If reuse is refused, this throws and `reused`
  // stays null.
  let reused = null
  let reuseError = null
  try {
    const out = await session.batch([seed(id + 1, "chaos-after"), count(id), count(id + 1)])
    reused = {
      changes: out[0]?.meta?.changes ?? null,
      rolledBack: Number(out[1]?.results?.[0]?.c ?? -1),
      written: Number(out[2]?.results?.[0]?.c ?? -1)
    }
  } catch (error) {
    reuseError = String(error?.message ?? error)
  }
  const afterReuse = bookmarkOf(session)

  // And once more: recovery that lasts a single batch is not recovery.
  let again = null
  let againError = null
  try {
    const out = await session.batch([count(id + 1)])
    again = Number(out[0]?.results?.[0]?.c ?? -1)
  } catch (error) {
    againError = String(error?.message ?? error)
  }
  return {
    hostCalls: tally,
    first,
    committed,
    broke,
    afterBreak,
    reused,
    reuseError,
    afterReuse,
    again,
    againError,
    last: bookmarkOf(session)
  }
}

/// Reads back a scalar without involving bf_d1, so the driver can assert on database state
/// rather than on what the module claims about it.
async function opProbe(body, env) {
  const row = await env.DB.prepare(body.sql).bind(...(body.binds ?? [])).first()
  return { row }
}

export default {
  async fetch(req, env) {
    const body = await req.json()
    let result
    switch (body.op) {
      case "certify":
        try { result = await certify(env.DB) } catch (error) { return new Response(String(error), { status: 500 }) }
        break
      case "load":
        result = await opLoad()
        break
      case "run":
        result = await opRun(body, env)
        break
      case "rollback":
        result = await opRollback(env)
        break
      case "setup":
        result = await opSetup(body, env)
        break
      case "probe":
        result = await opProbe(body, env)
        break
      case "bookmark":
        result = await opBookmark(env)
        break
      case "chaos":
        result = await opChaos(body, env)
        break
      case "lastBookmark":
        result = { bookmark: lastBookmark }
        break
      default:
        return new Response("unknown op", { status: 400 })
    }
    return new Response(JSON.stringify(result), { headers: { "content-type": "application/json" } })
  }
}
