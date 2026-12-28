// Each run gets an isolated worker. The host can terminate non-terminating code.
importScripts('blood-compiler.js');

async function query(sql) {
  if (!/^select\b/i.test(sql)) throw Error('Start with SELECT. See Schema for the sample columns.');
  const input = new TextEncoder().encode(sql);
  if (input.length > 4096) throw Error('Keep the query under 4 KB.');
  const response = await fetch('query.wasm');
  if (!response.ok) throw Error('Could not load the Bloodflow database. Reload to retry.');
  const {instance} = await WebAssembly.instantiate(await response.arrayBuffer(), {});
  const ex = instance.exports;
  const ptr = ex.blood_alloc(input.length,16), out = ex.blood_alloc(65536,16);
  new Uint8Array(ex.memory.buffer,ptr,input.length).set(input);
  const n = ex.flow_query(ptr,input.length,out,65536);
  if (n < 0) throw Error(n === -3 ? 'Result exceeds 64 KB. Add a LIMIT.' :
    'Could not execute this query. Check the SQL syntax and column names in Schema.');
  return JSON.parse(new TextDecoder().decode(new Uint8Array(ex.memory.buffer,out,n)));
}

async function execute(source) {
  const program = compileBlood(source);
  const {instance} = await WebAssembly.instantiate(program.bytes, {});
  function call(...args) {
    const value = instance.exports.run(...args);
    return String(program.boolean ? Boolean(value) : value);
  }
  const bytes = program.bytes.length;
  if (!program.perRow) return {columns:[program.name+'()'],rows:[[call()]],bytes};
  const {rows} = await query('SELECT name, stars FROM projects ORDER BY stars DESC');
  return {columns:['name','stars',program.name+'(stars)'], bytes,
    rows:rows.map(([name,stars]) => [name, stars, call(BigInt(stars))])};
}

self.onmessage = async ({data:{source,blood}}) => {
  try {
    postMessage(await (blood ? execute(source) : query(source.trim())));
  } catch (error) {
    const message = error instanceof WebAssembly.RuntimeError ?
      'Execution stopped. Check for division by zero, i64 overflow or more than a million loop iterations.' :
      error instanceof RangeError ? 'Program too complex. Try fewer nested expressions.' : error.message;
    postMessage({error:message});
  }
};
