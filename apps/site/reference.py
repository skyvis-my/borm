"""Append package references to the Blood-generated guide shell."""
from html import escape
from pathlib import Path
import re
import subprocess
import sys

groups = {
    "Query reference": {
        "typed-sql": ("Typed SQL workflows", "docs/typed-workflows.md"),
        "tables": ("Tables and constraints", "features/define-schema/schema/README.md"),
        "select-api": ("SELECT builder", "features/typed-queries/select/README.md"),
        "expression-api": ("Expression API", "features/typed-queries/expressions/README.md"),
        "writes": ("Mutation API", "features/write-records/mutations/README.md"),
        "relations-api": ("Relation plans", "features/load-relations/relations/README.md"),
        "generator": ("Generator configuration", "features/generate-queries/codegen/tool/README.md"),
        "requests": ("Request scopes", "features/scope-requests/integration/README.md"),
    },
    "Driver reference": {
        "drivers": ("Choosing an execution path", "docs/adapter-performance.md"),
        "pg-driver": ("PostgreSQL driver", "drivers/postgres/native/README.md"),
        "pg-versions": ("PostgreSQL versions", "docs/postgres.md"),
        "pg-values": ("PostgreSQL types", "shared/codecs/README.md"),
        "mysql": ("MySQL 8", "drivers/mysql/native/README.md"),
        "sqlite-driver": ("Native SQLite", "drivers/sqlite/native/README.md"),
        "worker": ("D1 binding", "drivers/d1/README.md"),
        "d1-admin": ("D1 administration", "features/evolve-schema/d1/README.md"),
    },
    "Schema operations": {
        "lifecycle": ("Schema workflow", "docs/schema-workflow.md"),
        "pull": ("Catalog inspection", "features/inspect-schema/introspect/README.md"),
        "snapshots": ("Drizzle snapshots", "features/inspect-schema/snapshots/README.md"),
        "diff": ("Schema diff", "features/evolve-schema/diff/README.md"),
        "migrate": ("Migration engine", "features/evolve-schema/migrate/README.md"),
        "recovery": ("CLI checks and recovery", "apps/cli/README.md"),
    },
    "Testing and evidence": {
        "compatibility": ("Compatibility matrix", "docs/development/compatibility.md"),
        "fixtures": ("Test fixtures", "tests/support/README.md"),
        "checks": ("Local verification", "docs/development/verification.md"),
        "certification": ("Dialect certification", "docs/development/local-certification.md"),
        "performance": ("Performance results", "docs/performance.md"),
        "paired-reads": ("Paired prepared reads", "comparison/measurements/parity.md"),
        "client-comparison": ("PostgreSQL client comparison", "comparison/measurements/results.md"),
        "workload-results": ("PostgreSQL workload results", "benchmarks/reports/results.md"),
        "mixed-results": ("Mixed workload results", "benchmarks/pools/mixed-results.md"),
        "methods": ("Benchmark methods", "benchmarks/README.md"),
        "streaming": ("Streaming benchmarks", "benchmarks/streaming/README.md"),
        "comparison": ("PostgreSQL comparisons", "comparison/README.md"),
    },
}
repo = "https://github.com/skyvis-my/borm/blob/main/"
routes = {path: "docs-" + slug for group in groups.values() for slug, (_, path) in group.items()}


def resolve(source, href):
    if href.startswith(("https://", "http://", "mailto:")):
        return href
    name, _, anchor = href.partition("#")
    path = Path(source)
    if name:
        path = (path.parent / name).resolve().relative_to(Path.cwd())
    if not path.exists():
        raise ValueError(f"{source}: missing {href}")
    if str(path) in routes:
        return "#" + routes[str(path)] + ("--" + anchor if anchor else "")
    return repo + str(path) + ("#" + anchor if anchor else "")


def render(path, route, title):
    html = subprocess.check_output([
        "pandoc", "-f", "gfm-raw_html", "-t", "html", "--wrap=none",
        "--syntax-highlighting=none", path,
    ], text=True)
    html = re.sub(r"^<h1.*?</h1>", "", html, count=1)
    html = re.sub(r' id="([^"]+)"', rf' id="{route}--\1"', html)
    html = re.sub(r'href="([^"]+)"', lambda m: f'href="{resolve(path, m[1])}"', html)
    html = re.sub(r'<pre(?: class="([\w-]+)")?><code>',
                  lambda m: '<div class="sample"><div class="cap">' + (m[1] or "Text") +
                  '<button class="copy">Copy</button></div><pre><code>', html)
    html = html.replace("</code></pre>", "</code></pre></div>")
    return (f'<article class="reference" id="{route}"><h1>{title}</h1>{html}'
            f'<a class="source-link" href="{repo}{path}">View source on GitHub ↗</a></article>')


shell = sys.stdin.read()
# Keep the first tutorial short while making the deeper references discoverable.
related = {
    "quickstart": ["compatibility", "typed-sql", "lifecycle"],
    "cli": ["recovery", "diff"], "schema": ["tables", "writes"],
    "select": ["select-api", "typed-sql"], "expressions": ["expression-api"],
    "pagination": ["select-api"], "relations": ["relations-api"],
    "codegen": ["generator"], "postgres": ["pg-driver", "pg-versions", "drivers"],
    "sqlite": ["sqlite-driver"], "d1": ["worker", "d1-admin"],
    "codecs": ["pg-values"], "transactions": ["requests", "mysql"],
    "migrations": ["snapshots", "diff", "migrate"], "introspection": ["pull"],
    "verification": ["checks", "certification", "performance"],
}
titles = {slug: title for group in groups.values() for slug, (title, _) in group.items()}
for tutorial, references in related.items():
    start = shell.index(f"<article id='docs-{tutorial}'>")
    end = shell.index("</article>", start)
    links = "".join(f'<a href="#docs-{slug}">{escape(titles[slug])} →</a>' for slug in references)
    shell = shell[:end] + f'<div class="related">{links}</div>' + shell[end:]

nav, pages = [], []
for label, items in groups.items():
    nav.append(f"<h3>{label}</h3>")
    for slug, (title, path) in items.items():
        route = routes[path]
        nav.append(f'<a href="#{route}">{escape(title)}</a>')
        pages.append(render(path, route, escape(title)))
for marker, content in [("<!--reference-nav-->", nav), ("<!--references-->", pages)]:
    assert shell.count(marker) == 1
    shell = shell.replace(marker, "\n".join(content))
ids = re.findall(r""" id=['"]([^'"]+)""", shell)
if len(ids) != len(set(ids)):
    raise ValueError("Duplicate guide anchors")
for link in re.findall(r"""href=['"]#(docs-[^'"]+)""", shell):
    if link not in ids:
        raise ValueError(f"Missing guide anchor {link}")
sys.stdout.write(shell)
