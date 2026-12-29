"""Exercise the public launcher before the consumer has compilable bindings."""
from pathlib import Path
import json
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
    assert ".find(" not in default and ".find_optional(" not in default and "Fake" not in default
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
    assert (
        "ProductCategoryTable.find_optional(t: ProductCategoryTable, value: str) -> Option<ProductCategory>"
        in custom
    )
    assert 'let params: Vec<sql.Val> = [.Text(value.clone())]' in custom
    assert custom.count("let (query, params) = t.lookup_statement(value)?") == 2
    assert "sql.query_one<ProductCategory>(query, params.view_of())" in custom
    optional_lookup = "sql.query_opt<ProductCategory>(query, params.view_of())"
    assert optional_lookup in custom
    run(*opts, "--read-only")
    assert optional_lookup in output.read_text()
    run(*opts)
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

    tenant_source = root / "tenant_models.blood"
    tenant_output = root / "tenant_models_borm.blood"
    tenant_source.write_text("""namespace shop
@derive(sql.Row)
pub struct Note {
    pub tenant_id: str
    pub id: i64
    pub title: str
    pub deleted_at: Option<str>
}
@derive(sql.Row)
pub struct Label { pub id: i64 }
""")
    tenant = [tenant_source.name, "--tenant", "Note=tenant_id"]
    soft = [*tenant, "--soft-delete", "Note=deleted_at"]
    for invalid, error in [
        ([tenant_source.name, "--soft-delete", "Note=deleted_at"], "--soft-delete requires --tenant"),
        ([tenant_source.name, "--tenant", "Note=absent"], "must name a non-null field"),
        ([tenant_source.name, "--tenant", "Note=deleted_at"], "must name a non-null field"),
        ([*tenant, "--soft-delete", "Note=title"], "must name a nullable field"),
        ([*tenant, "--key", "Note=tenant_id"], "lookup key must differ"),
    ]:
        assert error in run(*invalid, status=1)
    assert not tenant_output.exists()

    run(*soft)
    run(*soft, "--check")
    scoped, global_handles = tenant_output.read_text().split("pub struct LabelTable", 1)
    assert "NoteTable.select(" not in scoped and "sql.Db" not in scoped
    assert scoped.count('borm.require_policy("notes", "tenant_id", .Some("deleted_at"))?') == 7
    assert scoped.count("needs { borm.TenantDb }") == 7
    for call in ("borm.tenant_all(", "borm.tenant_one(", "borm.tenant_optional(",
                 "row.tenant_insert(", "row.tenant_patch(", "t.writer().tenant_hide("):
        assert call in scoped
    assert "NoteTable.delete(" not in scoped
    for action in ("Insert", "Patch"):
        record = scoped.split(f"pub struct Note{action} {{")[1].split("}")[0]
        assert "tenant_id:" not in record and "deleted_at:" not in record and "title:" in record
    assert "LabelTable.select(" in global_handles and "LabelTable.delete(" in global_handles
    assert "borm.TenantDb" not in global_handles

    assert "refusing to remove" in run(tenant_source.name, status=1)
    assert "refusing to remove" in run(*tenant, status=1)
    run(*tenant, "--replace-policy")
    hard_delete = tenant_output.read_text()
    assert 'borm.require_policy("notes", "tenant_id", .None)?' in hard_delete
    assert 't.writer().tenant_delete("id", .Int(key))?' in hard_delete
    assert "NoteTable.hide(" not in hard_delete
    run(*soft, "--read-only", "--replace-policy")
    read_only = tenant_output.read_text()
    assert "NoteTable.list(" in read_only and "NoteTable.find_optional(" in read_only
    assert "NoteInsert" not in read_only and "NoteTable.hide(" not in read_only

    config = tenant_source.with_suffix(".borm.json")
    policy = {
        "tenant": ["Note=tenant_id"],
        "soft_delete": ["Note=deleted_at"],
        "managed": ["Note=title"],
        "global": ["Label"],
    }
    config.write_text(json.dumps(policy))
    run(tenant_source.name, "--replace-policy")
    protected = tenant_output.read_text()
    assert "NotePatch" not in protected
    assert "title:" not in protected.split("pub struct NoteInsert {")[1].split("}")[0]
    for global_models, error in [
        (["Note"], "cannot be both global and tenant-scoped"),
        (["Label", "Label"], "expected a unique global model name"),
        (["Absent"], "expected a unique global model name"),
    ]:
        config.write_text(json.dumps({**policy, "global": global_models}))
        assert error in run(tenant_source.name, status=1)
    config.write_text('{"tenant":["Note=tenant_id"],"tenant":[]}')
    assert "duplicate policy" in run(tenant_source.name, status=1)
    config.unlink()
    assert "refusing to remove" in run(tenant_source.name, status=1)
    assert tenant_output.read_text() == protected

    repo_source = root / "repo_models.blood"
    repo_output = root / "repo_models_borm.blood"
    repo_source.write_text("""namespace shop
@derive(sql.Row)
pub struct Note {
    pub tenant_id: str
    pub slug: str
    pub title: str
    pub deleted_at: Option<str>
}
""")
    repo_model = [repo_source.name, "--key", "Note=slug", "--table", "Note=board_notes"]
    repo = [*repo_model, "--repositories"]
    run(*repo_model)
    plain = repo_output.read_text()
    assert "pub service BoardNotes" not in plain
    run(*repo, "--check", status=2)
    assert repo_output.read_text() == plain
    run(*repo)
    run(*repo, "--check")
    ordinary = repo_output.read_text()

    run(repo_source.name, "--repositories", "--read-only")
    keyless = repo_output.read_text()
    assert "NoteTable.select(" in keyless and "pub service " not in keyless

    tenant_repo = [*repo, "--tenant", "Note=tenant_id"]
    run(*tenant_repo)
    run(*tenant_repo, "--check")
    scoped_repo = repo_output.read_text()
    assert "sql.Db" not in scoped_repo and "sql.query_" not in scoped_repo
    assert "lookup_statement" not in scoped_repo

    def assert_repository(generated, dependency, operations):
        service = generated.split("pub service BoardNotes {", 1)[1].split("\n}", 1)[0]
        layer_header = f"pub layer BormBoardNotes: BoardNotes needs {{ {dependency} }} {{"
        layer = generated.split(layer_header, 1)[1].split("\n}", 1)[0]
        signatures = [f"fn {signature} fails {{ borm.Error }}" for signature, _ in operations]
        declarations = [line.strip() for line in service.splitlines() if line.strip()]
        assert declarations == signatures, (declarations, signatures)
        for signature, (_, call) in zip(signatures, operations):
            assert f"    {signature} {{\n        board_notes.{call}?\n    }}" in layer

    scoped_reads = [("list() -> Vec<Note>", "list()"), ("count() -> i64", "count()")]
    lookups = [
        ("find(slug: str) -> Note", "find(slug)"),
        ("find_optional(slug: str) -> Option<Note>", "find_optional(slug)"),
    ]
    writes = [
        ("insert(data: NoteInsert) -> Note", "insert(data)"),
        ("patch(key: str, data: NotePatch) -> Note", "patch(key, data)"),
    ]
    delete = [("delete(key: str) -> Note", "delete(key)")]
    assert_repository(ordinary, "sql.Db", lookups + writes + delete)
    assert_repository(scoped_repo, "borm.TenantDb", scoped_reads + lookups + writes + delete)

    run(*tenant_repo, "--read-only")
    assert_repository(repo_output.read_text(), "borm.TenantDb", scoped_reads + lookups)

    run(*tenant_repo, "--soft-delete", "Note=deleted_at", "--replace-policy")
    hide = [("hide(key: str, move at: borm.Value) -> Note", "hide(key, move at)")]
    assert_repository(repo_output.read_text(), "borm.TenantDb", scoped_reads + lookups + writes + hide)
