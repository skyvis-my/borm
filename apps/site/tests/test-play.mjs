// Build the standalone module before running this test.
// blood build flow_play --emit cdylib --target wasm32-unknown-unknown -o build/query.wasm
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
const wasm = new WebAssembly.Module(readFileSync(process.argv[2] ?? 'build/query.wasm'));
assert.deepEqual(WebAssembly.Module.imports(wasm), []);
function query(sql, cap = 65536) {
  const ex = new WebAssembly.Instance(wasm).exports;
  const input = new TextEncoder().encode(sql);
  const ptr = ex.blood_alloc(input.length, 16);
  const out = ex.blood_alloc(cap, 16);
  new Uint8Array(ex.memory.buffer, ptr, input.length).set(input);
  const n = ex.flow_query(ptr, input.length, out, cap);
  if (n < 0) return n;
  return JSON.parse(new TextDecoder().decode(new Uint8Array(ex.memory.buffer, out, n)));
}
assert.deepEqual(query('SELECT name FROM projects ORDER BY stars DESC LIMIT 1'),
  { columns: ['name'], rows: [['Atlas']] });
assert.deepEqual(query('SELECT SUM(stars) AS total FROM projects').rows, [['523']]);
assert.deepEqual(query("SELECT '東京' AS city, NULL AS other FROM projects LIMIT 1").rows, [['東京', null]]);
assert.equal(query('SELECT name FRM projects'), -2);
assert.equal(query('SELECT * FROM projects', 5), -3);
console.log('Standalone Borm WASM query checks passed');
