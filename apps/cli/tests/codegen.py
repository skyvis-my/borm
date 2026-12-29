"""Exercise the public launcher before the consumer has compilable bindings."""
from pathlib import Path
import subprocess
import tempfile

launcher = Path("bin/borm").resolve()
with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    source = root / "models.blood"
    output = root / "models_borm.blood"

    def run(*args, status=0):
        result = subprocess.run([launcher, "codegen", *args], cwd=root, capture_output=True)
        assert result.returncode == status, (args, result)
        return result.stderr.decode()

    source.write_text("""namespace shop
// @derive(sql.Row) pub struct Fake { pub id: i64 }
@derive(std.Json, sql.Row)
pub struct ProductCategory { pub slug: str, pub note: Option<str> }
@derive(sql.Row)
pub struct Match { pub score: f64 }
""")
    run("--check", status=2)
    assert not output.exists()
    run()
    default = output.read_text()
    assert "pub const product_categories:" in default and "pub const matches:" in default
    assert ".find(" not in default and "Fake" not in default
    assert "ProductCategoryTable.insert(" in default
    assert ".patch(" not in default and ".delete(" not in default
    run("--read-only")
    reads = output.read_text()
    assert "ProductCategoryTable.select(" in reads and "ProductCategoryInsert" not in reads
    run("--check", status=2)
    run()
    opts = ["--key", "ProductCategory=slug", "--table", "ProductCategory=categories"]
    run(*opts, "--check", status=2)
    assert output.read_text() == default
    run(*opts)
    run(*opts, "--check")
    custom = output.read_text()
    assert 'borm.select_from("categories")' in custom and "pub const categories:" in custom
    assert 'FROM "categories" WHERE "slug" = $1' in custom
    assert 'FROM "categories" WHERE "slug" = ?1' in custom
    assert 'FROM `categories` WHERE `slug` = ?' in custom
    patch = custom.split("pub struct ProductCategoryPatch {")[1].split("}")[0]
    assert "pub slug:" not in patch and "pub note: Option<Option<str>>" in patch
    assert 'row.patch("slug", .Text(key.clone()))' in custom
    assert 't.writer().delete("slug", .Text(key.clone()))' in custom
    for invalid in (["--key", "ProductCategory=note"], ["--key", "Match=absent"],
                    ["--table", "Match=product_categories"], ["--table", "Match=bad-name"]):
        run(*invalid, status=1)
    source.write_text(source.read_text().replace("score: f64", "score: bool"))
    run(*opts, "--check", status=2)
    source.write_text(source.read_text().replace("score: bool", "score: Unknown"))
    error = run(status=1)
    assert "models.blood:6:" in error and "score: Unknown" in error
    source.write_text(source.read_text().replace("std.Json, sql.Row", "std.Json"))
    assert "add sql.Row" in run(status=1)
    assert output.read_text() == custom
    source.write_text("namespace shop\n@derive(sql.Row) pub struct Entry { pub id: i64 }")
    output.write_text("// handwritten")
    run(status=1)
    assert output.read_text() == "// handwritten"
