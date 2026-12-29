// Closed-loop load. Each completion admits one new request to the FIFO.
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { readFileSync, writeFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'

const clients = 128
const mixed = process.env.BF_MIXED === "1"
const sizes = [1, 2, 4, 8, 16, 32, 48, 64, 80]
const median = xs => [...xs].sort((a,b) => a-b)[Math.floor(xs.length / 2)]

// Prefer the smallest pool close to peak throughput and the best tail in that group.
export function selectSize(candidates) {
  const peak = Math.max(...candidates.map(c=>c.qps))
  const fast = candidates.filter(c=>c.qps >= peak * .90)
  const tail = Math.min(...fast.map(c=>c.p95_ms))
  return fast.toSorted((a,b) => a.size-b.size).find(c=>c.p95_ms <= tail * 1.15)
}

// Protect the slower relative workload, then prefer fewer slots among near ties.
export function selectMixed(candidates) {
  const peak = [0,1].map(i => Math.max(...candidates.map(c => c.mixes[i].qps)))
  const tail = [0,1].map(i => Math.min(...candidates.map(c => c.mixes[i].p95_ms)))
  return selectSize(candidates.map(c => ({
    size: c.size,
    qps: Math.min(...c.mixes.map((m,i) => m.qps / peak[i])),
    p95_ms: Math.max(...c.mixes.map((m,i) => m.p95_ms / tail[i]))
  })))
}

async function trial(slots, count, every = 0) {
  const start = performance.now()
  const arrivals = Array(clients).fill(start)
  const latency = []
  let next = 0
  await Promise.all(slots.map(async run => {
    while (next < count) {
      const queued = arrivals[next++]
      await run(every > 0 && next % every === 0)
      const now = performance.now()
      latency.push(now - queued)
      arrivals.push(now)
    }
  }))
  const ms = performance.now() - start
  if (latency.length !== count) throw Error('incomplete trial')
  latency.sort((a,b) => a-b)
  return {count, writes: every ? Math.floor(count / every) : 0, qps: Math.round(count * 1000 / ms), p95_ms: +latency[Math.ceil(.95 * count)-1].toFixed(3)}
}

export async function sweep(adapter, version, open, count = 4096) {
  const fileWrites = mixed && adapter === "sqlite"
  if (mixed) count = fileWrites ? 200 : 1000
  async function measure(size, requests) {
    const slots = []
    try {
      // Bound startup bursts independently of the measured concurrency.
      while (slots.length < size) {
        const batch = await Promise.allSettled(Array.from({length: Math.min(8, size - slots.length)}, () => open()))
        for (const result of batch) if (result.status === 'fulfilled') slots.push(result.value)
        const failure = batch.find(result => result.status === 'rejected')
        if (failure) throw failure.reason
      }
      // SQLite permits one writer. Include the wait for it in request latency.
      if (fileWrites) {
        const { sqliteWriter } = await import('../../packages/runtime/adapters/mixed-pools.mjs')
        const writeOne = sqliteWriter()
        for (const [i, run] of slots.entries()) {
          const gated = write => {
            if (!write) return run(false)
            return writeOne(() => run(true))
          }
          gated.close = run.close
          slots[i] = gated
        }
      }
      await Promise.all(slots.map(run => run()))
      await trial(slots, 512)
      if (mixed) {
        const mixes = []
        for (const every of [5, 2]) {
          const samples = []
          for (let r = 0; r < 3; r++) samples.push(await trial(slots, requests, every))
          mixes.push({writePercent: 100/every, qps: median(samples.map(s=>s.qps)), p95_ms: median(samples.map(s=>s.p95_ms)), samples})
        }
        return {size, mixes}
      }
      const samples = []
      for (let r = 0; r < 3; r++) samples.push(await trial(slots, requests))
      return {size, qps: median(samples.map(s=>s.qps)), p95_ms: median(samples.map(s=>s.p95_ms)), samples}
    } finally {
      await Promise.all(slots.map(run => run.close?.()))
    }
  }
  if (process.env.BF_POOL_PROFILE) {
    const profile = JSON.parse(readFileSync(process.env.BF_POOL_PROFILE, 'utf8'))
    const size = profile[adapter]?.[version]
    if (!sizes.includes(size)) throw Error(`no tested size for ${adapter} ${version}`)
    const validation = await measure(size, count * 4)
    console.log(adapter, version, 'replay', size, JSON.stringify(validation.mixes?.map(m=>[m.qps,m.p95_ms]) ?? [validation.qps, validation.p95_ms]))
    return
  }
  const candidates = []
  for (const size of fileWrites ? [1] : sizes) candidates.push(await measure(size, count))
  const best = mixed ? selectMixed(candidates) : selectSize(candidates)
  const validation = await measure(best.size, count * 4)
  const report = {adapter, version, clients, candidates, selected: best.size, validation}
  writeFileSync(`build/${mixed ? 'mixed' : 'pools'}/${adapter}-${version}.json`, JSON.stringify(report,null,2)+'\n')
  console.log(adapter, version, 'slots', best.size, 'validation', JSON.stringify(validation.mixes?.map(m=>[m.qps,m.p95_ms]) ?? [validation.qps, validation.p95_ms]))
}

// Only one command can be outstanding on a slot. Acknowledgement follows result validation.
async function worker(command, args, adapter) {
  const child = spawn(command, args, {
    env: {...process.env, BF_LOAD_ARM: adapter}, stdio: ['pipe','pipe','inherit']
  })
  const closed = once(child, 'close')
  const stream = child.stdout[Symbol.asyncIterator]()
  async function receive(expected) {
    const {value, done} = await stream.next()
    if (done || value.toString() !== expected) throw Error(`${adapter}: worker failed`)
  }
  const run = async write => {
    child.stdin.write(write ? 'W' : 'Q')
    await receive(write ? 'W' : 'K')
  }
  run.close = async () => {
    child.stdin.end()
    const [code] = await closed
    if (code !== 0) throw Error(`${adapter}: exit ${code}`)
  }
  try { await receive('R') } catch (e) { child.kill(); throw e }
  return run
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [, , db, version, ...subset] = process.argv
  const pg = ['pg_raw','pg_raw_typed','sql_pg_text','sql_pg_prepared','bf_postgres']
  const arms = db === 'pg' ? pg : [db]
  if (subset.some(a => !arms.includes(a))) throw Error('unknown load adapter')
  for (const arm of subset.length ? subset : arms) {
    await sweep(arm, version, () => db === 'pg'
      ? worker('build/bf-bench', ['load-worker'], arm)
      : worker(`build/${db}-load`, [], arm), subset.length ? 16384 : 4096)
  }
}
