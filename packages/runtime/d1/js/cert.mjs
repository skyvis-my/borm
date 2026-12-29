// cert.mjs — one-shot engine certification against a disposable local workerd D1 binding.
//
// Builds throwaway `cert_*` tables, asks the engine what it actually did, and returns the
// measurements as a plain object. Rows that disagree with the contract in packages/runtime/d1/README.md throw
// with what was seen instead. The fixture is dropped on every path, pass or fail.

export async function certify(db) {
  const rnd = globalThis.crypto
  const sfx = (rnd?.randomUUID ? rnd.randomUUID() : Math.random().toString(36)).replace(/-/g, "").slice(0, 8)
  const A = `cert_a_${sfx}`
  const B = `cert_b_${sfx}`
  const m = { names: [A, B] }
  let calls = 0
  const q = async (sql, ...b) => { calls++; return (await db.prepare(sql).bind(...b).all()).results }
  const x = async (sql, ...b) => { calls++; await db.prepare(sql).bind(...b).run() }
  const val = async (sql, ...b) => { const [r] = await q(sql, ...b); return r ? r[Object.keys(r)[0]] : null }
  const fail = async (sql, ...b) => { try { await x(sql, ...b); return null } catch (e) { return String(e?.message ?? e).slice(0, 72) } }
  const need = (ok, what, got) => { if (!ok) throw new Error(`cert ${what}: ${JSON.stringify(got)}`) }
  try {
    await x(`CREATE TABLE ${A} (id INTEGER PRIMARY KEY, name TEXT NOT NULL, score REAL)`)
    await x(`CREATE UNIQUE INDEX ${A}_ux ON ${A} (name)`)
    await x(`CREATE TABLE ${B} (id INTEGER PRIMARY KEY, owner INTEGER REFERENCES ${A}(id), k TEXT)`)
    const cat = await q(`SELECT name, type, sql FROM sqlite_master WHERE substr(name, 1, 5) = 'cert_'`)
    m.catalog = { tables: cat.filter((r) => r.type === "table").length, indexes: cat.filter((r) => r.type === "index").length }
    m.ddl = {
      kept: cat.some((r) => r.name === A && String(r.sql).includes(A)),
      unique: cat.some((r) => r.type === "index" && String(r.sql).includes("UNIQUE")),
      fk: cat.some((r) => r.name === B && String(r.sql).includes("REFERENCES"))
    }
    need(m.catalog.tables === 2 && m.catalog.indexes === 1 && m.ddl.kept && m.ddl.unique && m.ddl.fk, "DDL/catalog", cat)

    try {
      m.sqlite = String(await val("SELECT sqlite_version() AS v"))
      need(/^\d+\.\d+\.\d+$/.test(m.sqlite), "sqlite_version", m.sqlite)
    } catch (err) {
      if (!String(err).includes("not authorized to use function: sqlite_version")) throw err
      m.sqlite = "restricted by workerd"
    }

    for (let i = 1; i <= 3; i++) {
      await x(`INSERT INTO ${A} (id, name, score) VALUES (?1, ?2, ?3)`, i, `n-${i}`, i + 0.5)
      await x(`INSERT INTO ${B} (id, owner, k) VALUES (?1, ?2, ?3)`, 10 + i, i, `j-${i}`)
    }
    const ob = (await q(`SELECT ?2 AS second, ?1 AS first`, 11, 22))[0]
    m.binds = { first: ob.first, second: ob.second }
    need(ob.first === 11 && ob.second === 22, "ordered binds", ob)

    const jr = await q(`SELECT a.name AS n, b.k AS k FROM ${A} a JOIN ${B} b ON b.owner = a.id WHERE a.score > ?1 ORDER BY a.id`, 1)
    m.join = { rows: jr.length, cols: Object.keys(jr[0] ?? {}), at: `${jr[0]?.n}/${jr[0]?.k}` }
    need(jr.length === 3 && m.join.at === "n-1/j-1", "eager join", jr)

    const cr = await q(`SELECT id FROM ${A} WHERE id < ?1 UNION ALL SELECT id FROM ${B} WHERE owner = ?2 ORDER BY id`, 3, 3)
    m.compound = cr.map(row => row.id)
    need(m.compound.join() === "1,2,13", "compound", cr)

    const before = (await q(`PRAGMA table_info(${A})`)).map((r) => r.name)
    await x(`ALTER TABLE ${A} ADD COLUMN note TEXT NOT NULL DEFAULT 'x'`)
    const after = (await q(`PRAGMA table_info(${A})`)).map((r) => r.name)
    m.diff = { added: after.filter((c) => !before.includes(c)), removed: before.filter((c) => !after.includes(c)), width: [before.length, after.length] }
    const carried = await val(`SELECT note FROM ${A} WHERE id = 1`)
    need(m.diff.added.join() === "note" && m.diff.removed.length === 0 && carried === "x", "ALTER migration", { diff: m.diff, carried })

    const missing = await fail(`SELECT * FROM ${A}_gone WHERE id = ?1`, 1)
    const dup = await fail(`INSERT INTO ${A} (id, name, score) VALUES (?1, ?2, ?3)`, 77, "n-1", 7)
    m.refused = { missing: missing ?? null, dup: dup ?? null }
    need(missing !== null && dup !== null && (await val(`SELECT count(*) FROM ${A}`)) === 3, "bad query refusal", m.refused)

    for (const t of [B, A]) await x(`DROP TABLE IF EXISTS ${t}`)
    m.left = await val(`SELECT count(*) FROM sqlite_master WHERE substr(name, 1, 5) = 'cert_'`)
    need(m.left === 0, "cleanup", m.left)
  } finally {
    for (const t of [B, A]) {
      try { await db.prepare(`DROP TABLE IF EXISTS ${t}`).run() } catch { }
    }
  }
  m.calls = calls
  return m
}
