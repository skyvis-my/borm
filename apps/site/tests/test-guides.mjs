// Run after make site. Check which guide the first paint shows, with scripts off and on.
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';

const out = process.argv[2] ?? 'build/site';
const page = readFileSync(out + '/guides.html', 'utf8');
const css = readFileSync(out + '/assets/docs.css', 'utf8');
const js = readFileSync(out + '/assets/docs.js', 'utf8');

assert.doesNotMatch(page, /id="(?:playground|demo)"|href="#playground"/,
  'the published guides have no playground or navigation link');
for (const asset of ['query.wasm', 'assets/query.js', 'assets/blood-compiler.js', 'assets/examples.js']) {
  assert.ok(!existsSync(out + '/' + asset), asset + ' is excluded from the published site');
}

const main = page.slice(page.indexOf('<main id="content"'), page.indexOf('</main>'));
const marks = [...main.matchAll(/<article([^>]*)>/g)];
const articles = marks.map((m, i) => ({
  id: /id=['"]([^'"]+)['"]/.exec(m[1])[1],
  attrs: m[1],
  start: m.index,
  end: marks[i + 1] ? marks[i + 1].index : main.length,
}));
for (const a of articles) {
  a.anchors = [...main.slice(a.start, a.end).matchAll(/\bid=['"]([^'"]+)['"]/g)]
    .map(m => m[1]).filter(id => id !== a.id);
}

assert.ok(articles.length > 30, 'the built page holds the tutorials and the package references');
assert.equal(new Set(articles.map(a => a.id)).size, articles.length, 'guide anchors are unique');
assert.equal(articles[0].id, 'docs-quickstart', 'the first article is the scripts-off default');
assert.ok(articles.some(a => a.attrs.includes('reference')), 'the references reached the page');
for (const a of articles) {
  assert.ok(!/\bhidden\b/.test(a.attrs), a.id + ' stays reachable without scripts');
  for (const h of a.anchors) assert.ok(h.startsWith(a.id + '--'), h + ' belongs to ' + a.id);
}
const nav = page.slice(page.indexOf('<nav id="sidebar"'), page.indexOf('</nav>'));
assert.deepEqual([...nav.matchAll(/href=['"]#(docs-[\w-]+)['"]/g)].map(m => m[1]), articles.map(a => a.id),
  'the sidebar pairs one link with each article, in order');

function braceBlock(source, at) {
  let depth = 0;
  const open = source.indexOf('{', at);
  for (let i = open; i < source.length; i++) {
    if (source[i] === '{') depth++;
    else if (source[i] === '}' && --depth === 0) return source.slice(open + 1, i);
  }
  throw new Error('unbalanced CSS before ' + source.slice(at, at + 48));
}
function topLevel(value, split = ',') {
  const parts = [];
  let depth = 0, from = 0;
  for (const [i, c] of [...value].entries()) {
    if (c === '(') depth++;
    if (c === ')') depth--;
    if (c === split && !depth) { parts.push(value.slice(from, i)); from = i + 1; }
  }
  return [...parts, value.slice(from)].map(p => p.trim()).filter(Boolean);
}
// Descendant combinators, ignoring the spaces inside functional pseudo-classes.
function chain(value) {
  let depth = 0, end = -1;
  const parts = [];
  for (const [i, c] of [...value].entries()) {
    if (c === '(') depth++;
    if (c === ')') depth--;
    if (depth || !/\s/.test(c)) continue;
    if (i > end) parts.push(value.slice(end + 1, i));
    end = i;
  }
  if (value.length > end + 1) parts.push(value.slice(end + 1));
  return parts;
}

const gate = '@supports selector(:has(*))';
assert.ok(css.includes(gate), 'the scripts-off rules wait for engines with :has support');
const rules = [...braceBlock(css, css.indexOf(gate)).matchAll(/([^{}]+)\{([^{}]*)\}/g)].flatMap(m => {
  const display = m[2].trim().replace(/^display:/, '').trim();
  return display ? [{selectors: topLevel(m[1]), display}] : [];
});
assert.ok(rules.length > 2, 'the scripts-off block both hides the guides and picks one');
for (const rule of rules) assert.match(rule.display, /^block$|^none$/);
const hides = rules.filter(r => r.display === 'none').length;
assert.ok(hides && rules.every((r, i) => (r.display === 'none') === (i < hides)),
  'the scripts-off rules hide the guides before they show one');

const compounds = {
  'html:not(.js)': s => !s.js,
  'main': () => true,
  'main:not(:has(article:target)):not(:has(article :target))': s => !s.article && !s.nested,
  'article': () => true,
  'article:target': (s, a) => a.id === s.target,
  'article:has(:target)': (s, a) => a.anchors.includes(s.target),
  'article:first-of-type': (s, a) => a === articles[0],
};
function visible(hash) {
  const state = {js: false, target: hash,
    article: articles.some(a => a.id === hash), nested: articles.some(a => a.anchors.includes(hash))};
  const shown = new Set();
  for (const rule of rules) for (const selectors of rule.selectors) {
    const parts = chain(selectors);
    for (const p of parts) assert.ok(p in compounds, 'the guide styles need a test for ' + selectors);
    const tests = parts.map(p => compounds[p]);
    const article = tests.pop();
    if (!tests.every(test => test(state))) continue;
    articles.forEach((a, i) => {
      if (article(state, a)) rule.display === 'none' ? shown.delete(i) : shown.add(i);
    });
  }
  return [...shown];
}

const cases = [['', 0], ['top', 0], ['content', 0], ['category', 0], ['playground', 0], ['missing-guide', 0],
  ...articles.flatMap((a, i) => [[a.id, i], ...a.anchors.map(h => [h, i])])];
for (const [hash, want] of cases) {
  assert.deepEqual(visible(hash), [want],
    'scripts off shows ' + articles[want].id + ' for ' + (hash ? '#' + hash : 'a bare link'));
}
// docs.js keeps the article whose id is the fragment before the first "--", else the first one.
const scriptsOn = hash => Math.max(0, articles.findIndex(a => a.id === hash.split('--')[0]));
for (const [hash, want] of cases) {
  assert.equal(scriptsOn(hash), want, '#' + hash + ' opens the same guide with scripts on and off');
}
const show = js.slice(js.indexOf('function show()'), js.indexOf("addEventListener('hashchange',show)"));
assert.ok(/documentElement\.classList\.add\('js'\)/.test(show) && show.includes('pages.forEach(a=>a.hidden=a!==p)'),
  'the first show() pass both marks the shell and hides the other guides');

console.log(articles.length + ' guides resolve to one article with scripts on and off');
