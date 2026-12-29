// bf_d1 host. The only file that touches D1.
//
// Division of labour, and why it is this way: a wasm module on a Worker cannot suspend, and
// Blood 0.0.25 compiles wasm32-unknown-unknown without asyncify, so `await` has to live in JS.
// Everything that does not need to wait lives in Blood: SQL scanning, placeholder validation,
// preflight, envelope encoding, positional decoding. This file does exactly three things --
// copy bytes into linear memory, call D1, copy bytes back.
//
// Wire format mirrors packages/runtime/d1/src/{codec,envelope,response}.blood: little-endian, u32 lengths,
// i64 as two's-complement bits, cells tagged 0..4 and addressed by (result, row, column).
//
// Cost of the byte-shaping is kept at one buffer per envelope. A 2000-row answer used to build
// three typed arrays per cell and copy them twice; it now lands directly in one growable buffer,
// which is also why `bytes()` hands back a view rather than a copy.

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

// One codec for the whole module. A TextEncoder per string measured larger than the encode.
const encoder = new TextEncoder()
const decoder = new TextDecoder()
const encode = (s) => encoder.encode(s)

class Writer {
  constructor(cap = 512) {
    this.buf = new Uint8Array(cap)
    this.dv = new DataView(this.buf.buffer)
    this.len = 0
  }
  room(n) {
    const need = this.len + n
    if (need <= this.buf.length) return
    let cap = this.buf.length || 16
    while (cap < need) cap *= 2
    const buf = new Uint8Array(cap)
    buf.set(this.buf.subarray(0, this.len))
    this.buf = buf
    this.dv = new DataView(buf.buffer)
  }
  byte(v) {
    this.room(1)
    this.buf[this.len++] = v & 0xff
  }
  u32(v) {
    this.room(4)
    this.dv.setUint32(this.len, v >>> 0, true)
    this.len += 4
  }
  i64(v) {
    this.room(8)
    this.dv.setBigInt64(this.len, BigInt(v), true)
    this.len += 8
  }
  f64(v) {
    this.room(8)
    this.dv.setFloat64(this.len, v, true)
    this.len += 8
  }
  span(bytes) {
    this.room(4 + bytes.length)
    this.dv.setUint32(this.len, bytes.length >>> 0, true)
    this.buf.set(bytes, this.len + 4)
    this.len += 4 + bytes.length
  }
  text(s) {
    // UTF-8 needs at most three bytes per UTF-16 code unit (a surrogate pair costs two units and
    // yields four bytes), so 3*len always fits and encodeInto can run once, into the envelope.
    this.room(4 + s.length * 3)
    const { written } = encoder.encodeInto(s, this.buf.subarray(this.len + 4))
    this.dv.setUint32(this.len, written >>> 0, true)
    this.len += 4 + written
  }
  // A JS array of numbers, widened to bytes in place. Element assignment applies the same ToUint8
  // conversion -- including the TypeError on a bigint -- that Uint8Array.from did.
  numberArray(a) {
    this.room(4 + a.length)
    const o = this.len + 4
    for (let i = 0; i < a.length; i++) this.buf[o + i] = a[i]
    this.dv.setUint32(this.len, a.length >>> 0, true)
    this.len += 4 + a.length
  }
  bytes() {
    return this.buf.subarray(0, this.len)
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
    // Only a non-Uint8 view needs normalising; re-wrapping a Uint8Array allocated a view per cell.
    const b = v instanceof Uint8Array ? v : ArrayBuffer.isView(v) ? new Uint8Array(v.buffer, v.byteOffset, v.byteLength) : new Uint8Array(v)
    w.byte(TAG.BLOB), w.span(b)
  } else if (Array.isArray(v)) {
    // Verified: this workerd build hands BLOB columns back as a plain Array of numbers.
    w.byte(TAG.BLOB), w.numberArray(v)
  } else {
    w.byte(TAG.TEXT), w.text(String(v))
  }
}

/// Reads a request envelope produced by bf_d1.encode_request.
export function decodeRequest(bytes) {
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  let p = 0
  const magic = dv.getUint32(0, true)
  if (magic !== REQ_MAGIC) throw new Error(`bf_d1 host: bad request magic 0x${magic.toString(16)}`)
  p = 4
  const version = bytes[p++]
  if (version !== WIRE_VERSION) throw new Error(`bf_d1 host: wire version ${version}`)
  const mode = bytes[p++]
  const stmtCount = dv.getUint32(p, true)
  p += 4
  const rowsReadLimit = dv.getUint32(p, true)
  p += 4
  const hasBookmark = bytes[p++] === 1
  let bookmark = null
  if (hasBookmark) {
    const n = dv.getUint32(p, true)
    p += 4
    bookmark = decoder.decode(bytes.subarray(p, p + n))
    p += n
  }
  const statements = new Array(stmtCount)
  for (let i = 0; i < stmtCount; i++) {
    const n = dv.getUint32(p, true)
    p += 4
    const sql = decoder.decode(bytes.subarray(p, p + n))
    p += n
    const returns = bytes[p++]
    const bindCount = dv.getUint32(p, true)
    p += 4
    const values = new Array(bindCount)
    for (let k = 0; k < bindCount; k++) {
      const tag = bytes[p++]
      if (tag === TAG.NULL) values[k] = null
      else if (tag === TAG.INT) (values[k] = Number(dv.getBigInt64(p, true))), (p += 8)
      else if (tag === TAG.REAL) (values[k] = dv.getFloat64(p, true)), (p += 8)
      else if (tag === TAG.TEXT) {
        const len = dv.getUint32(p, true)
        p += 4
        values[k] = decoder.decode(bytes.subarray(p, p + len))
        p += len
      } else if (tag === TAG.BLOB) {
        const len = dv.getUint32(p, true)
        p += 4
        // D1 wants an owned ArrayBuffer here, so this copy is the value, not the view.
        values[k] = bytes.subarray(p, p + len).slice().buffer
        p += len
      } else throw new Error(`bf_d1 host: unknown bind tag ${tag}`)
    }
    statements[i] = { sql, returns, values }
  }
  return { mode, rowsReadLimit, bookmark, statements, consumed: p, length: bytes.length }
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
    this._buffer = null
    this._view = null
  }

  /// A view over linear memory, rebuilt only when the heap grew and detached the old buffer.
  mem() {
    const buffer = this.ex.memory.buffer
    if (buffer !== this._buffer) {
      this._buffer = buffer
      this._view = new Uint8Array(buffer)
    }
    return this._view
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
  /// `a0` is the export's leading scalar argument, if it has one.
  sized(name, a0) {
    const ex = this.ex
    const need = a0 === undefined ? ex[name](0, 0) : ex[name](a0 | 0, 0, 0)
    if (need < 0) return { error: CodeName[-1 - need] ?? `code${-1 - need}`, need }
    if (need === 0) return { bytes: new Uint8Array(0) }
    const ptr = ex.blood_alloc(need, 16) >>> 0
    try {
      const written = a0 === undefined ? ex[name](ptr, need) : ex[name](a0 | 0, ptr, need)
      if (written < 0) return { error: CodeName[-1 - written] ?? `code${-1 - written}`, need: written }
      return { bytes: this.mem().slice(ptr, ptr + written) }
    } finally {
      ex.blood_free(ptr, need)
    }
  }

  caseCount() {
    return this.ex.bf_d1_case_count()
  }
  caseName(c) {
    return decoder.decode(this.sized("bf_d1_case_name", c).bytes ?? new Uint8Array(0))
  }
  expectsPreflight(c) {
    return this.ex.bf_d1_case_preflight_only(c) === 1
  }
  wireVersion() {
    return this.ex.bf_d1_wire_version()
  }

  /// Builds the request for a harness case. Returns { bytes } or { error } for a rejection.
  caseRequest(c, a0 = 0, bookmark = null) {
    const bm = bookmark ? encode(bookmark) : null
    return this.callWithSlice("bf_d1_case_request", [c, a0 | 0], bm)
  }
  rollbackRequest() {
    return this.sized("bf_d1_rollback_request")
  }
  rollbackVerify(respBytes) {
    return this.verifyWith(respBytes, "bf_d1_rollback_verify", [])
  }
  caseVerify(c, a0, respBytes) {
    return this.verifyWith(respBytes, "bf_d1_case_verify", [c, a0 | 0])
  }
  sqlRequest(sqlText, a0 = 0) {
    const ex = this.ex
    const sql = encode(sqlText)
    const ptr = sql.length > 0 ? ex.blood_alloc(sql.length, 16) >>> 0 : 0
    try {
      if (ptr) this.mem().set(sql, ptr)
      const call = (out, len) => ex.bf_d1_sql_request(ptr, sql.length, a0 | 0, out, len)
      const need = call(0, 0)
      if (need < 0) return { error: CodeName[-1 - need] }
      const p2 = ex.blood_alloc(need, 16) >>> 0
      try {
        const written = call(p2, need)
        return written < 0 ? { error: CodeName[-1 - written] } : { bytes: this.mem().slice(p2, p2 + written) }
      } finally {
        ex.blood_free(p2, need)
      }
    } finally {
      if (ptr) ex.blood_free(ptr, sql.length)
    }
  }

  /// Hands `slice` to an export as its (ptr, len) tail and reads the envelope it writes back.
  callWithSlice(name, head, slice) {
    const ex = this.ex
    const slen = slice?.length ?? 0
    let sptr = 0
    if (slen > 0) {
      sptr = ex.blood_alloc(slen, 16) >>> 0
      this.mem().set(slice, sptr)
    }
    try {
      const [a0, a1] = head
      const call = a1 === undefined ? (ptr, len) => ex[name](a0, sptr, slen, ptr, len) : (ptr, len) => ex[name](a0, a1, sptr, slen, ptr, len)
      const need = call(0, 0)
      if (need < 0) return { error: CodeName[-1 - need] ?? `code${-1 - need}` }
      if (need === 0) return { bytes: new Uint8Array(0) }
      const ptr = ex.blood_alloc(need, 16) >>> 0
      try {
        const written = call(ptr, need)
        if (written < 0) return { error: CodeName[-1 - written] ?? `code${-1 - written}` }
        return { bytes: this.mem().slice(ptr, ptr + written) }
      } finally {
        ex.blood_free(ptr, need)
      }
    } finally {
      if (sptr) ex.blood_free(sptr, slen)
    }
  }

  verifyWith(respBytes, name, head) {
    const ex = this.ex
    if (respBytes.length === 0) return ex[name](...head, 0, 0)
    const ptr = ex.blood_alloc(respBytes.length, 16) >>> 0
    try {
      this.mem().set(respBytes, ptr)
      return ex[name](...head, ptr, respBytes.length)
    } finally {
      ex.blood_free(ptr, respBytes.length)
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
  const width = names.length
  const rows = new Array(raw.length)
  for (let i = 0; i < raw.length; i++) {
    const row = raw[i]
    const out = new Array(width)
    for (let c = 0; c < width; c++) out[c] = row[names[c]]
    rows[i] = out
  }
  return { metaOnly: false, names: wantsNames, colNames: names, rows, meta: res?.meta ?? {} }
}

/// Runs one request envelope against a D1 binding. Returns the response envelope plus the
/// round-trip count, which is the number the performance contract is stated in.
export async function execute(db, requestBytes, hooks = {}) {
  const req = decodeRequest(requestBytes)
  const atomic = req.mode === MODE.ATOMIC
  const session = req.bookmark ? db.withSession(req.bookmark) : db.withSession()
  const prepared = new Array(req.statements.length)
  for (let i = 0; i < prepared.length; i++) {
    const st = req.statements[i]
    prepared[i] = session.prepare(st.sql).bind(...st.values)
  }
  const priorBookmark = req.bookmark
  const results = []
  let roundTrips = 0
  let failure = null
  try {
    if (atomic) {
      // One call, one implicit transaction: any failure rolls the whole batch back.
      const batch = await session.batch(prepared)
      roundTrips = 1
      for (let i = 0; i < batch.length; i++) results.push(project(req.statements[i], batch[i]))
    } else {
      // Verified: this binding's batch() takes one argument and has no noTransaction mode,
      // so independence can only be had as one await per statement. Reported, not hidden.
      for (let i = 0; i < prepared.length; i++) {
        try {
          results.push(project(req.statements[i], await prepared[i].all()))
        } catch (e) {
          results.push({ metaOnly: false, names: false, colNames: [], rows: [], meta: {}, failed: e })
          if (failure === null) failure = e
        }
        roundTrips++
      }
    }
  } catch (e) {
    const message = String(e?.message ?? e)
    hooks.onFailure?.(message)
    return rejectEnvelope(req, results, message, roundTrips, session, priorBookmark)
  }
  // One statement in an independent batch that failed on its own: the envelope says ok
  // because the batch as a whole completed, and the caller sees the per-result outcome.
  if (failure !== null) {
    return rejectEnvelope(req, results, String(failure?.message ?? failure), roundTrips, session, priorBookmark, true)
  }
  const bookmark = safeBookmark(session)
  return {
    bytes: encodeResponse({ results, ok: true, bookmark, priorBookmark }),
    roundTrips,
    request: req,
    bookmark
  }
}

function rejectEnvelope(req, results, message, roundTrips, session, priorBookmark, partial = false) {
  const bookmark = safeBookmark(session)
  const out = {
    bytes: encodeResponse({ results, ok: false, error: message, errCode: Code.HostRejected, bookmark, priorBookmark }),
    roundTrips: req.mode === MODE.ATOMIC ? 1 : Math.max(roundTrips, 1),
    request: req,
    bookmark,
    error: message
  }
  if (partial) out.partial = true
  return out
}

function safeBookmark(session) {
  try {
    return session.getBookmark()
  } catch {
    return null
  }
}
