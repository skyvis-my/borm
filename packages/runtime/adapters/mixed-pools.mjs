import defaults from './mixed-pools.json' with { type: 'json' }

// Supply the share remaining for this instance after reserving other connections.
// D1 budgets count simultaneous requests, not database connections.
export function mixedLimit(adapter, version, budget) {
  if (!Number.isSafeInteger(budget) || budget < 1) throw RangeError('positive per-instance budget required')
  const limit = Object.hasOwn(defaults, adapter) && defaults[adapter][version]
  if (!Number.isSafeInteger(limit)) throw RangeError('unmeasured adapter or version')
  return Math.min(limit, budget)
}

// Share one queue across all handles to a given SQLite file in this process.
// A rejected transaction must not prevent the next writer from running.
export function sqliteWriter() {
  let tail = Promise.resolve()
  return operation => {
    const result = tail.then(operation)
    tail = result.catch(() => {})
    return result
  }
}
