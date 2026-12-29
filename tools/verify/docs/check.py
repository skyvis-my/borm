"""Exercise published examples in a disposable copy, never in the developer's workspace."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from collections import Counter, defaultdict
from html import unescape
from pathlib import Path

from fixtures import prepare


def run(*args, **kwargs):
    subprocess.run(args, check=True, text=True, **kwargs)


def blocks(markdown):
    fence = None
    for number, line in enumerate(markdown.splitlines(keepends=True), 1):
        match = re.match(r"^ *(~~~+|```+)(.*)$", line)
        if fence is None and match:
            fence, lang, start, body = match[1], match[2].strip().lower(), number, []
        elif fence and line.strip() == fence:
            yield start, lang, "".join(body)
            fence = None
        elif fence:
            body.append(line)
    if fence:
        raise ValueError(f"unclosed fence at line {start}")


def inspect(files):
    sources = {str(path): path.read_text() for path in files if path.suffix == ".md"}
    guide = Path("apps/site/templates/guide.txt").read_text()
    for section in re.split("^# ", guide, flags=re.MULTILINE)[1:]:
        sources["guide/" + section.split("|")[0]] = section
    blood = defaultdict(list)
    sql = defaultdict(list)
    counts = Counter()
    for source, text in sources.items():
        for line, lang, code in blocks(text):
            counts[lang] += 1
            try:
                if lang == "blood":
                    blood[source].append(code)
                elif lang in ("shell", "sh"):
                    run("bash", "-n", input=code)
                elif lang == "json":
                    json.loads(code)
                elif lang == "sql":
                    sql[source].append(code)
                elif lang == "javascript":
                    run("node", "--input-type=module", "--check", input=code)
                elif lang == "typescript" and source == "guide/named-columns":
                    pass  # executed below
                elif lang not in ("text", ""):
                    raise ValueError(f"no check for {lang}")
            except Exception as error:
                raise ValueError(f"{source}:{line}: {error}") from error
    print("Documentation blocks:", dict(counts), flush=True)
    return blood, sql, [body for _, _, body in blocks(sources["guide/named-columns"])]


def comparison(blood, examples, tmp):
    model, commands, caller, bun, drizzle = examples
    blood.pop("guide/named-columns")
    directory = Path("examples/products/notices")
    (directory / "table.blood").write_text(model)
    (directory / "main.blood").write_text(caller)
    generated = directory / "table_borm.blood"
    expected = generated.read_bytes()
    generated.unlink()
    # Only these deliberately runnable blocks are executed. No generic shell eval.
    run("bash", "-euo", "pipefail", input=commands)
    if generated.read_bytes() != expected:
        raise ValueError("guide model does not reproduce the checked-in bindings")
    (tmp / "notices.ts").write_text(drizzle)
    (tmp / "package.json").write_text('{"private":true}')
    run("bash", "-eu", input=bun, cwd=tmp)
    run("make", "site")
    run("node", "apps/site/tests/test-guides.mjs")
    html = (
        Path("build/site/guides.html")
        .read_text()
        .split("<article id='docs-named-columns'>")[1]
        .split("</article>")[0]
    )
    rendered = [
        unescape(re.sub("<[^>]+>", "", text))
        for text in re.findall("<pre[^>]*>(.*?)</pre>", html, re.DOTALL)
    ]
    if rendered != examples:
        raise ValueError("rendered comparison differs from tested examples")


def databases(sql):
    pg, lite, insert, upsert, patch = sql.pop("guide/schema")
    seek, score = sql.pop("guide/pagination")
    (aggregate,) = sql.pop("features/generate-queries/codegen/tool/README.md")
    run(
        "psql",
        "-X",
        "-v",
        "ON_ERROR_STOP=1",
        input=pg
        + """
        CREATE TABLE users(id bigint, created_at bigint, age integer);
        CREATE TABLE posts(id bigint, uid bigint, title text, status text, score double precision);
        CREATE TABLE runs(id bigint, score bigint);
    """
        + "\n".join(
            f"PREPARE doc{i} AS {q.rstrip().rstrip(';')};"
            for i, q in enumerate([insert, upsert, patch, seek, score, aggregate])
        ),
    )
    (select,) = sql.pop("guide/expressions")
    with sqlite3.connect("docs.sqlite") as db:
        db.executescript(lite)
        db.execute(
            select,
            ("Welcome", 41, 42) if "?5" not in select else ("Welcome", 42, 41, 42, 41),
        ).fetchall()
    (backfill,) = sql.pop("features/evolve-schema/migrate/README.md")
    run(
        "mysql",
        "--no-defaults",
        "--socket=" + os.environ["MYSQL_UNIX_PORT"],
        "-uroot",
        "borm",
        input="""CREATE TABLE notices(id BIGINT PRIMARY KEY,title TEXT);
        INSERT INTO notices VALUES(42,'Welcome');
        CREATE TABLE accounts(id BIGINT, normalized_email TEXT, email TEXT);
        CREATE TABLE _borm_backfill_progress(migration_id TEXT, `cursor` BIGINT);
        """
        + backfill.replace(":cursor", "0").replace(":migration_id", "'demo'"),
    )
    if sql:
        raise ValueError(f"unassigned SQL examples: {list(sql)}")


def check(tmp, files):
    blood, sql, examples = inspect(files)
    comparison(blood, examples, tmp)
    (skill,) = blood.pop(".agents/skills/borm/SKILL.md")
    (tmp / "package.blood").write_text(skill)
    run("blood", "pkg", "lock", cwd=tmp)
    run("blood", "pkg", "fetch", "--frozen", cwd=tmp)
    expected = prepare(blood, sql["guide/schema"][1])
    databases(sql)
    Path("migrations").mkdir()
    Path("migrations/0000_init.sql").write_text("CREATE TABLE sample(id INTEGER);\n")
    run("bin/borm", "codegen", "examples/products/docs_models.blood")
    run("blood", "check", "--all-errors")
    result = subprocess.run(
        ["blood", "test", "-k", "doc-example"],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    print(result.stdout)
    result.check_returncode()
    if not re.search(rf"passed={expected} failed=0 skipped=0 refused=0", result.stdout):
        raise ValueError("documentation tests skipped or missing")


if __name__ == "__main__":
    files = [
        Path(name)
        for name in subprocess.check_output(["git", "ls-files", "-z"], text=True).split(
            "\0"
        )
        if name
    ]
    new_sources = subprocess.check_output(
        [
            "git",
            "ls-files",
            "--others",
            "--exclude-standard",
            "-z",
            "--",
            "*.blood",
            "*.md",
            "*.borm.json",
            "tools/verify/bloodline/*",
        ],
        text=True,
    )
    files.extend(Path(name) for name in new_sources.split("\0") if name)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder, "checkout")
        for path in files:
            if path.is_file():
                (root / path.parent).mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, root / path)
        os.chdir(root)
        check(Path(folder), files)
