/* Dependency-free highlighter for Blood, SQL, Shell and JSON code blocks.
   highlight(text, lang) -> escaped HTML using only the classes kw, str, num, comment, fn. */
const QUOTED = {
  dq: `"(?:\\\\.|[^"\\\\])*"`,
  sq: `'(?:''|\\\\.|[^'\\\\])*'`,
};
const words = (s) => s.trim().split(/\s+/).join("|");

const KW = {
  blood: words(`let pub priv fn struct enum impl use mod const static type return if else for while
    break continue match assert defer provide require import package with in as is try catch throw
    self true false nil some none ok err and or not mut async await spawn`),
  sql: words(`select from where insert into values update delete create table view drop alter add
    rename column index primary key foreign references unique constraint check default set cascade
    returning case when then else end exists not and or null is in like ilike between join left
    right inner outer full cross natural on group by order having limit offset asc desc distinct
    union all except intersect begin commit rollback transaction with as cast coalesce::`),
  shell: words(`if then else elif fi for while until do done case esac function in export local
    unset readonly return break continue shift set eval exec trap source echo printf cd exit read`),
  cmds: words(`git curl wget npm npx pnpm yarn bun node deno make cmake docker cargo go python
    python3 pip jq yq sed awk grep rg find ls cat cp mv rm mkdir touch chmod tar zip unzip gh
    sqlite3 wrangler vf vercel ssh scp rsync sudo brew open bf blood qoder qodercli`),
};

const PATTERNS = {
  blood: `(?<c>//[^\\n]*|/\\*[\\s\\S]*?\\*/)|(?<s>${QUOTED.dq}|${QUOTED.sq})|`
    + `(?<w>\\b(?:${KW.blood})\\b|@[A-Za-z_]\\w*)|(?<f>[A-Za-z_]\\w*(?=\\())|`
    + `(?<n>\\b0[xX][0-9A-Fa-f_]+\\b|\\b\\d[\\d_]*(?:\\.\\d+)?\\b)`,
  sql: `(?<c>--[^\\n]*|/\\*[\\s\\S]*?\\*/)|(?<s>${QUOTED.sq}|"[^"\\n]*")|`
    + `(?<w>\\b(?:${KW.sql})\\b)|(?<f>[A-Za-z_]\\w*(?=\\())|(?<n>\\b\\d+(?:\\.\\d+)?\\b)`,
  shell: `(?<c>#[^\\n]*)|(?<s>${QUOTED.sq}|"(?:\\\\.|[^"\\\\])*")|(?<w>\\b(?:${KW.shell})\\b)|`
    + `(?<f>\\b(?:${KW.cmds})\\b)|(?<n>\\b\\d+(?:\\.\\d+)?\\b)`,
  json: `(?<k>"(?:\\\\.|[^"\\\\])*"(?=\\s*:))|(?<s>${QUOTED.dq})|(?<w>\\b(?:true|false|null)\\b)|`
    + `(?<n>-?\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?)`,
};

const ALIAS = { blood: "blood", sql: "sql", shell: "shell", sh: "shell", bash: "shell",
  zsh: "shell", console: "shell", json: "json", jsonc: "json" };

const escape = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
  .replace(/"/g, "&quot;");

const classify = (m) => m.groups.c ? "comment" : m.groups.s ? "str" : m.groups.n ? "num"
  : m.groups.w ? "kw" : "fn";

function highlight(text, lang) {
  const src = String(text == null ? "" : text);
  const key = ALIAS[String(lang || "").toLowerCase()];
  if (!key) return escape(src);
  const re = new RegExp(PATTERNS[key], key === "sql" ? "gi" : "g");
  let out = "", at = 0;
  for (const m of src.matchAll(re)) {
    out += escape(src.slice(at, m.index));
    const cls = classify(m);
    out += `<span class="${cls}">${escape(m[0])}</span>`;
    at = m.index + m[0].length;
  }
  return out + escape(src.slice(at));
}

if (typeof module !== "undefined" && module.exports) module.exports = { highlight, escape };
