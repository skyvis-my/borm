import test from 'node:test'
import assert from 'node:assert/strict'
import { selectSize } from './pools.mjs'

test('exclude slow and high-tail sizes before minimizing connections', () => {
  const best = selectSize([
    {size: 64, qps: 1000, p95_ms: 10},
    {size: 8, qps: 899, p95_ms: 1},
    {size: 16, qps: 950, p95_ms: 12},
    {size: 32, qps: 900, p95_ms: 11}
  ])
  assert.equal(best.size, 32)
})
