// bf_d1 host. The only file that touches D1.
//
// Division of labour, and why it is this way: a wasm module on a Worker cannot suspend, and
// Blood 0.0.25 compiles wasm32-unknown-unknown without asyncify, so `await` has to live in JS.
// Everything that does not need to wait lives in Blood: SQL scanning, placeholder validation,
// preflight, envelope encoding, positional decoding. This file does exactly three things --
// copy bytes into linear memory, call D1, copy bytes back.
//
// Wire format mirrors d1/src/{codec,envelope,response}.blood: little-endian, u32 lengths,
// i64 as two's-complement bits, cells tagged 0..4 and addressed by (result, row, column).

export const REQ_MAGIC = 0x31524642 // "BFR1"
export const RESP_MAGIC = 0x31534642 // "BFS1"
export const WIRE_VERSION = 1

export const TAG = { NULL: 0, INT: 1, REAL: 2, TEXT: 3, BLOB: 4 }
export const RETURNS = { META: 0, ROWS: 1, ROWS_NAMED: 2 }
export const MODE = { ATOMIC: 0, INDEPENDENT: 1 }

// Must match bf_d1.Code.num.
export const Code = {
  Ok: 0,
  PreflightSql: 1,
  PreflightBindCount: 2,
  PreflightBindSize: 3,
  PreflightStatementCount: 4,
  PreflightRequestSize: 5,
  PreflightRowLimit: 6,
  EnvelopeBad: 7,
  HostRejected: 8,
  HostUnavailable: 9,
  DecodeTypeMismatch: 10,
  DecodeTruncated: 11,
  StaleBookmark: 12,
  PreflightBindValue: 13,
  RowLimitExceeded: 14
}
export const CodeName = Object.fromEntries(Object.entries(Code).map(([k, v]) => [v, k]))

const encode = (s) => new TextEncoder().encode(s)

class Writer {
  constructor() {
    this.parts = []
    this.len = 0
    this.dvScratch = new DataView(new ArrayBuffer(8))
  }
  byte(v) {
    this.parts.push(Uint8Array.of(v & 0xff))
    this.len += 1
  }
  u32(v) {
    const b = new Uint8Array(4)
    new DataView(b.buffer).setUint32(0, v >>> 0, true)
    this.parts.push(b)
    this.len += 4
  }
  i64(v) {
    this.dvScratch.setBigInt64(0, BigInt(v), true)
    const b = new Uint8Array(8)
    b.set(new Uint8Array(this.dvScratch.buffer, 0, 8))
    this.parts.push(b)
    this.len += 8
  }
  f64(v) {
    this.dvScratch.setFloat64(0, v, true)
    const b = new Uint8Array(8)
    b.set(new Uint8Array(this.dvScratch.buffer, 0, 8))
    this.parts.push(b)
    this.len += 8
  }
  span(bytes) {
    this.u32(bytes.length)
    this.parts.push(bytes)
    this.len += bytes.length
  }
  text(s) {
    this.span(encode(s))
  }
  bytes() {
    const out = new Uint8Array(this.len)
    let p = 0
    for (const part of this.parts) {
      out.set(part, p)
      p += part.length
    }
    return out
  }
}

function cellWriter(w, v) {
  if (v === null || v === undefined) {
    w.byte(TAG.NULL)
  } else if (typeof v === "number") {
    // D1 gives back a JS number for INTEGER and REAL alike, so the storage class has to be
    // recovered from the value. Integers stay integers; everything else crosses as f64 bits.
    if (Number.isInteger(v) && Math.abs(v) <= 2 ** 53 - 1) w.byte(TAG.INT), w.i64(v)
    else w.byte(TAG.REAL), w.f64(v)
  } else if (typeof v === "bigint") {
    w.byte(TAG.INT), w.i64(v)
  } else if (typeof v === "boolean") {
    w.byte(TAG.INT), w.i64(v ? 1 : 0)
  } else if (typeof v === "string") {
    w.byte(TAG.TEXT), w.text(v)
  } else if (ArrayBuffer.isView(v) || v instanceof ArrayBuffer) {
    const b = ArrayBuffer.isView(v) ? new Uint8Array(v.buffer, v.byteOffset, v.byteLength) : new Uint8Array(v)
    w.byte(TAG.BLOB), w.span(b)
  } else if (Array.isArray(v)) {
    // Verified: this workerd build hands BLOB columns back as a plain Array of numbers.
    w.byte(TAG.BLOB), w.span(Uint8Array.from(v))
  } else {
    w.byte(TAG.TEXT), w.text(String(v))
  }
}

/// Reads a request envelope produced by bf_d1.encode_request.
export function decodeRequest(bytes) {
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  let p = 0
  const u8 = () => bytes[p++]
  const u32 = () => {
    const v = dv.getUint32(p, true)
    p += 4
    return v
  }
  const i64 = () => {
    const v = Number(dv.getBigInt64(p, true))
    p += 8
    return v
  }
  const span = () => {
    const n = u32()
    const s = bytes.subarray(p, p + n)
    p += n
    return s
  }
  const magic = u32()
  if (magic !== REQ_MAGIC) throw new Error(`bf_d1 host: bad request magic 0x${magic.toString(16)}`)
  const version = u8()
  if (version !== WIRE_VERSION) throw new Error(`bf_d1 host: wire version ${version}`)
  const mode = u8()
  const stmtCount = u32()
  const rowsReadLimit = u32()
  const hasBookmark = u8() === 1
  const bookmark = hasBookmark ? new TextDecoder().decode(span()) : null
  const statements = []
  for (let i = 0; i < stmtCount; i++) {
    const sql = new TextDecoder().decode(span())
    const returns = u8()
    const bindCount = u32()
    const values = []
    for (let k = 0; k < bindCount; k++) {
      const tag = u8()
      if (tag === TAG.NULL) values.push(null)
      else if (tag === TAG.INT) values.push(i64())
      else if (tag === TAG.REAL) values.push(f64Bits(dv.getBigUint64(p, true))), p += 8
      else if (tag === TAG.TEXT) values.push(new TextDecoder().decode(span()))
      else if (tag === TAG.BLOB) values.push(Uint8Array.from(span()).buffer)
      else throw new Error(`bf_d1 host: unknown bind tag ${tag}`)
    }
    statements.push({ sql, returns, values })
  }
  return { mode, rowsReadLimit, bookmark, statements, consumed: p, length: bytes.length }
}

function f64Bits(bits) {
  const scratch = new DataView(new ArrayBuffer(8))
  scratch.setBigUint64(0, bits, true)
  return scratch.getFloat64(0, true)
}

/// Turns D1's answers into a response envelope bf_d1 can decode positionally.
export function encodeResponse({ results, ok = true, error = null, errCode = Code.Ok, bookmark = null, priorBookmark = null }) {
  const w = new Writer()
  w.u32(RESP_MAGIC)
  w.byte(WIRE_VERSION)
  w.byte(ok ? 0 : 1)
  w.u32(ok ? 0 : (errCode | 0))
  w.text(ok ? "" : String(error ?? ""))
  if (bookmark) w.byte(1), w.text(bookmark)
  else w.byte(0)
  if (priorBookmark) w.byte(1), w.text(priorBookmark)
  else w.byte(0)
  w.u32(results.length)
  for (const r of results) {
    const meta = r.meta ?? {}
    w.byte(r.metaOnly ? 0 : 1)
    w.byte(r.names ? 1 : 0)
    w.i64(BigInt(meta.changes ?? 0))
    w.i64(BigInt(meta.last_row_id ?? 0))
    w.i64(BigInt(meta.rows_read ?? 0))
    w.i64(BigInt(meta.rows_written ?? 0))
    w.u32(r.colNames.length)
    w.u32(r.rows.length)
    if (r.names) for (const n of r.colNames) w.text(n)
    for (const row of r.rows) for (const v of row) cellWriter(w, v)
  }
  return w.bytes()
}

export class BfD1 {
  constructor(instance, importedCount) {
    this.ex = instance.exports
    this.importedCount = importedCount
    this.mem = () => new Uint8Array(this.ex.memory.buffer)
  }

  /// Takes either a compiled `WebAssembly.Module` (what a Worker gets from importing a
  /// `.wasm` file) or the raw bytes (what node has to compile itself). workerd refuses
  /// `WebAssembly.compile` outright -- "Wasm code generation disallowed by embedder" -- so
  /// the bundled-module form is not a convenience, it is the only form a Worker can use.
  static async load(moduleOrBytes) {
    const module = moduleOrBytes instanceof WebAssembly.Module ? moduleOrBytes : await WebAssembly.compile(moduleOrBytes)
    // The module must import nothing: a Worker cannot supply host functions to a Blood
    // cdylib, and an unresolved import would only show up at instantiate time.
    const imports = WebAssembly.Module.imports(module)
    if (imports.length !== 0) throw new Error(`bf_d1: module imports ${imports.length} functions, expected 0`)
    // The two-result form only applies to the buffering API; given a Module, instantiate
    // resolves to the instance itself.
    const instance = await WebAssembly.instantiate(module, {})
    return new BfD1(instance, imports.length)
  }

  /// Two-pass convention: ask for the size with an empty view, allocate exactly, redo.
  sized(name, args) {
    const call = (ptr, len) => this.ex[name](...args.slice(0, -2), ptr, len)
    const need = call(0, 0)
    if (need < 0) return { error: CodeName[-1 - need] ?? `code${-1 - need}`, need }
    if (need === 0) return { bytes: new Uint8Array(0) }
    const ptr = this.ex.blood_alloc(need, 16) >>> 0
    try {
      const written = call(ptr, need)
      if (written < 0) return { error: CodeName[-1 - written] ?? `code${-1 - written}`, need: written }
      return { bytes: this.mem().slice(ptr, ptr + written) }
    } finally {
      this.ex.blood_free(ptr, need)
    }
  }

  caseCount() {
    return this.ex.bf_d1_case_count()
  }
  caseName(c) {
    return new TextDecoder().decode(this.sized("bf_d1_case_name", [c, 0, 0]).bytes ?? new Uint8Array())
  }
  expectsPreflight(c) {
    return this.ex.bf_d1_case_preflight_only(c) === 1
  }
  wireVersion() {
    return this.ex.bf_d1_wire_version()
  }

  /// Builds the request for a harness case. Returns { bytes } or { error } for a rejection.
  caseRequest(c, a0 = 0, bookmark = null) {
    const bm = bookmark ? encode(bookmark) : new Uint8Array(0)
    return this.callWithSlice(bm, (ptr, len) => ["bf_d1_case_request", [c, a0 | 0, ptr, len]])
  }
  rollbackRequest() {
    return this.sized("bf_d1_rollback_request", [0, 0])
  }
  rollbackVerify(respBytes) {
    return this.verifyWith(respBytes, "bf_d1_rollback_verify", [])
  }
  caseVerify(c, a0, respBytes) {
    return this.verifyWith(respBytes, "bf_d1_case_verify", [c, a0 | 0])
  }
  sqlRequest(sqlText, a0 = 0) {
    const sql = encode(sqlText)
    const ptr = this.ex.blood_alloc(sql.length, 16) >>> 0
    try {
      this.mem().set(sql, ptr)
      const call = (o, n) => this.ex.bf_d1_sql_request(ptr, sql.length, a0 | 0, o, n)
      const need = call(0, 0)
      if (need < 0) return { error: CodeName[-1 - need] }
      const p2 = this.ex.blood_alloc(need, 16) >>> 0
      try {
        const written = call(p2, need)
        return written < 0 ? { error: CodeName[-1 - written] } : { bytes: this.mem().slice(p2, p2 + written) }
      } finally {
        this.ex.blood_free(p2, need)
      }
    } finally {
      this.ex.blood_free(ptr, sql.length)
    }
  }

  callWithSlice(slice, makeCall) {
    let sptr = 0
    if (slice.length > 0) {
      sptr = this.ex.blood_alloc(slice.length, 16) >>> 0
      this.mem().set(slice, sptr)
    }
    try {
      const [name, head] = makeCall(sptr, slice.length)
      const call = (ptr, len) => this.ex[name](...head, ptr, len)
      const need = call(0, 0)
      if (need < 0) return { error: CodeName[-1 - need] ?? `code${-1 - need}` }
      if (need === 0) return { bytes: new Uint8Array(0) }
      const ptr = this.ex.blood_alloc(need, 16) >>> 0
      try {
        const written = call(ptr, need)
        if (written < 0) return { error: CodeName[-1 - written] ?? `code${-1 - written}` }
        return { bytes: this.mem().slice(ptr, ptr + written) }
      } finally {
        this.ex.blood_free(ptr, need)
      }
    } finally {
      if (sptr) this.ex.blood_free(sptr, slice.length)
    }
  }

  verifyWith(respBytes, name, head) {
    if (respBytes.length === 0) return this.ex[name](...head, 0, 0)
    const ptr = this.ex.blood_alloc(respBytes.length, 16) >>> 0
    try {
      this.mem().set(respBytes, ptr)
      return this.ex[name](...head, ptr, respBytes.length)
    } finally {
      this.ex.blood_free(ptr, respBytes.length)
    }
  }
}

/// Projects a D1Result into positional rows, honouring the request's `Returns`.
function project(st, res) {
  const raw = res?.results ?? []
  if (st.returns === RETURNS.META) {
    return { metaOnly: true, names: false, colNames: [], rows: [], meta: res?.meta ?? {} }
  }
  const names = raw.length > 0 ? Object.keys(raw[0]) : []
  const wantsNames = st.returns === RETURNS.ROWS_NAMED
  return {
    metaOnly: false,
    names: wantsNames,
    colNames: names,
    rows: raw.map((row) => names.map((n) => row[n])),
    meta: res?.meta ?? {}
  }
}

/// Runs one request envelope against a D1 binding. Returns the response envelope plus the
/// round-trip count, which is the number the performance contract is stated in.
export async function execute(db, requestBytes, hooks = {}) {
  const req = decodeRequest(requestBytes)
  const session = req.bookmark ? db.withSession(req.bookmark) : db.withSession()
  const prepared = req.statements.map((st) => session.prepare(st.sql).bind(...st.values))
  const priorBookmark = req.bookmark
  const results = []
  let roundTrips = 0
  const failed = (message, extra) => ({
    bytes: encodeResponse({
      results,
      ok: false,
      error: message,
      errCode: Code.HostRejected,
      bookmark: safeBookmark(session),
      priorBookmark
    }),
    roundTrips: req.mode === MODE.ATOMIC ? 1 : Math.max(roundTrips, 1),
    request: req,
    bookmark: safeBookmark(session),
    error: message,
    ...extra
  })
  try {
    if (req.mode === MODE.ATOMIC) {
      // One call, one implicit transaction: any failure rolls the whole batch back.
      const batch = await session.batch(prepared)
      roundTrips = 1
      batch.forEach((res, i) => results.push(project(req.statements[i], res)))
    } else {
      // Verified: this binding's batch() takes one argument and has no noTransaction mode,
      // so independence can only be had as one await per statement. Reported, not hidden.
      for (let i = 0; i < prepared.length; i++) {
        try {
          results.push(project(req.statements[i], await prepared[i].all()))
        } catch (e) {
          results.push({ metaOnly: false, names: false, colNames: [], rows: [], meta: {}, failed: e })
        }
        roundTrips++
      }
    }
  } catch (e) {
    const message = String(e?.message ?? e)
    hooks.onFailure?.(message)
    return failed(message)
  }
  // One statement in an independent batch that failed on its own: the envelope says ok
  // because the batch as a whole completed, and the caller sees the per-result outcome.
  const anyFailed = results.some((r) => r.failed)
  if (anyFailed) {
    const first = results.find((r) => r.failed)
    return failed(String(first.failed?.message ?? first.failed), { partial: true })
  }
  return {
    bytes: encodeResponse({
      results,
      ok: true,
      bookmark: safeBookmark(session),
      priorBookmark
    }),
    roundTrips,
    request: req,
    bookmark: safeBookmark(session)
  }
}

function safeBookmark(session) {
  try {
    return session.getBookmark()
  } catch {
    return null
  }
}
