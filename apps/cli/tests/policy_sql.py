"""Exercise migration generation and optionally apply it to disposable PostgreSQL."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


GENERATOR = Path(__file__).resolve().parents[3] / "bin" / "policy-sql"
MODELS = """namespace starter
@derive(sql.Row)
pub struct Project {
    pub tenant_id: str
    pub id: i64
    pub title: str
    pub deleted_at: Option<str>
    pub updated_by: Option<str>
}
@derive(sql.Row)
pub struct Ordinary { pub id: i64, pub title: str }
"""


def generate(source, *args, status=0):
    result = subprocess.run([GENERATOR, source, *args], capture_output=True, text=True)
    assert result.returncode == status, result
    if status:
        assert not result.stdout, result
        return result.stderr
    return result.stdout


def check_generation():
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "model.blood"
        source.write_text(MODELS)
        config = source.with_suffix(".borm.json")
        strict = "--require-classification"
        assert "Ordinary, Project" in generate(source, strict, status=1)
        assert "ROW LEVEL SECURITY" not in generate(source)

        policies = {
            "tenant": ["Project=tenant_id"],
            "soft_delete": ["Project=deleted_at"],
            "managed": ["Project=updated_by"],
            "table": ["Ordinary=labels"],
        }
        config.write_text(json.dumps(policies))
        assert "classification for Ordinary" in generate(source, strict, status=1)
        policies["global"] = ["Ordinary"]
        config.write_text(json.dumps(policies))
        migration = generate(source, strict)
        assert migration == generate(source, strict)
        assert 'PRIMARY KEY ("tenant_id", "id")' in migration
        assert 'ALTER TABLE "public"."projects" FORCE ROW LEVEL SECURITY' in migration
        assert migration.count("WITH CHECK") == 2
        assert 'CREATE TABLE "public"."labels"' in migration
        assert 'ALTER TABLE "public"."labels"' not in migration
        assert "GRANT " not in migration and "CREATE ROLE" not in migration
        for settings, error in [
            ({"global": ["Ordinary", "Project"]}, "Project"),
            ({"tenant": ["Project=deleted_at"]}, "must be a non-null str field"),
            ({"tenant": ["Project=id"]}, "must be a non-null str field"),
            ({"soft_delete": ["Project=title"]}, "must name a nullable field"),
            ({"soft_delete": ["Project=updated_by"]}, "cannot also be a managed actor field"),
            ({"managed": ["Project=deleted_at"]}, "must be updated_by"),
            ({"table": ["Ordinary=projects"]}, "duplicate PostgreSQL table"),
            ({"key": ["Project=tenant_id"]}, "cannot be a tenant or managed field"),
            ({"table": ["Ordinary=" + "t" * 64]}, "exceeds 63 bytes"),
        ]:
            config.write_text(json.dumps({**policies, **settings}))
            assert error in generate(source, strict, status=1)
        return migration


def check_postgres(migration):
    host = os.environ.get("PGHOST", "")
    assert host.startswith("/tmp/borm-pg.") and os.environ.get("PGDATA") == f"{host}/data", (
        "run tools/database/with-postgres python3 apps/cli/tests/policy_sql.py --postgres"
    )
    script = """BEGIN;
""" + migration + """
CREATE ROLE policy_fixture_owner NOLOGIN NOSUPERUSER NOBYPASSRLS;
ALTER TABLE public.projects OWNER TO policy_fixture_owner;
ALTER TABLE public.labels OWNER TO policy_fixture_owner;
SET LOCAL ROLE policy_fixture_owner;
DO $test$
BEGIN
    ASSERT (SELECT count(*) FROM public.projects) = 0;
    BEGIN
        INSERT INTO public.projects (id, tenant_id, title) VALUES (1, 'north', 'denied');
        RAISE EXCEPTION 'tenantless insert succeeded';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL;
    END;
END;
$test$;

SET LOCAL app.tenant_id = 'south';
SET LOCAL app.actor = 'sam';
INSERT INTO public.projects VALUES ('south', 1, 'south only', NULL, 'spoofed');
SET LOCAL app.tenant_id = 'north';
SET LOCAL app.actor = 'nora';
INSERT INTO public.projects VALUES ('north', 1, 'north only', NULL, 'spoofed');
INSERT INTO public.labels VALUES (1, 'global');
DO $test$
DECLARE
    actor text;
    mark text;
BEGIN
    ASSERT (SELECT count(*) FROM public.projects) = 1;
    ASSERT (SELECT title FROM public.projects) = 'north only';
    ASSERT (SELECT updated_by FROM public.projects) = 'nora';
    UPDATE public.projects SET deleted_at = 'now', updated_by = 'spoofed'
     WHERE id = 1 RETURNING deleted_at, updated_by INTO mark, actor;
    ASSERT mark = 'now' AND actor = 'nora';
    BEGIN
        UPDATE public.projects SET tenant_id = 'south' WHERE id = 1;
        RAISE EXCEPTION 'cross-tenant update succeeded';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL;
    END;
END;
$test$;

CREATE POLICY broad_fixture ON public.projects USING (true) WITH CHECK (true);
DO $test$
BEGIN
    ASSERT (SELECT count(*) FROM public.projects WHERE tenant_id = 'south') = 0;
    BEGIN
        INSERT INTO public.projects (id, tenant_id, title) VALUES (2, 'south', 'denied');
        RAISE EXCEPTION 'cross-tenant insert succeeded';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL;
    END;
END;
$test$;

SET LOCAL app.tenant_id = '';
DO $test$
BEGIN
    ASSERT (SELECT count(*) FROM public.projects) = 0;
    ASSERT (SELECT title FROM public.labels) = 'global';
END;
$test$;
ROLLBACK;
"""
    subprocess.run(["psql", "-Xq", "-v", "ON_ERROR_STOP=1"], input=script, text=True, check=True)


if __name__ == "__main__":
    migration = check_generation()
    if sys.argv[1:] == ["--postgres"]:
        check_postgres(migration)
