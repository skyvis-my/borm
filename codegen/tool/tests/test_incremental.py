"""Incrementality and the command line: what a second run touches, and what it admits afterwards.

Two levels, because the two promises are different. `plan`/`apply` own the file-level decisions — skip
identical bytes, delete what the render lost, never delete what was never ours. The CLI owns the
contract a build script reads: exit 0 when there is nothing to say, 1 when an input is wrong, 2 when
committed output drifted, 3 when the command itself was wrong, and no partial tree in any of those.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest

from support import E, G, M, X

TABLES = [{"name": "users", "columns": [{"name": "id", "type": "bigint"},
                                        {"name": "email", "type": "text"}]}]
QUERIES = [{"name": "by_id", "sql": "SELECT id, email FROM users WHERE id = $1",
            "params": [{"name": "id", "type": "bigint"}]},
           {"name": "all_rows", "sql": "SELECT id, email FROM users"}]
FILES = {"models.blood": "// models\n", "q_by_id.blood": "// by_id\n",
         "metadata.blood": "// metadata\n"}
INPUTS = {"t.json": "aaa", "q.json": "bbb"}


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="bloodflow-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.addCleanup(M.set_on_unknown, "error")
        self.out = os.path.join(self.dir, "out")
        self.tables = self.write("tables.json", TABLES)
        self.queries = self.write("queries.json", QUERIES)

    def write(self, name, payload) -> str:
        path = os.path.join(self.dir, name)
        with open(path, "wb") as handle:
            handle.write(json.dumps(payload, indent=2).encode("utf-8"))
        return path

    def read(self, *parts) -> str:
        with open(os.path.join(self.out, *parts), encoding="utf-8") as handle:
            return handle.read()

    def go(self, *extra) -> tuple[int, str, str]:
        """Invoke the CLI in-process so a crash fails this test instead of escaping the suite."""
        argv = ["generate", "--group", "demo", "--tables", self.tables,
                "--queries", self.queries, "--out", self.out, *extra]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = G.main(argv)
        return rc, out.getvalue(), err.getvalue()


class Planning(Sandbox):
    def plan(self, files=None, **kw):
        return X.plan(self.out, FILES if files is None else files, INPUTS,
                      E.CONTRACT_VERSION, **kw)

    def apply(self, files=None, **kw):
        return X.apply(self.out, FILES if files is None else files, INPUTS,
                       E.CONTRACT_VERSION, **kw)

    def test_the_first_run_writes_every_file(self):
        result = self.plan()
        self.assertEqual(result.write, sorted(FILES))
        self.assertEqual(result.unchanged, [])
        self.assertTrue(result.stale_manifest)

    def test_an_identical_second_run_touches_nothing(self):
        self.apply()
        result = self.plan()
        self.assertEqual((result.write, result.prune, result.unchanged),
                         ([], [], sorted(FILES)))
        self.assertFalse(result.stale_manifest)
        self.assertFalse(result.changed)

    def test_only_the_file_whose_bytes_changed_is_written(self):
        self.apply()
        changed = dict(FILES, **{"q_by_id.blood": "// by_id, edited\n"})
        result = self.plan(changed)
        self.assertEqual(result.write, ["q_by_id.blood"])
        self.assertEqual(result.unchanged, ["metadata.blood", "models.blood"])

    def test_an_edit_the_render_did_not_change_stays_untouched(self):
        """The recorded hash marks a tool change, it does not police the user's own output."""
        self.apply()
        with open(os.path.join(self.out, "models.blood"), "wb") as handle:
            handle.write(b"// hand edit\n")
        self.assertEqual(self.plan().write, ["models.blood"])

    def test_a_file_the_render_lost_is_pruned(self):
        self.apply()
        smaller = {k: v for k, v in FILES.items() if k != "q_by_id.blood"}
        result, failures = self.apply(smaller)
        self.assertEqual(result.prune, ["q_by_id.blood"])
        self.assertEqual(failures, [])
        self.assertFalse(os.path.exists(os.path.join(self.out, "q_by_id.blood")))

    def test_declining_to_prune_only_declines_to_delete(self):
        self.apply()
        smaller = {k: v for k, v in FILES.items() if k != "q_by_id.blood"}
        result, _ = self.apply(smaller, prune=False)
        self.assertEqual(result.prune, ["q_by_id.blood"])
        self.assertTrue(os.path.exists(os.path.join(self.out, "q_by_id.blood")))

    def test_a_hand_written_file_is_reported_and_left_alone(self):
        os.makedirs(self.out, exist_ok=True)
        foreign = os.path.join(self.out, "helpers.blood")
        with open(foreign, "wb") as handle:
            handle.write(b"namespace ours\n")
        result = self.plan()
        self.assertEqual(result.keep_foreign, ["helpers.blood"])
        self.apply()
        self.assertTrue(os.path.exists(foreign))

    def test_check_reports_a_plan_and_writes_nothing(self):
        result, failures = self.apply(check=True)
        self.assertEqual(result.write, sorted(FILES))
        self.assertEqual(failures, [])
        self.assertFalse(os.path.exists(self.out))

    def test_a_manifest_that_is_not_json_renders_everything_and_says_so(self):
        self.apply()
        with open(os.path.join(self.out, X.MANIFEST_NAME), "wb") as handle:
            handle.write(b"{not json")
        result, failures = self.apply()
        self.assertIn("unreadable manifest", result.unreadable or "")
        self.assertTrue(result.stale_manifest)
        self.assertEqual(failures, [])
        self.assertEqual(result.write, [])
        self.assertIsNone(self.plan().unreadable)

    def test_a_manifest_from_another_contract_is_rewritten_but_not_the_files(self):
        self.apply()
        result = X.plan(self.out, FILES, INPUTS, E.CONTRACT_VERSION + 1)
        self.assertTrue(result.stale_manifest)
        self.assertEqual(result.write, [])

    def test_a_manifest_from_another_input_set_is_stale(self):
        self.apply()
        self.assertTrue(X.plan(self.out, FILES, dict(INPUTS, **{"q.json": "different"}),
                               E.CONTRACT_VERSION).stale_manifest)

    def test_the_manifest_sorts_so_a_regeneration_is_byte_identical(self):
        first = X.manifest_text({"b.json": "2", "a.json": "1"},
                                {"z.blood": "z", "a.blood": "a"}, E.CONTRACT_VERSION)
        second = X.manifest_text({"a.json": "1", "b.json": "2"},
                                 {"a.blood": "a", "z.blood": "z"}, E.CONTRACT_VERSION)
        self.assertEqual(first, second)
        self.assertEqual(list(json.loads(first)["files"]), ["a.blood", "z.blood"])
        self.assertTrue(first.endswith("\n"))

    def test_an_unusable_output_path_is_a_failure_line_not_a_traceback(self):
        blocked = os.path.join(self.dir, "afile")
        with open(blocked, "wb") as handle:
            handle.write(b"i am in the way\n")
        _, failures = X.apply(blocked, FILES, INPUTS, E.CONTRACT_VERSION)
        self.assertEqual(len(failures), 1)
        self.assertIn("afile", failures[0])


class Running(Sandbox):
    def test_a_clean_build_then_a_quiet_one(self):
        rc, out, _ = self.go()
        self.assertEqual(rc, 0)
        self.assertIn("write=4 manifest=rewrite", out)
        rc, again, _ = self.go()
        self.assertEqual(rc, 0)
        self.assertIn("unchanged=4 write=0", again)
        self.assertNotIn("manifest=rewrite", again)

    def test_check_passes_once_the_output_is_current(self):
        self.go()
        rc, out, err = self.go("--check")
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("write=0", out)

    def test_check_names_the_files_a_drifted_tree_would_rewrite(self):
        self.go()
        self.write("queries.json", [QUERIES[0],
                                    dict(QUERIES[1], sql="SELECT id FROM users")])
        rc, _, err = self.go("--check")
        self.assertEqual(rc, 2)
        self.assertIn("drift in", err)
        self.assertIn("would write: q_all_rows.blood", err)
        self.assertIn("would prune: nothing", err)

    def test_check_leaves_the_stale_bytes_on_disk(self):
        self.go()
        before = self.read("q_by_id.blood")
        self.write("queries.json", [dict(QUERIES[0], sql="SELECT id FROM users WHERE id = $1")])
        self.go("--check")
        self.assertEqual(self.read("q_by_id.blood"), before)

    def test_generating_after_drift_clears_it(self):
        self.go()
        self.write("queries.json", [QUERIES[0], dict(QUERIES[1], sql="SELECT id FROM users")])
        self.assertEqual(self.go("--check")[0], 2)
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(self.go("--check")[0], 0)

    def test_a_broken_input_writes_no_tree_at_all(self):
        self.write("tables.json", [{"name": "users",
                                    "columns": [{"name": "id", "type": "widget"}]}])
        rc, _, err = self.go()
        self.assertEqual(rc, 1)
        self.assertIn("unsupported_type", err)
        self.assertFalse(os.path.exists(self.out))

    def test_a_query_that_does_not_compile_writes_only_the_files_that_survive(self):
        """The build stops rather than shipping half a namespace, so a metadata-only edit cannot
        land without the query file it describes."""
        self.go()
        self.write("queries.json", [QUERIES[0], {"name": "oops", "sql": "SELECT nope FROM users"}])
        rc, _, err = self.go()
        self.assertEqual(rc, 1)
        self.assertIn("unknown_column", err)
        self.assertIn("by_id", self.read("metadata.blood"))
        self.assertIn("SELECT id, email FROM users", self.read("q_all_rows.blood"))

    def test_a_query_removed_from_the_inputs_loses_its_file(self):
        self.go()
        self.assertTrue(os.path.exists(os.path.join(self.out, "q_all_rows.blood")))
        self.write("queries.json", [QUERIES[0]])
        rc, out, _ = self.go()
        self.assertEqual(rc, 0)
        self.assertIn("prune=1", out)
        self.assertFalse(os.path.exists(os.path.join(self.out, "q_all_rows.blood")))

    def test_a_foreign_file_in_the_output_tree_is_a_warning_not_a_deletion(self):
        self.go()
        with open(os.path.join(self.out, "helpers.blood"), "wb") as handle:
            handle.write(b"namespace bloodflow_codegen.gen.demo\n")
        rc, _, err = self.go()
        self.assertEqual(rc, 0)
        self.assertIn("foreign_output", err)
        self.assertIn("helpers.blood", err)
        self.assertTrue(os.path.exists(os.path.join(self.out, "helpers.blood")))

    def test_print_writes_one_file_and_stops(self):
        rc, out, _ = self.go("--print", "models")
        self.assertEqual(rc, 0)
        self.assertIn("pub struct Users", out)
        self.assertFalse(os.path.exists(self.out))

    def test_print_accepts_a_query_name_as_well_as_a_file_name(self):
        self.assertIn("pub fn decode_by_id", self.go("--print", "by_id")[1])
        self.assertIn("pub fn decode_by_id", self.go("--print", "q_by_id")[1])

    def test_printing_a_name_that_renders_nothing_fails_and_lists_the_rest(self):
        rc, _, err = self.go("--print", "nope")
        self.assertEqual(rc, 1)
        self.assertIn("unknown_output", err)
        self.assertIn("available: metadata, models, q_all_rows, q_by_id", err)

    def test_json_reports_the_plan_for_every_group(self):
        rc, out, _ = self.go("--json")
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["errors"], 0)
        self.assertEqual(len(payload["groups"]), 1)
        self.assertEqual(payload["groups"][0]["queries"], 2)
        self.assertIn("write=4", payload["groups"][0]["plan"])

    def test_json_still_exits_two_on_drift_and_keeps_the_detail(self):
        self.go()
        self.write("tables.json", [{"name": "users", "columns": [
            {"name": "id", "type": "bigint"}, {"name": "email", "type": "text"},
            {"name": "age", "type": "integer"}]}])
        rc, out, _ = self.go("--check", "--json")
        self.assertEqual(rc, 2)
        payload = json.loads(out)
        self.assertTrue(payload["groups"][0]["drift"])
        self.assertEqual(payload["groups"][0]["write"], ["models.blood"])

    def test_quiet_hides_the_summary_and_nothing_else(self):
        self.assertEqual(self.go("--quiet")[1], "")
        self.write("tables.json", [{"name": "users", "columns": [{"name": "id", "type": "widget"}]}])
        rc, out, err = self.go("--quiet")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("unsupported_type", err)

    def test_two_groups_from_one_config_land_in_two_trees(self):
        few = self.write("one.json", [QUERIES[0]])
        config = self.write("config.json", {"groups": [
            {"name": "one", "tables": [self.tables], "queries": [self.queries],
             "out": os.path.join(self.dir, "one")},
            {"name": "two", "tables": [self.tables], "queries": [few],
             "out": os.path.join(self.dir, "two")}]})
        rc, out, err = self.generate("generate", "--config", config)
        self.assertEqual((rc, err), (0, ""), err)
        self.assertIn("one:", out)
        self.assertIn("two:", out)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "two", "q_by_id.blood")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "two", "q_all_rows.blood")))

    def test_a_broken_group_does_not_silence_the_group_after_it(self):
        """Two namespaces in one config are two build steps that happen to share a command line, so
        the first one's failure stops its own tree and not the whole report."""
        broken = self.write("broken.json", [{"name": "oops", "sql": "SELECT nope FROM users"}])
        config = self.write("config.json", {"groups": [
            {"name": "one", "tables": [self.tables], "queries": [broken],
             "out": os.path.join(self.dir, "one")},
            {"name": "two", "tables": [self.tables], "queries": [self.queries],
             "out": os.path.join(self.dir, "two")}]})
        rc, out, err = self.generate("generate", "--config", config)
        self.assertEqual(rc, 1)
        self.assertIn("unknown_column", err)
        self.assertIn("two:", out)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "one")))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "two", "q_all_rows.blood")))

    def test_print_finds_the_file_in_the_group_that_actually_renders_it(self):
        one = self.write("one.json", [QUERIES[0]])
        config = self.write("config.json", {"groups": [
            {"name": "one", "tables": [self.tables], "queries": [one],
             "out": os.path.join(self.dir, "one")},
            {"name": "two", "tables": [self.tables], "queries": [self.queries],
             "out": os.path.join(self.dir, "two")}]})
        rc, out, err = self.generate("generate", "--config", config, "--print", "q_all_rows")
        self.assertEqual(rc, 1)
        self.assertIn("unknown_output", err)
        self.assertIn("namespace bloodflow_codegen.gen.two", out)

    def test_a_group_name_that_is_not_an_identifier_cannot_be_a_namespace(self):
        rc, _, err = self.generate("generate", "--group", "bad name", "--tables", self.tables,
                                   "--queries", self.queries, "--out", self.out)
        self.assertEqual(rc, 1)
        self.assertIn("bad_group_name", err)

    def test_a_group_appearing_twice_would_claim_one_manifest(self):
        # Both entries claim one directory, which is the point of the diagnostic, so the test names
        # that directory inside the sandbox: the default output path is relative to the caller, and
        # a group that survives a bad entry would otherwise be written into the checkout.
        config = self.write("config.json", {"groups": [
            {"name": "one", "tables": [self.tables], "queries": [self.queries],
             "out": os.path.join(self.dir, "one")},
            {"name": "one", "tables": [self.tables], "queries": [self.queries],
             "out": os.path.join(self.dir, "one")}]})
        rc, _, err = self.generate("generate", "--config", config)
        self.assertEqual(rc, 1)
        self.assertIn("duplicate_group", err)

    def test_an_input_file_that_is_not_there_names_the_path(self):
        rc, _, err = self.generate("generate", "--group", "demo",
                                   "--tables", os.path.join(self.dir, "gone.json"),
                                   "--out", self.out)
        self.assertEqual(rc, 1)
        self.assertIn("missing_file", err)
        self.assertIn("gone.json", err)

    def test_an_unknown_sql_type_refuses_unless_asked_to_map_it(self):
        self.write("tables.json", [{"name": "users", "columns": [
            {"name": "id", "type": "bigint"}, {"name": "email", "type": "text"},
            {"name": "meta", "type": "widget"}]}])
        self.assertEqual(self.go()[0], 1)
        rc, _, err = self.go("--on-unknown", "text")
        self.assertEqual(rc, 0)
        self.assertIn("mapped_unknown_type", err)

    def test_a_flag_means_the_same_on_either_side_of_the_subcommand(self):
        self.go()
        after = self.go("--json")
        before = self.prefixed("--json")
        self.assertEqual(before, after)

    def prefixed(self, *flags) -> tuple[int, str, str]:
        argv = [*flags, "generate", "--group", "demo", "--tables", self.tables,
                "--queries", self.queries, "--out", self.out]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return G.main(argv), out.getvalue(), err.getvalue()

    def generate(self, *argv) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = G.main(list(argv))
        return rc, out.getvalue(), err.getvalue()


class Explaining(Sandbox):
    def test_a_typo_in_the_command_is_a_usage_error_not_drift(self):
        """Exit 2 tells a caller "the committed output is stale"; a bad flag must not say that."""
        self.assertEqual(self.generate("generate", "--nope"), 3)

    def test_no_command_is_a_usage_error_too(self):
        self.assertEqual(self.generate(), 3)

    def generate(self, *argv) -> int:
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return G.main(list(argv))


if __name__ == "__main__":
    unittest.main()
