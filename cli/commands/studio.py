"""`bloodflow studio` - local schema browser and query inspector.

Stdlib `http.server` on loopback, no build step, no CDN. Read-only by default:
statements must be a single SELECT/WITH/EXPLAIN/PRAGMA and the SQLite connection
is opened in `mode=ro` unless --allow-write is passed.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import history
from .. import results as results_module
from .. import schema as schema_module
from .. import sqltext
from ..errors import CliError
from ..text import format_ms, table
from . import common

NAME = "studio"
HELP = "Serve a local Studio for schema browsing and query inspection"
DESCRIPTION = (
    "Local only (127.0.0.1 by default). Reads the project schema for the browser view and\n"
    "runs single statements against the configured database through the same read-only\n"
    "policy as the CLI. --print lists the schema and --query runs one statement without\n"
    "starting a server, so CI and tests can exercise it headlessly."
)
MAX_LIMIT = 500
DEFAULT_LIMIT = 50
LOOPBACK = ("127.0.0.1", "::1", "localhost")


def add_arguments(parser) -> None:
    common.add_db(parser)
    common.add_schema(parser)
    common.add_directory(parser)
    parser.add_argument("--host", default=None, help="bind address (default: config studio.host or 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="bind port (default: config studio.port or 4929, 0 = random)")
    parser.add_argument("--print", dest="print_only", action="store_true", help="print the schema and exit")
    parser.add_argument("--query", default=None, metavar="SQL", help="run one statement and exit")
    parser.add_argument("-f", "--file", default=None, metavar="FILE", help="read the statement from FILE")
    parser.add_argument("--explain", action="store_true", help="with --query: also return the statement plan")
    parser.add_argument("--allow-write", action="store_true", help="permit statements that modify data or schema")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="rows per query (max %d)" % MAX_LIMIT)
    parser.add_argument("--json-lines", action="store_true", help="with --query: emit JSON rows")


class Studio:
    """Request handling, kept out of the HTTP layer so tests can call it directly."""

    def __init__(self, ctx, args, database=None, schema_document=None):
        self.ctx = ctx
        self.args = args
        self.database = database
        self.schema = schema_document
        self.lock = threading.Lock()
        self.read_only = not args.allow_write
        self.limit = max(1, min(int(args.limit or DEFAULT_LIMIT), MAX_LIMIT))

    def health(self) -> dict:
        return {
            "ok": True,
            "project": self.ctx.config.project_name or Path(self.ctx.root).name,
            "dialect": self.schema.get("dialect") if self.schema else self.ctx.config.dialect,
            "tables": len(self.schema.get("tables", [])) if self.schema else 0,
            "connection": self.database.describe() if self.database else None,
            "readOnly": self.read_only,
            "directory": str(common.meta_dir(self.ctx, self.args)) if self.ctx.config.exists else None,
        }

    def schema_payload(self) -> dict:
        return {
            "ok": True,
            "schema": self.schema,
            "summary": schema_module.summarize(self.schema) if self.schema else None,
            "config": self.ctx.config.to_dict() if self.ctx.config.exists else None,
        }

    def migrations_payload(self) -> dict:
        directory = common.migration_dir(self.ctx, self.args)
        meta = common.meta_dir(self.ctx, self.args)
        migrations = sqltext.read_sql_files(directory)
        states = {}
        orphans = []
        if self.database is not None:
            try:
                status = results_module.normalize_status(
                    self.ctx.siblings.migrate.status(self.database.conn, str(directory)), "migrate.status()")
                rows, orphans = results_module.merge_states(migrations, status)
                states = {row["name"]: row["state"] for row in rows}
            except Exception as exc:  # noqa: BLE001 - browsing must not depend on migrate
                self.ctx.debug("migration history unavailable: %s" % exc)
        return {
            "ok": True,
            "directory": str(directory),
            "migrations": [
                {
                    "name": migration["name"],
                    "checksum": migration["checksum"][:12],
                    "bytes": migration["bytes"],
                    "statements": len(migration["statements"]),
                    "state": states.get(migration["name"], "unknown"),
                }
                for migration in migrations
            ],
            "orphans": orphans,
            "journal": history.reconcile(directory, meta),
        }

    def table_payload(self, name: str, limit: int = None) -> dict:
        entry = schema_module.table_map(self.schema or {}).get(name)
        if not entry:
            return {"ok": False, "error": "unknown table %r" % name, "status": 404}
        payload = {"ok": True, "table": entry, "rowCount": None, "rows": None, "error": None}
        if self.database is None:
            return payload
        quoted = sqltext.quote_ident(name, self.database.dialect)
        try:
            with self.lock:
                count = self.database.query("select count(*) from %s" % quoted)
                payload["rowCount"] = count["rows"][0][0] if count["rows"] else 0
                if limit:
                    rows = self.database.query("select * from %s limit %d" % (quoted, int(limit)))
                    payload["columns"] = rows["columns"]
                    payload["rows"] = rows["rows"]
                    payload["elapsedMs"] = rows["elapsedMs"]
        except Exception as exc:  # noqa: BLE001 - surfaced to the browser
            payload["error"] = "%s: %s" % (type(exc).__name__, exc)
        return payload

    def query_payload(self, sql: str, explain: bool = False) -> dict:
        if self.database is None:
            return {"ok": False, "status": 503, "error": "no database connection (offline studio)"}
        statements = sqltext.split_statements(sql)
        if len(statements) != 1:
            return {"ok": False, "status": 400,
                    "error": "expected exactly one statement, got %d" % len(statements)}
        statement = statements[0]
        if self.read_only and not sqltext.is_read_only_sql(statement):
            return {"ok": False, "status": 403,
                    "error": "read-only Studio: only select/with/explain/pragma are allowed "
                             "(start with --allow-write to change data)"}
        payload = {"ok": True, "status": 200, "sql": statement, "statementKind": sqltext.statement_kind(statement),
                   "risks": [risk["kind"] for risk in sqltext.risks(statement)]}
        try:
            with self.lock:
                if explain:
                    prefix = "EXPLAIN QUERY PLAN " if self.database.is_sqlite else "EXPLAIN (FORMAT JSON) "
                    plan = self.database.query(prefix + statement)
                    payload["plan"] = {"columns": plan["columns"], "rows": plan["rows"],
                                       "elapsedMs": plan["elapsedMs"]}
                limited = statement
                if self.database.is_sqlite and statement.lower().startswith("select") and " limit " not in statement.lower():
                    limited = "%s limit %d" % (statement, self.limit)
                result = self.database.query(limited)
            payload.update({"columns": result["columns"], "rows": result["rows"][: self.limit],
                            "rowCount": result["rowCount"], "elapsedMs": result["elapsedMs"],
                            "truncated": result["rowCount"] > self.limit, "clampedTo": self.limit})
        except Exception as exc:  # noqa: BLE001 - user SQL errors belong in the response
            payload["ok"] = False
            payload["status"] = 400
            payload["error"] = "%s: %s" % (type(exc).__name__, exc)
        return payload

    def handle(self, method: str, path: str, body: str = "") -> tuple:
        """Return (status, payload) for an API call."""
        parsed = urlparse(path)
        query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        route = parsed.path.rstrip("/") or "/"
        try:
            if route in ("/api/health", "/health"):
                return 200, self.health()
            if route == "/api/schema":
                return 200, self.schema_payload()
            if route == "/api/migrations":
                return 200, self.migrations_payload()
            if route == "/api/table":
                name = query.get("name", "")
                limit = int(query.get("limit", self.limit) or 0)
                payload = self.table_payload(name, limit=min(limit, self.limit))
                return payload.get("status", 200 if payload["ok"] else 500), payload
            if route == "/api/query":
                if method != "POST":
                    return 405, {"ok": False, "error": "POST required"}
                document = json.loads(body or "{}")
                if not isinstance(document, dict):
                    return 400, {"ok": False, "error": "expected a JSON object"}
                sql = document.get("sql")
                if not isinstance(sql, str) or not sql.strip():
                    return 400, {"ok": False, "error": "\"sql\" is required"}
                payload = self.query_payload(sql, explain=bool(document.get("explain")))
                return payload.pop("status", 200), payload
            return 404, {"ok": False, "error": "no such endpoint: %s" % route}
        except ValueError as exc:
            return 400, {"ok": False, "error": "invalid request: %s" % exc}


def run(args, ctx) -> int:
    ctx.require_config()
    schema_document = None
    try:
        schema_document = ctx.target_schema(paths=args.schema)
    except Exception as exc:  # noqa: BLE001 - Studio is still useful with a broken schema
        ctx.warn("project schema unavailable: %s" % exc)

    if args.print_only:
        return _print_schema(ctx, args, schema_document)

    database = None
    if args.db_url or ctx.config.db_url():
        try:
            database = common.open_db(ctx, args, read_only=not args.allow_write)
        except Exception as exc:  # noqa: BLE001 - browse the schema offline instead
            ctx.warn("no database connection: %s" % exc)
    studio = Studio(ctx, args, database=database, schema_document=schema_document)

    if args.query or args.file:
        return _headless_query(ctx, args, studio, database)

    host = args.host or ctx.config.studio["host"] or "127.0.0.1"
    port = args.port if args.port is not None else int(ctx.config.studio["port"])
    if host not in LOOPBACK:
        ctx.warn("binding %s:%s is not loopback; the Studio executes SQL on this machine" % (host, port))
    server = _serve(studio, host, port, ctx)
    try:
        actual_port = server.server_address[1]
        url = "http://%s:%d/" % (host if host != "0.0.0.0" else "127.0.0.1", actual_port)
        payload = {"ok": True, "command": "studio", "url": url, "health": studio.health(),
                   "tables": len(schema_document.get("tables", [])) if schema_document else 0}
        ctx.emit(payload, ["studio at %s" % url,
                           "  %d table(s), %s" % (payload["tables"],
                                                  "read-only" if studio.read_only else "writes allowed"),
                           "  Ctrl-C to stop"])
        if ctx.json_mode:
            ctx.stdout.flush()
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:  # pragma: no cover - interactive
        ctx.write("stopped")
    finally:
        server.shutdown()
        server.server_close()
    return 0


def _serve(studio: Studio, host: str, port: int, ctx) -> ThreadingHTTPServer:
    page = PAGE.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        server_version = "bloodflow-studio/0.1"

        def log_message(self, fmt, *fmt_args):  # pragma: no cover - quiet by default
            if ctx.verbose:
                ctx.stderr.write("studio: %s - %s\n" % (self.address_string(), fmt % fmt_args))

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802 - required by BaseHTTPRequestHandler
            path = self.path.split("?", 1)[0].rstrip("/") or "/"
            if path in ("/", "/index.html"):
                self._send(200, page, "text/html; charset=utf-8")
                return
            status, payload = studio.handle("GET", self.path)
            self._send(status, json.dumps(payload, default=str).encode("utf-8"), "application/json")

        def do_POST(self):  # noqa: N802 - required by BaseHTTPRequestHandler
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1_000_000:
                self._send(413, b'{"ok": false, "error": "request body too large"}', "application/json")
                return
            body = self.rfile.read(length).decode("utf-8", "replace") if length else ""
            status, payload = studio.handle(self.command, self.path, body)
            self._send(status, json.dumps(payload, default=str).encode("utf-8"), "application/json")

    try:
        server = ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        raise CliError("cannot bind %s:%s (%s)" % (host, port, exc),
                       hint="Pick another port: `bloodflow studio --port 0`.") from exc
    server.daemon_threads = True
    return server


def _print_schema(ctx, args, schema_document) -> int:
    if schema_document is None:
        ctx.fail("no schema to display", hint="Fix the schema files or pass --schema PATH.")
    summary = schema_module.summarize(schema_document)
    payload = {"ok": True, "command": "studio", "mode": "print", "health": Studio(ctx, args, None, schema_document).health(),
               "summary": summary, "schema": schema_document}

    def render(document):
        lines = ["schema %s (%s)" % (document["summary"]["dialect"], document["health"]["project"])]
        for entry in document["schema"]["tables"]:
            pk = ", ".join((entry.get("primaryKey") or {}).get("columns", [])) or "-"
            lines.append("%s  [%d column(s), pk: %s]" % (entry["name"], len(entry["columns"]), pk))
            lines.extend("  " + line for line in table(
                [[column["name"], column["type"], "null" if column["nullable"] else "not null",
                  "-" if column.get("default") is None else json.dumps(column["default"])]
                 for column in entry["columns"]],
                ["column", "type", "null", "default"]))
            for index in entry.get("indexes", []):
                lines.append("  index %s (%s)%s" % (index["name"], ", ".join(index["columns"]),
                                                    " unique" if index.get("unique") else ""))
            for key in entry.get("foreignKeys", []):
                lines.append("  fk %s (%s) -> %s(%s)" % (key["name"], ", ".join(key["columns"]), key["table"],
                                                          ", ".join(key["foreignColumns"])))
            lines.append("")
        return lines

    ctx.emit(payload, render)
    return 0


def _headless_query(ctx, args, studio: Studio, database) -> int:
    sql = args.query
    if args.file:
        path = Path(args.file)
        if not path.is_file():
            raise CliError("%s not found" % path)
        sql = path.read_text(encoding="utf-8")
    if database is None:
        raise CliError("no database connection for --query",
                       hint="Pass --db-url PATH or set \"db\" in bloodflow.json.")
    payload = studio.query_payload(sql, explain=args.explain)
    if args.json_lines:
        columns = payload.get("columns") or []
        for row in payload.get("rows", []):
            ctx.write(json.dumps(dict(zip(columns, row)), default=str))
        return 0 if payload["ok"] else 1
    if not payload["ok"]:
        raise CliError(payload["error"])
    headers = payload.get("columns") or []
    lines = [sqltext.one_line(payload["sql"], 100)]
    if payload.get("plan"):
        lines.append("plan:")
        lines.extend("  " + line for line in table(payload["plan"]["rows"], payload["plan"]["columns"]))
    lines.extend(table(payload.get("rows", []), headers) if headers else ["(no result set)"])
    lines.append("%d row(s) in %s" % (payload.get("rowCount", 0), format_ms(payload.get("elapsedMs", 0))))
    if payload.get("truncated"):
        lines.append("truncated to %d row(s); raise --limit to see more" % studio.limit)
    ctx.emit(dict(payload, command="studio", mode="query"), lines)
    return 0


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bloodflow Studio</title>
<style>
:root { color-scheme: light dark; --line: #8884; --accent: #4b7; }
body { margin: 0; font: 14px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace; }
header { padding: 10px 16px; border-bottom: 1px solid var(--line); display: flex; gap: 12px; align-items: baseline; }
main { display: grid; grid-template-columns: 280px 1fr; min-height: calc(100vh - 52px); }
nav { border-right: 1px solid var(--line); overflow: auto; }
nav button { display: block; width: 100%; text-align: left; padding: 6px 12px; background: none; border: 0;
  border-bottom: 1px solid var(--line); cursor: pointer; font: inherit; }
nav button.active, nav button:hover { background: #4b72; }
section { padding: 12px 16px; overflow: auto; }
table { border-collapse: collapse; margin: 8px 0; }
th, td { border: 1px solid var(--line); padding: 3px 8px; text-align: left; white-space: nowrap; }
th { font-weight: 600; }
textarea { width: 100%; height: 90px; font: inherit; padding: 8px; box-sizing: border-box; }
.row { display: flex; gap: 8px; align-items: center; margin: 8px 0; }
pre { white-space: pre-wrap; word-break: break-word; }
.bad { color: #e5484d; }
.muted { opacity: .7 }
.pill { border: 1px solid var(--line); border-radius: 999px; padding: 1px 8px; font-size: 12px; }
</style>
</head>
<body>
<header>
  <strong>Bloodflow Studio</strong>
  <span id="meta" class="muted">loading...</span>
  <span class="pill" id="mode"></span>
</header>
<main>
  <nav id="tables"></nav>
  <section>
    <div id="detail"></div>
    <h3>Query</h3>
    <div class="row">
      <textarea id="sql" spellcheck="false" placeholder="select * from users limit 10"></textarea>
    </div>
    <div class="row">
      <button id="run">Run</button>
      <button id="plan">Explain</button>
      <span id="status" class="muted"></span>
    </div>
    <pre id="result"></pre>
    <h3>Migrations</h3>
    <div id="migrations" class="muted"></div>
  </section>
</main>
<script>
function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = String(text);
  if (cls) node.className = cls;
  return node;
}
function renderTable(target, columns, rows) {
  target.textContent = "";
  if (!columns || !columns.length) { target.textContent = "(no tabular result)"; return; }
  const table = el("table");
  const head = el("tr");
  columns.forEach(function (name) { head.appendChild(el("th", name)); });
  table.appendChild(head);
  (rows || []).forEach(function (row) {
    const tr = el("tr");
    row.forEach(function (cell) { tr.appendChild(el("td", cell === null ? "NULL" : cell)); });
    table.appendChild(tr);
  });
  target.appendChild(table);
}
async function api(path, options) {
  const response = await fetch(path, options);
  const body = await response.json();
  if (!response.ok || body.ok === false) throw new Error(body.error || ("HTTP " + response.status));
  return body;
}
let schema = null;
async function boot() {
  try {
    const health = await api("/api/health");
    document.getElementById("meta").textContent =
      health.project + " - " + health.dialect + " - " + (health.connection ? health.connection.target : "offline");
    document.getElementById("mode").textContent = health.readOnly ? "read-only" : "writes allowed";
    const payload = await api("/api/schema");
    schema = payload.schema;
    const nav = document.getElementById("tables");
    nav.textContent = "";
    (schema.tables || []).forEach(function (table) {
      const button = el("button", table.name + " (" + table.columns.length + ")");
      button.onclick = function () { show(table.name, button); };
      nav.appendChild(button);
    });
    if (schema.tables.length) show(schema.tables[0].name, nav.firstChild);
    const migrations = await api("/api/migrations");
    const box = document.getElementById("migrations");
    box.textContent = "";
    if (!migrations.migrations.length) { box.appendChild(el("span", "no migration files")); }
    migrations.migrations.forEach(function (migration) {
      box.appendChild(el("div", migration.name + " - " + migration.state + " - " +
        migration.statements + " statement(s) - " + migration.bytes + " bytes"));
    });
  } catch (error) { document.getElementById("meta").textContent = String(error); }
}
function show(name, button) {
  document.querySelectorAll("nav button").forEach(function (item) { item.classList.remove("active"); });
  if (button) button.classList.add("active");
  const table = (schema.tables || []).find(function (item) { return item.name === name; });
  const detail = document.getElementById("detail");
  detail.textContent = "";
  detail.appendChild(el("h3", name));
  const columns = ["column", "type", "null", "default"];
  const rows = table.columns.map(function (column) {
    return [column.name, column.type, column.nullable ? "yes" : "no",
            column.default === null || column.default === undefined ? "-" : JSON.stringify(column.default)];
  });
  renderTable(detail, columns, rows);
  const pk = (table.primaryKey && table.primaryKey.columns || []).join(", ");
  if (pk) detail.appendChild(el("div", "primary key: " + pk, "muted"));
  (table.indexes || []).forEach(function (index) {
    detail.appendChild(el("div", "index " + index.name + " (" + index.columns.join(", ") + ")" +
      (index.unique ? " unique" : ""), "muted"));
  });
  (table.foreignKeys || []).forEach(function (key) {
    detail.appendChild(el("div", "fk " + key.name + " (" + key.columns.join(", ") + ") -> " +
      key.table + "(" + key.foreignColumns.join(", ") + ")", "muted"));
  });
  api("/api/table?name=" + encodeURIComponent(name) + "&limit=5").then(function (payload) {
    if (payload.rowCount === null) return;
    detail.appendChild(el("div", "rows: " + payload.rowCount, "muted"));
    if (payload.rows) renderTable(detail, payload.columns, payload.rows);
  }).catch(function (error) { detail.appendChild(el("div", String(error), "bad")); });
}
async function execute(explain) {
  const status = document.getElementById("status");
  const out = document.getElementById("result");
  status.textContent = "running...";
  out.textContent = "";
  try {
    const payload = await api("/api/query", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sql: document.getElementById("sql").value, explain: explain }) });
    if (payload.plan) renderTable(out, payload.plan.columns, payload.plan.rows);
    if (payload.rows) renderTable(out, payload.columns, payload.rows);
    status.textContent = (payload.rowCount || 0) + " row(s) in " + payload.elapsedMs + " ms";
  } catch (error) { status.textContent = ""; out.appendChild(el("span", String(error), "bad")); }
}
document.getElementById("run").onclick = function () { execute(false); };
document.getElementById("plan").onclick = function () { execute(true); };
document.getElementById("sql").addEventListener("keydown", function (event) {
  if ((event.metaKey || event.ctrlKey) && event.key === "Enter") execute(false);
});
boot();
</script>
</body>
</html>
"""
