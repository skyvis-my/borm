// A small, local Blood frontend. Parse typed expressions directly to Wasm
// instructions. No JS source generation, imports, shared memory or host calls.
function compileBlood(source) {
  if (source.length > 8192) throw Error('Keep Blood programs under 8 KiB.');
  const tokens = [...source.matchAll(/\/\/[^\n]*|\s+|[a-zA-Z_]\w*|\d[\d_]*(?:i64)?|->|==|!=|<=|>=|&&|\|\||\+=|-=|\*=|./gu)]
    .filter(m => !/^\s|^\/\//.test(m[0]));
  let pos = 0;
  const peek = (n = 0) => tokens[pos + n]?.[0];
  function fail(message, at = pos) {
    const lines = source.slice(0, tokens[at]?.index ?? source.length).split('\n');
    throw Error('Line ' + lines.length + ', column ' + (lines.at(-1).length + 1) + ' · ' + message);
  }
  function take(s) {
    if (peek() !== s) return false;
    pos++;
    return true;
  }
  function expect(s) { if (!take(s)) fail('Expected “' + s + '”, found ' + (peek() ?? 'end of code') + '.'); }
  function name() {
    if (!peek() || !/^[a-zA-Z_]\w*$/.test(peek()) ||
        /^(pub|priv|fn|let|if|else|while|return|true|false|mut|for)$/.test(peek())) fail('Expected a name.');
    return tokens[pos++][0];
  }
  const INT = 0x7e, BOOL = 0x7f;
  function type() {
    if (take('i64')) return INT;
    if (take('bool')) return BOOL;
    fail('This editor supports i64 and bool.');
  }
  function check(actual, expected, at = pos) {
    if (actual !== expected) fail('Expected ' + (expected === INT ? 'i64' : 'bool') + '.', at);
  }

  // Unsigned lengths and indices, signed i64 constants (LEB128).
  function size(n) { return n < 128 ? [n] : [128 | (n & 127), ...size(n >>> 7)]; }
  function signed(n) {
    const low = Number(n & 127n);
    return n >= -64n && n < 64n ? [low] : [128 | low, ...signed(n >> 7n)];
  }
  const pack = bytes => [...size(bytes.length), ...bytes];
  const vector = items => [...size(items.length), ...items.flat()];
  const section = (id, items) => [id, ...pack(vector(items))];
  const functions = new Map(), signatures = [], bodies = [];
  let locals, scope, code, result, entry;
  const emit = (...bytes) => code.push(...bytes);
  function local(t) { return size(locals.push(t) - 1); }
  function bind(id, t) {
    if (scope.has(id)) fail('Duplicate binding “' + id + '”.');
    const index = local(t);
    scope.set(id, {index, t});
    return index;
  }
  function lookup(id) {
    if (!scope.has(id)) fail('Unknown binding “' + id + '”.', pos - 1);
    return scope.get(id);
  }
  const precedence = {'||':1,'&&':2,'==':3,'!=':3,'<':4,'>':4,'<=':4,'>=':4,'+':5,'-':5,'*':6,'/':6,'%':6};
  const opcodes = {'==':0x51,'!=':0x52,'<':0x53,'>':0x55,'<=':0x57,'>=':0x59,
    '+':0x7c,'-':0x7d,'*':0x7e,'/':0x7f,'%':0x81};
  function arithmetic(op) {
    if (op === '/' || op === '%') { emit(opcodes[op]); return; }
    // Trap on signed overflow. For multiplication verify the inverse,
    // skipping zero and handling the MIN / -1 division trap.
    const b = local(INT), a = local(INT), r = local(INT);
    emit(0x21,...b,0x22,...a,0x20,...b,opcodes[op],0x21,...r);
    if (op === '*') {
      emit(0x20,...b,0x50,0x04,BOOL,0x41,0,0x05,
        0x20,...r,0x20,...b,0x7f,0x20,...a,0x52,0x0b);
    } else {
      // (a ^ result) & ((op == '+' ? result : a) ^ b) has the sign bit set on overflow.
      emit(0x20,...a,0x20,...r,0x85,0x20,...(op === '+' ? r : a),0x20,...b,0x85,
        0x83,0x42,0,0x53);
    }
    emit(0x04,0x40,0x00,0x0b,0x20,...r);
  }
  function atom() {
    if (take('(')) { const t = expression(); expect(')'); return t; }
    if (take('!')) { check(atom(), BOOL); emit(0x45); return BOOL; }
    if (take('-')) { emit(0x42,0); check(atom(), INT); arithmetic('-'); return INT; }
    if (take('if')) {
      check(expression(), BOOL);
      emit(0x04,0x40);
      const marker = code.length - 1;
      const t = block(true);
      code[marker] = t;
      expect('else'); emit(0x05);
      check(peek() === 'if' ? atom() : block(true), t);
      emit(0x0b);
      return t;
    }
    if (peek() === 'true' || peek() === 'false') {
      emit(0x41, tokens[pos++][0] === 'true' ? 1 : 0);
      return BOOL;
    }
    if (/^\d/.test(peek())) {
      const value = BigInt(tokens[pos++][0].replace(/i64$/, '').replaceAll('_',''));
      if (value > 9223372036854775807n) fail('Literal exceeds i64.', pos-1);
      emit(0x42,...signed(value));
      return INT;
    }
    const id = name();
    if (take('(')) {
      const fn = functions.get(id);
      if (!fn) fail('Define helper “' + id + '” before calling it.', pos-2);
      fn.params.forEach((t,i) => { if (i) expect(','); check(expression(), t); });
      expect(')'); emit(0x10,...size(fn.index));
      return fn.result;
    }
    const v = lookup(id);
    emit(0x20,...v.index);
    return v.t;
  }
  function expression(min = 1) {
    let t = atom();
    while (Object.hasOwn(precedence, peek()) && precedence[peek()] >= min) {
      const at = pos, op = tokens[pos++][0], prec = precedence[op];
      if (prec <= 2) {
        check(t,BOOL,at);
        emit(0x04,BOOL);
        if (op === '||') emit(0x41,1,0x05);
        check(expression(prec+1), BOOL);
        if (op === '&&') emit(0x05,0x41,0);
        emit(0x0b);
      } else {
        if (prec !== 3) check(t,INT,at);
        check(expression(prec+1),t,at);
        if (prec > 4) arithmetic(op);
        else { emit(t === BOOL ? opcodes[op]-11 : opcodes[op]); t = BOOL; }
      }
    }
    return t;
  }
  function block(value) {
    expect('{');
    const previous = scope;
    scope = new Map(scope);
    let t;
    while (peek() && peek() !== '}') {
      if (take('let')) {
        const id = name(), declared = take(':') ? type() : null;
        expect('=');
        const actual = expression();
        if (declared) check(actual,declared);
        emit(0x21,...bind(id,actual));
      } else if (take('while')) {
        emit(0x02,0x40,0x03,0x40);
        check(expression(),BOOL);
        emit(0x45,0x0d,1);
        // Bound all loop iterations, including nested loops and helper calls.
        emit(0x23,0,0x45,0x04,0x40,0x00,0x0b);
        emit(0x23,0,0x41,1,0x6b,0x24,0);
        block(false);
        emit(0x0c,0,0x0b,0x0b);
      } else if (['=','+=','-=','*='].includes(peek(1))) {
        const v = lookup(name()), op = tokens[pos++][0];
        if (op !== '=') { check(v.t,INT); emit(0x20,...v.index); }
        check(expression(),v.t);
        if (op !== '=') arithmetic(op[0]);
        emit(0x21,...v.index);
      } else {
        if (!value) fail('Expected a binding or assignment inside while.');
        const returning = take('return');
        t = expression();
        if (returning) { check(t,result); emit(0x0f); }
        break;
      }
    }
    if (value && !t) fail('End the block with a result expression.');
    expect('}');
    scope = previous;
    return t;
  }
  while (peek()) {
    const exported = take('pub');
    if (!exported) expect('priv');
    expect('fn');
    const id = name();
    if (functions.has(id)) fail('Duplicate function “' + id + '”.');
    scope = new Map(); locals = []; code = [];
    expect('(');
    if (!take(')')) {
      do { const arg = name(); expect(':'); bind(arg,type()); } while (take(','));
      expect(')');
    }
    const params = locals.slice();
    expect('->'); result = type();
    const fn = {id, params, result, index:bodies.length};
    if (exported) {
      if (entry || params.length > 1 || (params.length && params[0] !== INT))
        fail('Use one pub fn with zero arguments or one i64 parameter. Mark helpers priv.');
      entry = fn;
    }
    check(block(true),result,pos-1);
    functions.set(id,fn);
    signatures.push([0x60,...vector(params),1,result]);
    const extra = locals.slice(params.length).map(t => [1,t]);
    bodies.push(pack([...vector(extra),...code,0x0b]));
  }
  if (!entry) fail('Add a pub fn returning i64 or bool.');
  const bytes = new Uint8Array([0,97,115,109,1,0,0,0,
    ...section(1,signatures), ...section(3,bodies.map((_,i)=>size(i))),
    ...section(6,[[0x7f,1,0x41,...signed(1000000n),0x0b]]),
    ...section(7,[[3,114,117,110,0,...size(entry.index)]]), ...section(10,bodies)]);
  return {bytes, name:entry.id, perRow:entry.params.length === 1, boolean:entry.result === BOOL};
}
if (typeof module !== 'undefined') module.exports = compileBlood;
