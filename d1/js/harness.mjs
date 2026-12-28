// Drives the bf_d1 harness against a real D1 binding in a local workerd process.
//
// Nothing here reaches the network beyond 127.0.0.1, and the database lives in a throwaway
// --data-dir that is removed on exit. Assertions are deliberately split in two: verdicts come
// from Blood (via the wasm exports), and the numbers being asserted about -- round trips, host
// calls, whether a column name crossed the boundary -- are measured in JS, so a module cannot
// pass by agreeing with itself.

import { spawn } from "node:child_process"
import { readFileSync, writeFileSync, copyFileSync, mkdtempSync, rmSync, existsSync } from "node:fs"
import { tmpdir } from "node:os"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"
import net from "node:net"
import { BfD1, decodeRequest } from "./bf_d1.mjs"

const here = dirname(fileURLToPath(import.meta.url))
const pkg = join(here, "../..")
const wasmPath = process.env.BF_D1_WASM ?? join(pkg, "build", "bf_d1.wasm")
const workerd = process.env.WORKERD ?? "workerd"

const PREFLIGHT = {
  6: "PreflightBindCount",
  10: "PreflightSql",
  11: "PreflightSql",
  16: "PreflightSql",
  17: "PreflightBindValue",
  18: "PreflightBindValue"
}

async function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer()
    srv.on("error", reject)
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address()
      srv.close(() => resolve(port))
    })
  })
}

async function startWorkerd(port, dataDir) {
  const child = spawn(workerd, ["serve", join(dataDir, "wrangler.json"), "--experimental", "--data-dir", dataDir, "-s", `http=127.0.0.1:${port}`], {
    stdio: ["ignore", "pipe", "pipe"]
  })
  const log = []
  let startupError
  child.once("error", (error) => { startupError = error })
  child.stdout.on("data", (d) => log.push(String(d)))
  child.stderr.on("data", (d) => log.push(String(d)))
  child.on("exit", (code) => {
    if (code !== 0 && code !== null) log.push(`workerd exited ${code}`)
  })
  for (let i = 0; i < 120; i++) {
    if (startupError) throw startupError
    if (child.exitCode !== null) break
    try {
      const res = await fetch(`http://127.0.0.1:${port}/`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ op: "nope" })
      })
      if (res.status === 400) return { child, log }
    } catch {
      // not listening yet
    }
    await new Promise((r) => setTimeout(r, 100))
  }
  child.kill("SIGTERM")
  throw new Error(`workerd did not come up:\n${log.join("")}`)
}

const b64enc = (bytes) => Buffer.from(bytes).toString("base64")
const b64dec = (text) => new Uint8Array(Buffer.from(text, "base64"))

function makeCall(port) {
  return async (payload) => {
    const res = await fetch(`http://127.0.0.1:${port}/`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(payload)
    })
    const text = await res.text()
    if (!res.ok) throw new Error(`${payload.op}: ${text.slice(0, 300)}`)
    return JSON.parse(text)
  }
}

const ascii = (bytes) => {
  let s = ""
  for (const b of bytes) s += b >= 32 && b < 127 ? String.fromCharCode(b) : " "
  return s
}

const results = []
function check(name, ok, detail) {
  results.push({ name, ok, detail })
}

async function main() {
  if (!existsSync(wasmPath)) throw new Error(`missing ${wasmPath}; run the blood build first`)
  const wasmBytes = new Uint8Array(readFileSync(wasmPath))
  // The same module, loaded under node, is what verifies the worker's answers. That is the
  // parity claim: one build, two runtimes, identical verdicts.
  const local = await BfD1.load(wasmBytes)
  check("module imports nothing", local.importedCount === 0, `imports=${local.importedCount}`)

  const port = await freePort()
  const dataDir = mkdtempSync(join(tmpdir(), "bf-d1-"))
  let child, log
  try {
    for (const file of ["wrangler.json", "worker.mjs", "bf_d1.mjs"]) {
      copyFileSync(join(here, file), join(dataDir, file))
    }
    writeFileSync(join(dataDir, "bf_d1.wasm"), wasmBytes)
    const server = await startWorkerd(port, dataDir)
    child = server.child
    log = server.log
    const call = makeCall(port)
    const loaded = await call({ op: "load" })
    check("workerd loaded the same module",
      loaded.caseCount === local.caseCount() && loaded.wireVersion === local.wireVersion(),
      `${JSON.stringify(loaded)} vs node ${local.caseCount()}/${local.wireVersion()}`)
    const n = loaded.caseCount

    const seeded = await call({ op: "probe", sql: "SELECT count(*) AS c FROM users", binds: [] }).catch(() => null)
    if (!seeded) {
      // Case 0 is the schema itself, so it has to run before anything that names `users`.
      const init = await call({ op: "run", case: 0, a0: 0 })
      check("case 00 init_schema", init.verdict === 0, JSON.stringify(init))
    }
    await call({ op: "setup", statements: ["DELETE FROM users"] })
    // Only the filler rows are written by plain JS. The row that cases 03/04/14 read back is
    // written by case 02 through bf_d1, so what they assert is data the module itself placed.
    for (const id of [12, 13]) {
      await call({ op: "setup", statements: [`INSERT INTO users (id, name, score, tags, payload) VALUES (${id}, 'seed-${id}', ${id}.25, 'a,b', X'010203')`] })
    }

    let lastBookmark = null
    let bookmarkRun = null
    for (let c = 0; c < n; c++) {
      const name = local.caseName(c)
      if (c === 0) continue
      const expectsReject = PREFLIGHT[c] !== undefined
      if (c === 12) {
        const bm = await call({ op: "bookmark" })
        lastBookmark = bm.bookmark
      }
      const a0 = [2, 3, 4, 14].includes(c) ? 11 : c === 13 ? 4300 : 4242
      const out = await call({ op: "run", case: c, a0, bookmark: c === 12 ? lastBookmark : null })

      if (expectsReject) {
        check(`case ${String(c).padStart(2, "0")} ${name} rejected preflight`, out.preflight === PREFLIGHT[c], JSON.stringify(out))
        check(`case ${String(c).padStart(2, "0")} cost zero host calls`, Object.keys(out.hostCalls ?? {}).length === 0 && out.roundTrips === 0, JSON.stringify(out.hostCalls))
        continue
      }

      if (out.preflight) {
        check(`case ${String(c).padStart(2, "0")} ${name} was not expected to be rejected`, false, `got ${out.preflight}`)
        continue
      }

      const verdict = out.verdict
      check(`case ${String(c).padStart(2, "0")} ${name} passes in Blood`, verdict === 0, `verdict=${verdict} ${out.hostError ?? ""}`)
      const again = local.caseVerify(c, a0, b64dec(out.response))
      check(`case ${String(c).padStart(2, "0")} node agrees with workerd`, again === verdict, `worker=${verdict} node=${again}`)

      if (c === 12) bookmarkRun = out
      const stmts = out.statements ?? 0
      if (c === 15) {
        // Independence is not expressible on this binding, so it costs one await each.
        check("case 15 independent: one await per statement", out.roundTrips === stmts, JSON.stringify({ rt: out.roundTrips, stmts }))
      } else {
        check(`case ${String(c).padStart(2, "0")} cost exactly one round trip`, out.roundTrips === 1, JSON.stringify({ rt: out.roundTrips }))
        check(`case ${String(c).padStart(2, "0")} one batch, one prepare/bind per statement (${out.binds} values, ${out.hostCalls?.bind} bind calls)`,
          out.hostCalls?.batch === 1 && out.hostCalls?.prepare === stmts && out.hostCalls?.bind === stmts && out.hostCalls?.withSession === 1,
          JSON.stringify(out.hostCalls))
      }

      // Byte-for-byte parity: same source, two runtimes, identical envelope.
      const mine = local.caseRequest(c, a0, c === 12 ? lastBookmark : null)
      check(`case ${String(c).padStart(2, "0")} workerd and node encode identically`, b64enc(mine.bytes) === out.request, `${mine.bytes.length} vs ${out.requestBytes}`)

      if (c === 3) {
        const has = ascii(b64dec(out.response)).includes("payload")
        check("case 03 positional rows carry no column names", !has, has ? "names present in envelope" : "clean")
      }
      if (c === 4) {
        const has = ascii(b64dec(out.response)).includes("payload")
        check("case 04 named rows do carry them", has, has ? "names present" : "missing")
      }
    }

    // Atomic rollback, asserted against the database rather than against the module's
    // account of it: the two seeded rows from the failed batch must not exist.
    const rollback = await call({ op: "rollback" })
    check("rolled-back atomic batch wrote nothing", rollback.verdict === 0, JSON.stringify(rollback))
    const survived = await call({ op: "probe", sql: "SELECT count(*) AS c FROM users WHERE id IN (800, 801)", binds: [] })
    check("database itself confirms zero surviving rows", survived?.row?.c === 0, JSON.stringify(survived))
    const indep = await call({ op: "probe", sql: "SELECT count(*) AS c FROM users WHERE id IN (850, 851)", binds: [] })
    check("independent batch kept the statements that succeeded", indep?.row?.c === 2, JSON.stringify(indep))

    // Case 12 already ran inside a real session above. What Session.apply trusts is that the
    // envelope carries the position it was handed and the answer comes back with a new one;
    // a position that does not match is refused, and that refusal is tested natively.
    check("the bookmark case ran inside a session", bookmarkRun !== null, String(bookmarkRun?.preflight ?? "not run"))
    if (bookmarkRun?.request) {
      const view = decodeRequest(b64dec(bookmarkRun.request))
      check("the request envelope carried the session position it was given", view.bookmark === lastBookmark, JSON.stringify({ want: lastBookmark, got: view.bookmark }))
      check("the answer came back with a position to continue from", typeof bookmarkRun.bookmark === "string" && bookmarkRun.bookmark !== lastBookmark,
        JSON.stringify({ before: lastBookmark, after: bookmarkRun.bookmark }))
    }
    if (process.env.BF_D1_TIMINGS) {
      const samples = []
      for (let i = 0; i < 220; i++) {
        await call({ op: "setup", statements: ["DELETE FROM users WHERE id BETWEEN 900 AND 902"] })
        const start = process.hrtime.bigint()
        const batch = await call({ op: "run", case: 7, a0: 0 })
        const elapsed = Number(process.hrtime.bigint() - start)
        if (batch.verdict !== 0 || batch.statements !== 3 || batch.hostCalls.batch !== 1)
          throw new Error("D1 benchmark did not execute the expected atomic batch")
        if (i >= 20) samples.push(elapsed)
      }
      writeFileSync(process.env.BF_D1_TIMINGS, JSON.stringify({
        wasmBytes: wasmBytes.length, workload: "three atomic inserts via local workerd HTTP", samples
      }) + "\n")
    }
    const bare = local.caseRequest(2, 4404, null)
    check("a request with no session position encodes none", decodeRequest(bare.bytes).bookmark === null, "")

    // The request envelope must describe itself: every byte consumed, nothing implied.
    const req = decodeRequest(b64dec((await call({ op: "run", case: 9, a0: 0 })).request))
    check("request envelope consumed with no leftover bytes", req.consumed === req.length, JSON.stringify({ c: req.consumed, l: req.length }))
    check("case 02 binds arrive ordered by placeholder index",
      req.statements.length === 1 && req.statements[0].values[0] === 0, JSON.stringify(req.statements[0].values))
    const insertReq = local.caseRequest(2, 11, null)
    const insertView = decodeRequest(insertReq.bytes)
    check("binds arrive in ?1..?N order with their types",
      insertView.statements[0].values[0] === 11 && insertView.statements[0].values[1] === "user-11" && insertView.statements[0].values[4] instanceof ArrayBuffer,
      JSON.stringify(insertView.statements[0].values, (k, v) => v instanceof ArrayBuffer ? "AB" : v))
  } finally {
    child?.kill("SIGTERM")
    rmSync(dataDir, { recursive: true, force: true })
  }

  const pad = (s, w) => String(s).padEnd(w)
  console.log("")
  let failed = 0
  for (const r of results) {
    if (!r.ok) failed++
    console.log(`${r.ok ? "PASS" : "FAIL"}  ${pad(r.name, 62)}${r.ok ? "" : r.detail ?? ""}`)
  }
  console.log(`\n${results.length - failed}/${results.length} checks passed`)
  if (failed > 0) {
    console.log("\n--- workerd log ---\n" + log.join("").slice(-3000))
    process.exit(1)
  }
}

main().catch((e) => {
  console.error("harness error:", e.stack ?? e.message)
  process.exit(2)
})
