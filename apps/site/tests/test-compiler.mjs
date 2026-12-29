import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import compile from '../assets/blood-compiler.js';
import examples from '../assets/examples.js';

function run(source) {
  const module = new WebAssembly.Module(compile(source).bytes);
  assert.deepEqual(WebAssembly.Module.imports(module), []);
  return new WebAssembly.Instance(module).exports.run;
}

// Compare the exact source served by the editor with the native compiler.
// Feed in boundary values beyond the four seeded rows.
const assertions = [];
for (const source of examples) {
  const {name, perRow, boolean} = compile(source);
  const fn = run(source);
  for (const arg of perRow ? [0n, 89n, 90n, 99n, 100n, 199n, 200n, 207n] : [null]) {
    const result = arg === null ? fn() : fn(arg);
    assertions.push('    assert ' + name + '(' + (arg ?? '') + ') == ' + (boolean ? !!result : result));
  }
}
const dir = mkdtempSync(join(tmpdir(), 'blood-play-'));
try {
  writeFileSync(join(dir, 'examples.blood'), examples.join('\n\n') +
    '\n\npub fn main() {\n' + assertions.join('\n') + '\n}\n');
  execFileSync('blood',['run','examples.blood'], {cwd:dir, stdio:'inherit'});
} finally { rmSync(dir, {recursive:true, force:true}); }

assert.equal(run(examples[0].replace('25', '50'))(142n), 192n);
assert.equal(run('pub fn calc() -> i64 { 2 + 3 * 7 - 9 % 4 }')(), 22n);
assert.equal(run('pub fn ok() -> bool { true || (1 / 0 == 2) }')(), 1);
assert.equal(run('pub fn equal() -> bool { false == !true }')(), 1);
assert.throws(() => compile('pub fn bad() -> i64 {\n    unknown\n}'), /Line 2, column 5/);
assert.throws(() => compile('pub fn bad() -> i64 { if true { 1 } else { false } }'), /Expected i64/);
assert.throws(() => compile('pub fn bad() -> i64 { 1 } trailing'), /Line 1/);
for (const expr of ['9223372036854775807 + 1','-9223372036854775807 - 2','4294967296 * 4294967296','6 / 0']) {
  assert.throws(run('pub fn trap() -> i64 { ' + expr + ' }'), WebAssembly.RuntimeError);
}
assert.throws(run('pub fn spin() -> i64 { let n = 0 while true { n += 1 } n }'), WebAssembly.RuntimeError);
console.log(assertions.length + ' native comparisons and compiler checks passed');
