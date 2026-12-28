"""The committed `gen/` tree, read back and checked against what the tool claims about it.

`--check` proves the bytes match a fresh render; this file proves the bytes are worth committing. A
baked statement whose slots skip a number, a decoder that reads slot 4 of a three-column row, or a
contract constant that drifted away from the Blood side would all stay byte-stable and only fail
against a real database. Reading the generated Blood here is what keeps a build-time-only scope
accountable for what it actually promises.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import unittest

from support import CONFIG, E, G, GENERATED, REPO, S, X

GROUPS = ("blog", "lite")
NAMESPACE = "bloodflow_codegen.gen"

CONST = re.compile(r"pub const (\w+): bloodflow_codegen\.StaticQuery = "
                   r"bloodflow_codegen\.StaticQuery \{(.*?)\n\}", re.S)
FN = re.compile(r"pub fn (\w+)\(.*?\n\}\n", re.S)

# Field shapes that copy as words. Anything else in a generated struct owns a buffer.
SCALAR_FIELDS = {"i64", "bool", "f64", "Option<i64>", "Option<bool>", "Option<f64>"}


def group_dir(group: str) -> str:
    return os.path.join(GENERATED, group)


def read(group: str, name: str) -> str:
    with open(os.path.join(group_dir(group), name), encoding="utf-8") as handle:
        return handle.read()


def blood_files(group: str) -> list[str]:
    return sorted(n for n in os.listdir(group_dir(group)) if n.endswith(".blood"))


def query_files(group: str) -> list[str]:
    return [n for n in blood_files(group) if n.startswith("q_")]


def entries(group: str) -> dict:
    """What the committed config says this group was built from."""
    with open(CONFIG, encoding="utf-8") as handle:
        found = json.load(handle)["groups"]
    return next(item for item in found if item["name"] == group)


def fixtures(group: str) -> tuple[list, list]:
    item = entries(group)
    with open(os.path.join(REPO, item["tables"][0]), encoding="utf-8") as handle:
        tables = json.load(handle)
    with open(os.path.join(REPO, item["queries"][0]), encoding="utf-8") as handle:
        return tables, json.load(handle)


def baked(text: str) -> list[dict]:
    """The `StaticQuery` records in one generated file, in the order they appear."""
    out = []
    for name, body in CONST.findall(text):
        sql = re.search(r'sql: r(#?)"(.*)"\1,', body)
        if sql is None:
            raise AssertionError(f"{name}: baked with no sql constant")
        out.append({"const": name,
                    "query": re.search(r'    name: "(.*)",', body).group(1),
                    "sql": sql.group(2),
                    "dialect": re.search(r"dialect: bloodflow_codegen\.Dialect\.(\w+)",
                                         body).group(1),
                    "params": int(re.search(r"param_count: (\d+)", body).group(1)),
                    "columns": int(re.search(r"column_count: (\d+)", body).group(1))})
    return out


def binder_args(head: str) -> list[str]:
    """Every binder parameter name, ownership keyword included, receiver first."""
    inside = head.split("(", 1)[1].split(")")[0]
    return [piece.split(":")[0].strip() for piece in inside.split(",") if piece.strip()]


class Tree(unittest.TestCase):
    def manifest(self, group: str) -> dict:
        with open(os.path.join(group_dir(group), X.MANIFEST_NAME), encoding="utf-8") as handle:
            return json.load(handle)

    def test_the_committed_tree_matches_a_fresh_render(self):
        cwd = os.getcwd()
        os.chdir(REPO)
        self.addCleanup(os.chdir, cwd)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(G.main(["generate", "--config", CONFIG, "--check"]), 0)

    def test_the_manifest_lists_exactly_the_files_on_disk(self):
        for group in GROUPS:
            self.assertEqual(set(self.manifest(group)["files"]), set(blood_files(group)), group)

    def test_the_recorded_digests_are_the_digests_of_these_bytes(self):
        for group in GROUPS:
            for name, entry in self.manifest(group)["files"].items():
                text = read(group, name)
                self.assertEqual(entry["sha256"], X.digest(text), f"{group}/{name}")
                self.assertEqual(entry["bytes"], len(text.encode("utf-8")), f"{group}/{name}")

    def test_a_query_file_exists_for_every_declared_query(self):
        for group in GROUPS:
            _, queries = fixtures(group)
            want = {f"q_{E.snake(q['name'])}.blood" for q in queries}
            self.assertEqual(want, set(query_files(group)), group)

    def test_the_header_names_the_inputs_the_bytes_came_from(self):
        for group in GROUPS:
            item = entries(group)
            named = [os.path.basename(p) for p in item["tables"] + item["queries"]]
            for name in ("models.blood", "metadata.blood"):
                text = read(group, name)
                for path in named:
                    self.assertIn(path, text, f"{group}/{name}")
            for name in query_files(group):
                self.assertIn(os.path.basename(item["queries"][0]), read(group, name),
                              f"{group}/{name}")


class Voice(unittest.TestCase):
    def test_no_generated_file_claims_to_be_hand_written(self):
        for group in GROUPS:
            for name in blood_files(group):
                self.assertIn("GENERATED by codegen/tool -- do not edit", read(group, name),
                              f"{group}/{name}")

    def test_every_file_lands_in_its_own_namespace(self):
        for group in GROUPS:
            for name in blood_files(group):
                self.assertIn(f"namespace {NAMESPACE}.{group}\n", read(group, name),
                              f"{group}/{name}")

    def test_no_output_leaks_a_machine_path_or_a_build_timestamp(self):
        for group in GROUPS:
            for name in blood_files(group):
                for line in read(group, name).splitlines():
                    self.assertNotIn("/Users/", line, f"{group}/{name}")
                    self.assertNotIn("/private/", line, f"{group}/{name}")
                    self.assertNotIn("// Generated on", line, f"{group}/{name}")


class Slots(unittest.TestCase):
    def test_each_query_bakes_postgres_first_and_sqlite_second(self):
        for group in GROUPS:
            for name in query_files(group):
                self.assertEqual([c["dialect"] for c in baked(read(group, name))],
                                 ["Postgres", "Sqlite"], f"{group}/{name}")

    def test_each_form_carries_only_its_own_marker_style(self):
        for group in GROUPS:
            for name in query_files(group):
                for record in baked(read(group, name)):
                    marks = S.find_markers(record["sql"])
                    if not record["params"]:
                        self.assertEqual(marks, [], f"{group}/{name}")
                        continue
                    styles = {m.style for m in marks}
                    want = {"dollar"} if record["dialect"] == "Postgres" else {"qmark"}
                    self.assertEqual(styles, want, f"{group}/{name} {record['const']}")

    def test_the_slots_of_a_baked_statement_are_one_to_n_with_no_gap(self):
        # Ascending declaration order, not appearance order: a statement may name $2 before $1, and a
        # parameter may be used twice, so what has to be complete is the set, not the sequence.
        for group in GROUPS:
            for name in query_files(group):
                for record in baked(read(group, name)):
                    slots = S.number_slots(S.find_markers(record["sql"]))
                    self.assertEqual(sorted(set(slots)), list(range(1, record["params"] + 1)),
                                     f"{group}/{name}")
                    self.assertGreaterEqual(len(slots), record["params"], f"{group}/{name}")

    def test_the_two_forms_agree_on_shape_and_differ_only_in_their_markers(self):
        for group in GROUPS:
            for name in query_files(group):
                pg, lite = baked(read(group, name))
                where = f"{group}/{name}"
                self.assertEqual((pg["params"], pg["columns"]),
                                 (lite["params"], lite["columns"]), where)
                self.assertEqual(pg["query"], lite["query"], where)
                self.assertEqual(re.sub(r"\$\d+|\?\d+", "#", pg["sql"]),
                                 re.sub(r"\$\d+|\?\d+", "#", lite["sql"]), where)

    def test_the_constant_names_follow_the_query_they_describe(self):
        for group in GROUPS:
            for name in query_files(group):
                for record in baked(read(group, name)):
                    suffix = "pg" if record["dialect"] == "Postgres" else "lite"
                    self.assertEqual(record["const"], f"{E.snake(record['query'])}_{suffix}",
                                     f"{group}/{name}")

    def test_a_marker_hiding_in_text_or_a_comment_is_not_a_parameter(self):
        records = baked(read("blog", "q_markers_in_text.blood"))
        self.assertEqual([r["params"] for r in records], [1, 1])
        self.assertIn("$9", records[0]["sql"])
        self.assertIn("$1 is text", records[0]["sql"])
        self.assertEqual(S.number_slots(S.find_markers(records[0]["sql"])), [1])

    def test_a_reused_or_reordered_placeholder_is_normalised_at_build_time(self):
        pg, lite = baked(read("lite", "q_id_range.blood"))
        self.assertIn("BETWEEN $2 AND $1", pg["sql"])
        self.assertIn("BETWEEN ?2 AND ?1", lite["sql"])


class Shapes(unittest.TestCase):
    def decoders(self, text: str):
        return [m for m in FN.finditer(text) if m.group(1).startswith("decode_")]

    def binders(self, text: str):
        return [m for m in FN.finditer(text) if m.group(1).startswith("bind_")]

    def test_a_decoder_reads_slot_zero_up_to_the_column_count_in_order(self):
        for group in GROUPS:
            for name in query_files(group):
                text = read(group, name)
                for match in self.decoders(text):
                    reads = [int(n) for n in re.findall(r'row\.\w+\((\d+), "', match.group(0))]
                    self.assertEqual(reads, list(range(len(reads))), f"{group}/{name}")
                    self.assertEqual(len(reads), baked(text)[0]["columns"], f"{group}/{name}")

    def test_every_read_names_the_column_it_expected_not_only_its_index(self):
        for group in GROUPS:
            for name in query_files(group):
                for match in self.decoders(read(group, name)):
                    for label in re.findall(r'row\.\w+\(\d+, "(.*?)"\)', match.group(0)):
                        self.assertTrue(label.strip(), f"{group}/{name}")

    def test_a_binder_clears_the_buffer_then_pushes_exactly_one_value_per_slot(self):
        for group in GROUPS:
            for name in query_files(group):
                text = read(group, name)
                found = self.binders(text)
                self.assertEqual(len(found), 1, f"{group}/{name}")
                body = found[0].group(0)
                self.assertIn("out.reset()", body, f"{group}/{name}")
                self.assertEqual(len(re.findall(r"out\.push_\w+\(", body)),
                                 baked(text)[0]["params"], f"{group}/{name}")

    def test_a_binder_takes_one_argument_per_parameter_after_its_receiver(self):
        for group in GROUPS:
            for name in query_files(group):
                text = read(group, name)
                head = self.binders(text)[0].group(0).split(") {")[0]
                words = [a.split()[-1] for a in binder_args(head)]
                self.assertEqual(words[0], "out", f"{group}/{name}")
                self.assertEqual(len(words) - 1, baked(text)[0]["params"], f"{group}/{name}")
                for arg in words[1:]:
                    self.assertEqual(arg, E.ident(arg), f"{group}/{name}/{arg}")

    def test_a_model_field_is_optional_exactly_where_the_schema_says_so(self):
        for group in GROUPS:
            tables, _ = fixtures(group)
            text = read(group, "models.blood")
            for table in tables:
                body = re.search(rf"pub struct {E.pascal(table['name'])} \{{(.*?)\n\}}", text, re.S)
                self.assertTrue(body, f"{group}/{table['name']}")
                fields = dict(re.findall(r"    pub (\w+): (.+)", body.group(1)))
                self.assertEqual(len(fields), len(table["columns"]), f"{group}/{table['name']}")
                for column in table["columns"]:
                    field = E.ident(column["name"])
                    self.assertIn(field, fields, f"{group}/{table['name']}.{column['name']}")
                    self.assertEqual(fields[field].startswith("Option<"),
                                     bool(column.get("nullable")),
                                     f"{group}/{table['name']}.{column['name']}")

    def test_a_generated_struct_is_copy_only_when_it_holds_nothing_but_scalars(self):
        for group in GROUPS:
            for name in blood_files(group):
                text = read(group, name)
                found = re.findall(r"@derive\(([^)]+)\)\npub struct (\w+) \{\n(.*?)\n\}", text, re.S)
                self.assertEqual(len(found), text.count("pub struct "), f"{group}/{name}")
                for derives, struct, body in found:
                    shapes = [line.split("//")[0].strip()
                              for line in re.findall(r"^    pub \w+: (.+)$", body, re.M)]
                    attrs = [a.strip() for a in derives.split(",")]
                    self.assertEqual("Copy" in attrs, all(s in SCALAR_FIELDS for s in shapes),
                                     f"{group}/{name}/{struct}")

    def test_the_metadata_keeps_the_sql_name_behind_a_renamed_field(self):
        for group in GROUPS:
            tables, _ = fixtures(group)
            text = read(group, "models.blood")
            named = set(re.findall(r'ColumnMeta \{ name: "(.*?)",', text))
            for table in tables:
                for column in table["columns"]:
                    self.assertIn(column["name"], named, f"{group}/{table['name']}")
            for field in re.findall(r"    pub (\w+):", text):
                self.assertTrue(re.match(r"^[a-z][a-z0-9_]*$", field), f"{group}/{field}")

    def test_every_table_gets_a_model_and_a_meta_function_the_group_can_reach(self):
        for group in GROUPS:
            tables, _ = fixtures(group)
            models = read(group, "models.blood")
            meta = read(group, "metadata.blood")
            for table in tables:
                self.assertIn(f"pub struct {E.pascal(table['name'])} {{", models,
                              f"{group}/{table['name']}")
                self.assertIn(f"{E.snake(table['name'])}_meta(),", meta,
                              f"{group}/{table['name']}")

    def test_the_group_metadata_lists_every_input_in_declaration_order(self):
        for group in GROUPS:
            tables, queries = fixtures(group)
            meta = read(group, "metadata.blood")
            for key, want in (("tables", [E.snake(t["name"]) for t in tables]),
                              ("queries", [E.snake(q["name"]) for q in queries])):
                block = re.search(rf"        {key}: \[(.*?)\n        \]", meta, re.S)
                self.assertTrue(block, f"{group}/{key}")
                self.assertEqual(re.findall(r"(\w+)_meta\(\),", block.group(1)), want,
                                 f"{group}/{key}")


class Contract(unittest.TestCase):
    def test_the_blood_side_declares_the_contract_the_emitter_writes(self):
        with open(os.path.join(REPO, "codegen", "meta.blood"), encoding="utf-8") as handle:
            found = re.search(r"pub const contract_version: u64 = (\d+)", handle.read())
        self.assertTrue(found, "meta.blood declares no contract_version")
        self.assertEqual(int(found.group(1)), E.CONTRACT_VERSION)

    def test_the_blood_side_declares_the_generator_version_the_headers_advertise(self):
        with open(os.path.join(REPO, "codegen", "lib.blood"), encoding="utf-8") as handle:
            found = re.search(r'pub const generator_version: str = "(.*?)"', handle.read())
        self.assertTrue(found, "lib.blood declares no generator_version")
        self.assertEqual(found.group(1), E.GENERATOR_VERSION)

    def test_the_committed_manifests_were_written_under_this_contract(self):
        for group in GROUPS:
            path = os.path.join(group_dir(group), X.MANIFEST_NAME)
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["contract"], E.CONTRACT_VERSION, group)

    def test_every_generated_file_repeats_the_contract_it_was_written_for(self):
        for group in GROUPS:
            for name in blood_files(group):
                self.assertIn(f"// Contract: v{E.CONTRACT_VERSION}", read(group, name),
                              f"{group}/{name}")

    def test_the_regen_command_in_the_header_is_the_verb_that_produced_this(self):
        for group in GROUPS:
            for name in blood_files(group):
                self.assertIn("gen.py generate", read(group, name), f"{group}/{name}")


if __name__ == "__main__":
    unittest.main()
