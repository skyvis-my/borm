// Regression fixtures for js/bf_d1.mjs, taken from the pre-optimization host and from the real
// Blood module (build/bf_d1.wasm) loaded under node. Byte goldens: any change to the envelope, the
// decoded values, the host call order, the round-trip count or a thrown message fails here.
// Run: node --test packages/runtime/d1/js/
import test from "node:test"
import assert from "node:assert/strict"
import { createHash } from "node:crypto"
import { existsSync, readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"
import { BfD1, Code, decodeRequest, encodeResponse, execute } from "./bf_d1.mjs"

const wasmPath = process.env.BF_D1_WASM ?? join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "..", "build", "bf_d1.wasm")
const haveWasm = existsSync(wasmPath)
const sha = (b) => createHash("sha256").update(b).digest("hex").slice(0, 16)
const BMS = [null, null, "position-abc", "\u4f60".repeat(300)]
const A0 = [0, 11, 4242, 4300]
const cells = [null, undefined, 0, -0, 1, -1, 42, 2 ** 53 - 1, 2 ** 53, -(2 ** 53) - 1, 1.5, NaN, Infinity, -Infinity, 5e-324, 1e308, 10n ** 30n, (1n << 63n) - 1n, true, false, "", "user-11", "\u0000 nul", "\ud800 lone \ud83d tail", "\u0301", "\u05e2\u05d1\u05e8\u05d9\u05ea", "\u4f60".repeat(900), new Uint8Array([0, 1, 253, 254, 255]), new Uint8Array(0), (() => { const u = new Uint8Array(10); for (let i = 0; i < 10; i++) u[i] = i; return u.subarray(3, 8) })(), new Uint8Array([1, 2, 3]).buffer, new DataView(Uint8Array.of(9, 8, 7).buffer), Int16Array.of(1, 258), [1, 2, 3], [], [300, -1, 1.5, NaN, undefined, "7", true, null], { a: 1 }, { toString: () => "custom" }, new Date(Date.UTC(2026, 11, 28, 1, 2, 3)), () => 1]

const G = {"enc":{"cells":"85a5d066d82d329d","named":"7af5e88ba03e742a","metaOnly":"e04d9d8807585ac6","empty":"07c2ff2a72bea04f","error":"a2ebbb1467712445","errNull":"5ee93d6948964074","long":"c5a1b0a3929ee8f7","bmEmpty":"07c2ff2a72bea04f","grid":"9e9e1103fd025138"},"req":[[0,0,"3abfeb1b3fc0c253","F",2,"-",""],[0,1,"3abfeb1b3fc0c253","F",2,"-",""],[0,2,"3abfeb1b3fc0c253","F",2,"-",""],[0,3,"3abfeb1b3fc0c253","F",2,"-",""],[1,0,"c0fe22bffabeeace","F",1,"-","n0"],[1,1,"20da237f6c53a97f","F",1,"-","n11"],[1,2,"4b9feb650e4ebf3e","F",1,"-","n4242"],[1,3,"7fc650108b69cb20","F",1,"-","n4300"],[2,0,"74ee05844b2b16db","F",1,"-","n0|user-0|n0|a,b|AB"],[2,1,"ac7aa54b0da8daa7","F",1,"-","n11|user-11|n2.75|a,b|AB"],[2,2,"b9d847bb8c7d60b2","F",1,"-","n4242|user-4242|n1060.5|a,b|AB"],[2,3,"a7930a7c4b7ed386","F",1,"-","n4300|user-4300|n1075|a,b|AB"],[3,0,"998ec07a71287314","F",1,"-","n0"],[3,1,"bbf21736e503397b","F",1,"-","n11"],[3,2,"5624ae5695ad8aed","F",1,"-","n4242"],[3,3,"9e6a1deb824389c3","F",1,"-","n4300"],[4,0,"7f2f597108b7c4c4","F",1,"-","n0"],[4,1,"fa635db00299d9f4","F",1,"-","n11"],[4,2,"4d3987c919336dc1","F",1,"-","n4242"],[4,3,"f1c6ec81fdce4b3b","F",1,"-","n4300"],[5,0,"df200cdff71bb297","F",1,"-","n1|n2|n3|n4|n5|n6|n7|n8|n9|n10|n11|n12|n13|n14|n15|n16|n17|n"],[5,1,"df200cdff71bb297","F",1,"-","n1|n2|n3|n4|n5|n6|n7|n8|n9|n10|n11|n12|n13|n14|n15|n16|n17|n"],[5,2,"df200cdff71bb297","F",1,"-","n1|n2|n3|n4|n5|n6|n7|n8|n9|n10|n11|n12|n13|n14|n15|n16|n17|n"],[5,3,"df200cdff71bb297","F",1,"-","n1|n2|n3|n4|n5|n6|n7|n8|n9|n10|n11|n12|n13|n14|n15|n16|n17|n"],[6,0,"EPreflightBindCount"],[6,1,"EPreflightBindCount"],[6,2,"EPreflightBindCount"],[6,3,"EPreflightBindCount"],[7,0,"5f03fa6f577faef2","F",3,"-","n900|user-900|n225|a,b|AB|n901|user-901|n225.25|a,b|AB|n902|"],[7,1,"5f03fa6f577faef2","F",3,"-","n900|user-900|n225|a,b|AB|n901|user-901|n225.25|a,b|AB|n902|"],[7,2,"5f03fa6f577faef2","F",3,"-","n900|user-900|n225|a,b|AB|n901|user-901|n225.25|a,b|AB|n902|"],[7,3,"5f03fa6f577faef2","F",3,"-","n900|user-900|n225|a,b|AB|n901|user-901|n225.25|a,b|AB|n902|"],[8,0,"c9413150a102710f","F",3,"-","n800|user-800|n200|a,b|AB|n1|n801|user-801|n200.25|a,b|AB"],[8,1,"c9413150a102710f","F",3,"-","n800|user-800|n200|a,b|AB|n1|n801|user-801|n200.25|a,b|AB"],[8,2,"c9413150a102710f","F",3,"-","n800|user-800|n200|a,b|AB|n1|n801|user-801|n200.25|a,b|AB"],[8,3,"c9413150a102710f","F",3,"-","n800|user-800|n200|a,b|AB|n1|n801|user-801|n200.25|a,b|AB"],[9,0,"42dda48aa1ac3d3f","F",1,"-","n0"],[9,1,"42dda48aa1ac3d3f","F",1,"-","n0"],[9,2,"42dda48aa1ac3d3f","F",1,"-","n0"],[9,3,"42dda48aa1ac3d3f","F",1,"-","n0"],[10,0,"EPreflightSql"],[10,1,"EPreflightSql"],[10,2,"EPreflightSql"],[10,3,"EPreflightSql"],[11,0,"EPreflightSql"],[11,1,"EPreflightSql"],[11,2,"EPreflightSql"],[11,3,"EPreflightSql"],[12,0,"EPreflightSql"],[12,1,"EPreflightSql"],[12,2,"d8f2d7e211a774b0","F",1,"B12","n700|user-700|n175|a,b|AB"],[12,3,"c3c35f71114f0a9c","F",1,"B300","n700|user-700|n175|a,b|AB"],[13,0,"2ab21e1c24c1828a","F",1,"-","n0|nully"],[13,1,"1c28b17bdca1abd3","F",1,"-","n11|nully"],[13,2,"a77ed1640b7af0d9","F",1,"-","n4242|nully"],[13,3,"fc845f870c3f1fe2","F",1,"-","n4300|nully"],[14,0,"f3c0621f23fe0920","F",1,"-","n0"],[14,1,"3db362ab78ec4d15","F",1,"-","n11"],[14,2,"94a23e897177829d","F",1,"-","n4242"],[14,3,"1c56cdfdf83cb898","F",1,"-","n4300"],[15,0,"f564718c3c609cb9","F",3,"-","n850|user-850|n212.5|a,b|AB|n1|n851|user-851|n212.75|a,b|AB"],[15,1,"f564718c3c609cb9","F",3,"-","n850|user-850|n212.5|a,b|AB|n1|n851|user-851|n212.75|a,b|AB"],[15,2,"f564718c3c609cb9","F",3,"-","n850|user-850|n212.5|a,b|AB|n1|n851|user-851|n212.75|a,b|AB"],[15,3,"f564718c3c609cb9","F",3,"-","n850|user-850|n212.5|a,b|AB|n1|n851|user-851|n212.75|a,b|AB"],[16,0,"EPreflightSql"],[16,1,"EPreflightSql"],[16,2,"EPreflightSql"],[16,3,"EPreflightSql"],[17,0,"EPreflightBindValue"],[17,1,"EPreflightBindValue"],[17,2,"EPreflightBindValue"],[17,3,"EPreflightBindValue"],[18,0,"EPreflightBindValue"],[18,1,"EPreflightBindValue"],[18,2,"EPreflightBindValue"],[18,3,"EPreflightBindValue"]],"sql":{"0":"EPreflightSql","8":"EPreflightBindCount","33":"EPreflightBindCount","500":"EPreflightBindCount","60016":["7ee35b0be55a3a9e",1]},"exec":{"atomic":["912dfab787ccc4a1",1,"next-position","undefined",false,"S,p78,b5,B1",""],"atomicFail":["77034160faa98201",1,"next-position","UNIQUE constraint failed",false,"S,p78,b5,B1","UNIQUE constraint failed"],"bmThrow":["bae8ee769ded68c2",1,"null","undefined",false,"S,p78,b5,B1",""],"withBookmark":["7c1bbca405a54fbd",1,"next-position","undefined",false,"S:14,p78,b5,B1",""],"independent":["1310891570701a14",3,"next-position","Cannot read properties of undefined (reading 'length')",true,"S,p78,b5,p37,b1,p78,b5",""],"prepareThrows":"Error:prepare refused","bindThrows":"Error:bind refused","sessionThrows":"Error:no session","badMagic":"Error:bf_d1 host: bad request magic 0x7070707","badVersion":"Error:bf_d1 host: wire version 9","truncated":"RangeError:Offset is outside the bounds of the DataView","unknownTag":"Error:bf_d1 host: unknown bind tag 77","mutation":"9b16fec9c9bd2ef1","mutationCount":961},"misc":{"rollback":"a0b921b592a40610","names":"init_schema,unsafe_int_bind_rejected,true","preflight":"PreflightBindCount,PreflightSql,PreflightSql,PreflightSql,PreflightBindValue,PreflightBindValue","blobAb":0}}

test("response envelope bytes are frozen", () => {
  const grid = Array.from({ length: 2000 }, (_, r) => [r, "row-" + r, r * 1.5, null, new Uint8Array([r & 255]), r % 2 === 0, r, "\u4f60".repeat(4)])
  const wide = Array.from({ length: 400 }, (_, r) => [r, "v".repeat(r % 50)])
  assert.equal(sha(encodeResponse({ results: [{ metaOnly: false, names: false, colNames: ["c"], rows: cells.map((v) => [v]), meta: {} }] })), G.enc.cells)
  assert.equal(sha(encodeResponse({ results: [{ metaOnly: false, names: true, colNames: ["id", "\u4f60", "b"], rows: [[1, "x", null], [2, "", new Uint8Array([7])]], meta: { changes: 3, last_row_id: 9, rows_read: 2, rows_written: 1 } }], bookmark: "bm-\u4f60", priorBookmark: "p" })), G.enc.named)
  assert.equal(sha(encodeResponse({ results: [{ metaOnly: true, names: false, colNames: [], rows: [], meta: {} }] })), G.enc.metaOnly)
  assert.equal(sha(encodeResponse({ results: [] })), G.enc.empty)
  assert.equal(sha(encodeResponse({ results: [], ok: false, error: "boom", errCode: Code.HostRejected, bookmark: null })), G.enc.error)
  assert.equal(sha(encodeResponse({ results: [{ metaOnly: false, names: false, colNames: [], rows: [], meta: {} }], ok: false, error: null, errCode: undefined })), G.enc.errNull)
  assert.equal(sha(encodeResponse({ results: [{ metaOnly: false, names: true, colNames: Array.from({ length: 8 }, (_, i) => "col_" + i), rows: grid, meta: { rows_read: 2000 } }] })), G.enc.long)
  assert.equal(sha(encodeResponse({ results: [{ metaOnly: false, names: false, colNames: ["a", "b"], rows: wide, meta: { changes: 1 } }] })), G.enc.grid)
  assert.equal(sha(encodeResponse({ results: [], bookmark: "", priorBookmark: "" })), G.enc.bmEmpty, "an empty position is absent, not a zero-length span")
})

test("requests Blood built still decode to the same values", { skip: !haveWasm }, async () => {
  const local = await BfD1.load(new Uint8Array(readFileSync(wasmPath)))
  const shape = (v) => v.map((x) => (x instanceof ArrayBuffer ? "AB" : ArrayBuffer.isView(x) ? "V" : typeof x === "number" ? "n" + x : String(x))).join("|")
  for (const [c, b, want, full, stmts, bm, vals] of G.req) {
    const made = local.caseRequest(c, A0[b], BMS[b])
    if (want.startsWith("E")) {
      assert.equal("E" + made.error, want, `case ${c}/${b} rejection`)
      continue
    }
    const d = decodeRequest(made.bytes)
    assert.equal(sha(made.bytes), want, `case ${c}/${b} envelope`)
    assert.equal(full, "F", `case ${c}/${b} must consume every byte`)
    assert.equal(d.consumed, d.length)
    assert.equal(d.statements.length, stmts)
    assert.equal(d.bookmark === null ? "-" : "B" + d.bookmark.length, bm)
    assert.equal(shape(d.statements.flatMap((s) => s.values)).slice(0, 60), vals, `case ${c}/${b} bind values`)
  }
  for (const sql of ["SELECT 1", "", "SELECT ?1 /* " + "a".repeat(60000) + " */", "INSERT INTO users VALUES (?1, ?2)", "\u4f60".repeat(500)]) {
    const r = local.sqlRequest(sql, 7)
    const want = G.sql[sql.length]
    assert.equal(r.error ? "E" + r.error : sha(r.bytes), Array.isArray(want) ? want[0] : want, "sql " + sql.slice(0, 12))
    if (!r.error) assert.equal(decodeRequest(r.bytes).statements[0].values.length, want[1])
  }
  assert.equal(sha(local.rollbackRequest().bytes), G.misc.rollback)
  assert.equal([local.caseName(0), local.caseName(18), local.caseName(9999).length > 0].join(","), G.misc.names)
  assert.equal([6, 10, 11, 16, 17, 18].map((c) => local.caseRequest(c, 4242, null).error).join(","), G.misc.preflight)
  assert.equal(decodeRequest(local.caseRequest(14, 0, null).bytes).statements.flatMap((s) => s.values).filter((v) => v instanceof ArrayBuffer).length, G.misc.blobAb, "blob binds must reach D1 as ArrayBuffer")
})

function fakeDb(plans, log) {
  const ans = (sql) => { if (plans.throwIn && sql.includes(plans.throwIn)) throw new Error("no such column: boom"); return plans.rows }
  const session = {
    prepare(sql) { log.push("p" + sql.length); return { _sql: sql, bind(...v) { log.push("b" + v.length); this._v = v; return this }, all: async () => { log.push("a" + this._sql.length); return ans(this._sql) }, run: async () => { log.push("r"); return ans(this._sql) } } },
    batch: async (st) => { log.push("B" + st.length); if (plans.batchThrows) throw new Error(plans.batchThrows); return st.map((s) => ans(s._sql)) },
    getBookmark: () => (plans.bmThrows ? (() => { throw new Error("no position") })() : plans.bookmark ?? "next-position")
  }
  return { withSession: (bm) => { log.push(bm === undefined ? "S" : "S:" + bm.length); return session } }
}

test("execute keeps its bytes, costs, order and error channel", { skip: !haveWasm }, async () => {
  const local = await BfD1.load(new Uint8Array(readFileSync(wasmPath)))
  const rows = { results: [{ id: 11, name: "user-11", score: 2.5, tags: "a,b", payload: [1, 2, 3] }], meta: { changes: 1, last_row_id: 11, rows_read: 1, rows_written: 1 } }
  const req = { atomic: [local.caseRequest(2, 11, null).bytes, { rows }], atomicFail: [local.caseRequest(2, 11, null).bytes, { rows, batchThrows: "UNIQUE constraint failed" }], bmThrow: [local.caseRequest(2, 11, null).bytes, { rows, bmThrows: true }], withBookmark: [local.caseRequest(12, 4242, "prior-position").bytes, { rows }], independent: [local.caseRequest(15, 0, null).bytes, { rows: { results: [], meta: { changes: 0 } }, throwIn: "ORDER" }] }
  for (const [k, [bytes, plans]] of Object.entries(req)) {
    const log = []
    const seen = []
    const o = await execute(fakeDb(plans, log), bytes, { onFailure: (m) => seen.push(m) })
    const [want, rt, bm, err, partial, wantLog, wantSeen] = G.exec[k]
    assert.equal(sha(o.bytes), want, `execute ${k}: envelope`)
    assert.equal(o.roundTrips, rt, `execute ${k}: round trips`)
    assert.equal(String(o.bookmark), bm, `execute ${k}: bookmark`)
    assert.equal(String(o.error), err, `execute ${k}: error`)
    assert.equal(o.partial === true, partial, `execute ${k}: partial flag`)
    assert.equal(log.join(","), wantLog, `execute ${k}: host call order`)
    assert.equal(seen.join(";"), wantSeen, `execute ${k}: onFailure`)
  }
})

test("a throw from the binding is not swallowed into an envelope", { skip: !haveWasm }, async () => {
  const local = await BfD1.load(new Uint8Array(readFileSync(wasmPath)))
  const bytes = local.caseRequest(2, 11, null).bytes
  const grab = async (fn) => { try { return "ok:" + await fn() } catch (e) { return e.constructor.name + ":" + e.message } }
  assert.equal(await grab(() => execute({ withSession: () => ({ prepare: () => { throw new Error("prepare refused") } }) }, bytes)), G.exec.prepareThrows)
  assert.equal(await grab(() => execute({ withSession: () => ({ prepare: () => ({ bind: () => { throw new Error("bind refused") } }) }) }, bytes)), G.exec.bindThrows)
  assert.equal(await grab(() => execute({ withSession: () => { throw new Error("no session") } }, bytes)), G.exec.sessionThrows)
})

test("malformed request envelopes keep their messages", { skip: !haveWasm }, async () => {
  const local = await BfD1.load(new Uint8Array(readFileSync(wasmPath)))
  const req = local.caseRequest(2, 11, null).bytes
  const grab = (fn) => { try { fn(); return "ok" } catch (e) { return e.constructor.name + ":" + e.message } }
  const junk = new Uint8Array(req.length).fill(7)
  assert.equal(grab(() => decodeRequest(junk)), G.exec.badMagic)
  const ver = Uint8Array.from(req); ver[4] = 9
  assert.equal(grab(() => decodeRequest(ver)), G.exec.badVersion)
  assert.equal(grab(() => decodeRequest(req.subarray(0, req.length - 6))), G.exec.truncated)
  const tag = new Uint8Array([0x42, 0x46, 0x52, 0x31, 1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0x53, 1, 1, 0, 0, 0, 77])
  assert.equal(grab(() => decodeRequest(tag)), G.exec.unknownTag, "an illegal bind tag")
  assert.equal(decodeRequest(Uint8Array.from(req).subarray(0, req.length)).consumed, req.length, "a view of a larger buffer still decodes")
})

test("every malformed byte and truncation keeps its outcome", { skip: !haveWasm }, async () => {
  const local = await BfD1.load(new Uint8Array(readFileSync(wasmPath)))
  const req = local.caseRequest(2, 11, null).bytes
  const rep = (k, v) => (v instanceof ArrayBuffer ? "AB" + sha(new Uint8Array(v)) : ArrayBuffer.isView(v) ? "V" + sha(v) : typeof v === "number" && Object.is(v, -0) ? "-0" : v)
  const grab = (fn) => { try { return "ok" + JSON.stringify(fn(), rep) } catch (e) { return e.constructor.name + ":" + e.message } }
  const out = []
  const sweep = (src, fs, xor) => { for (let i = 0; i < src.length; i++) for (const f of fs) { const b = Uint8Array.from(src); b[i] = xor ? (b[i] ^ f) & 0xff : f; out.push(grab(() => decodeRequest(b))) } }
  sweep(req, [0x00, 0xff, 0x80, 0x01, 0x7f], true)
  for (let n = 0; n <= req.length; n++) out.push(grab(() => decodeRequest(req.subarray(0, n))))
  sweep(local.caseRequest(14, 0, null).bytes, [4], false)
  assert.equal(out.length, G.exec.mutationCount)
  assert.equal(sha(out.join("|")), G.exec.mutation, "one of " + out.length + " malformed inputs changed shape, message or value")
})
