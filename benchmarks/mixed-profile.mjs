// Combine repeated sweeps without weighting the faster run more heavily.
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { selectSize } from './pools.mjs'

const dirs = process.argv.slice(2)
if (!dirs.length) throw Error('supply one or more directories of mixed sweep reports')
const groups = new Map()
for (const dir of dirs) {
  for (const name of readdirSync(dir).filter(name => name.endsWith('.json'))) {
    const report = JSON.parse(readFileSync(join(dir, name)))
    if (name !== `${report.adapter}-${report.version}.json` || report.clients !== 128)
      throw Error(`unexpected report: ${name}`)
    if (!groups.has(name)) groups.set(name, [])
    groups.get(name).push(report)
  }
}
const profile = {}
for (const key of [...groups.keys()].sort()) {
  const runs = groups.get(key)
  const [first] = runs
  const candidates = first.candidates.map(({size}, i) => {
    const throughput = [], latency = []
    for (const run of runs) {
      for (const [j, percent] of [20, 50].entries()) {
        const c = run.candidates[i]
        const m = c.mixes[j]
        if (c.size !== size || m.writePercent !== percent || !m.samples.every(s => s.writes * 100 === percent * s.count))
          throw Error(`incompatible sweep: ${key}`)
        throughput.push(m.qps / Math.max(...run.candidates.map(x => x.mixes[j].qps)))
        latency.push(m.p95_ms / Math.min(...run.candidates.map(x => x.mixes[j].p95_ms)))
      }
    }
    return {size, qps: Math.min(...throughput), p95_ms: Math.max(...latency)}
  })
  ;(profile[first.adapter] ??= {})[first.version] = selectSize(candidates).size
}
console.log(JSON.stringify(profile, null, 2))
