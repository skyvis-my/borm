import test from 'node:test'
import assert from 'node:assert/strict'
import { selectSize, selectMixed } from './pools.mjs'

test('exclude slow and high-tail sizes before minimizing connections', () => {
  const best = selectSize([
    {size: 64, qps: 1000, p95_ms: 10},
    {size: 8, qps: 899, p95_ms: 1},
    {size: 16, qps: 950, p95_ms: 12},
    {size: 32, qps: 900, p95_ms: 11}
  ])
  assert.equal(best.size, 32)
})

test('mixed sizing protects the write-heavy mix even when reads dominate total throughput', () => {
  const sample = (size, reads, balanced) => ({
    size, mixes: [reads, balanced].map(qps => ({qps, p95_ms: 1}))
  })
  assert.equal(selectMixed([sample(8, 1000, 10), sample(16, 910, 100)]).size, 16)
})

test('mixed defaults respect the per-instance budget and reject unmeasured versions', async () => {
  const { mixedLimit } = await import('../../packages/runtime/adapters/mixed-pools.mjs')
  assert.equal(mixedLimit('bf_postgres', '17.12', 3), 3)
  assert.throws(() => mixedLimit('bf_postgres', '20.0', 32), RangeError)
  assert.throws(() => mixedLimit('mysql', '8.0.46', 0), RangeError)
})

test('one failed SQLite writer releases the queue without overlapping its successor', async () => {
  const { sqliteWriter } = await import('../../packages/runtime/adapters/mixed-pools.mjs')
  const enqueue = sqliteWriter()
  const events = []
  const first = enqueue(async () => {
    events.push('start')
    await Promise.resolve()
    events.push('rollback')
    throw Error('aborted')
  })
  const next = enqueue(() => events.push('commit'))
  await assert.rejects(first, /aborted/)
  await next
  assert.deepEqual(events, ['start', 'rollback', 'commit'])
})
