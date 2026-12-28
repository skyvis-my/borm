"""Plan normalization, destructive gating, rename parsing and sibling result shapes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cli import planutil
from cli import results
from cli.errors import ConfirmationError, InvalidError


class NormalizePlanTests(unittest.TestCase):
    def test_agreed_shape(self):
        steps = planutil.normalize_plan([
            {"sql": "create table t (id text)", "destructive": False, "reason": "add table t"},
            {"sql": "drop table old", "destructive": True, "reason": "remove table old"},
        ])
        self.assertEqual(2, len(steps))
        self.assertEqual(0, steps[0]["index"])
        self.assertEqual("create-table", steps[0]["kind"])
        self.assertEqual("t", steps[0]["table"])
        self.assertEqual("drop-table", steps[1]["kind"])
        self.assertTrue(steps[1]["destructive"])
        self.assertEqual("drop-table", steps[1]["risks"][0]["kind"])

    def test_plain_strings(self):
        steps = planutil.normalize_plan(["select 1", "delete from t"])
        self.assertEqual([0, 1], [step["index"] for step in steps])
        self.assertFalse(steps[0]["destructive"])
        self.assertEqual([], steps[0]["risks"])
        # diff.plan() gave no verdict, so the local classifier decides.
        self.assertTrue(steps[1]["destructive"])
        self.assertFalse(planutil.normalize_plan([{"sql": "drop table t", "destructive": False}])[0]["destructive"])
        self.assertEqual("delete-all", steps[1]["risks"][0]["kind"])
        self.assertEqual("delete", steps[1]["kind"])

    def test_alternate_keys(self):
        steps = planutil.normalize_plan([
            {"query": "select 1", "message": "note"},
            {"statement": "select 2", "name": "label", "isDestructive": True},
        ])
        self.assertEqual("select 1", steps[0]["sql"])
        self.assertEqual("note", steps[0]["reason"])
        self.assertTrue(steps[1]["destructive"])
        self.assertEqual("label", steps[1]["reason"])

    def test_dict_wrappers_are_unwrapped(self):
        for key in ("statements", "changes", "plan", "queries", "sql"):
            with self.subTest(key=key):
                self.assertEqual(1, len(planutil.normalize_plan({key: ["select 1"]})))

    def test_rejects_unusable_shapes(self):
        for raw in ({"foo": 1}, 42, ["ok", 7], [{"sql": 3}]):
            with self.subTest(raw=str(raw)):
                with self.assertRaises(InvalidError):
                    planutil.normalize_plan(raw)
        self.assertEqual([], planutil.normalize_plan(None))
        self.assertEqual([], planutil.normalize_plan([]))

    def test_empty_sql_step_is_kept_and_has_no_statements(self):
        steps = planutil.normalize_plan([{"sql": "", "reason": "rebuild required"}])
        self.assertEqual("", steps[0]["sql"])
        self.assertEqual([], planutil.statements(steps))
        self.assertEqual({"steps": 1, "statements": 0, "destructive": 0, "destructiveSteps": [], "kinds": {"other": 1}},
                         planutil.summary(steps))


class SummaryAndGateTests(unittest.TestCase):
    def setUp(self):
        self.steps = planutil.normalize_plan([
            {"sql": "create table a (id text)"},
            {"sql": "drop table b", "destructive": True},
            {"sql": "create index i on a (id)"},
        ])

    def test_summary(self):
        stats = planutil.summary(self.steps)
        self.assertEqual(3, stats["steps"])
        self.assertEqual(3, stats["statements"])
        self.assertEqual(1, stats["destructive"])
        self.assertEqual([1], stats["destructiveSteps"])
        self.assertEqual(1, stats["kinds"]["create-table"])

    def test_gate_blocks_destructive_by_default(self):
        runnable, blocked = planutil.gate(self.steps, False)
        self.assertEqual([0, 2], [step["index"] for step in runnable])
        self.assertEqual([1], [step["index"] for step in blocked])

    def test_gate_allows_when_approved(self):
        runnable, blocked = planutil.gate(self.steps, True)
        self.assertEqual(3, len(runnable))
        self.assertEqual([], blocked)

    def rename_steps(self):
        return planutil.normalize_plan([
            {"sql": 'alter table "orders" rename to "purchases"', "destructive": True},
            {"sql": 'alter table "users" rename column "email" to "address"', "destructive": True},
            {"sql": 'drop table "legacy"', "destructive": True},
        ])

    def test_declared_renames_are_approved_intent(self):
        steps = self.rename_steps()
        declared = planutil.parse_renames(["orders:purchases", "users.email:users.address"])
        runnable, blocked = planutil.gate(steps, False, renames=declared)
        self.assertEqual([0, 1], [step["index"] for step in runnable])
        self.assertEqual([2], [step["index"] for step in blocked])

    def test_an_undeclared_rename_is_still_blocked(self):
        steps = self.rename_steps()
        runnable, blocked = planutil.gate(steps, False, renames=planutil.parse_renames(["orders:bought"]))
        self.assertEqual([], runnable)
        self.assertEqual([0, 1, 2], [step["index"] for step in blocked])

    def test_approved_rename_needs_a_rename_step(self):
        self.assertFalse(planutil.approved_rename(self.steps[1], {"sources": ["b"], "targets": ["c"]}))
        self.assertFalse(planutil.approved_rename({"kind": "rename", "sql": "drop table b"}, None))

    def test_require_confirmation_raises_with_detail(self):
        with self.assertRaises(ConfirmationError) as caught:
            planutil.require_confirmation(self.steps, False, action="push")
        self.assertEqual(5, caught.exception.exit_code)
        self.assertIn("1 destructive change(s) blocked", caught.exception.message)
        self.assertIn("drop table b", caught.exception.message)
        self.assertIn("--allow-destructive", caught.exception.hint)
        self.assertEqual(self.steps, planutil.require_confirmation(self.steps, True))

    def test_long_block_list_is_truncated(self):
        steps = planutil.normalize_plan([{"sql": "drop table t%d" % i, "destructive": True} for i in range(15)])
        with self.assertRaises(ConfirmationError) as caught:
            planutil.require_confirmation(steps, False)
        self.assertIn("3 more destructive change(s)", caught.exception.message)

    def test_render_steps_mentions_flags_and_notes(self):
        lines = planutil.render_steps(self.steps)
        self.assertIn("#1 drop-table [DESTRUCTIVE]", lines)
        self.assertTrue(any("removes the table and every row" in line for line in lines))
        joined = "\n".join(lines)
        self.assertIn("create table a (id text)", joined)
        self.assertIn("#0 create-table", lines[0])

    def test_render_summary(self):
        lines = planutil.render_summary(self.steps, "plan")
        self.assertEqual("plan: 3 step(s), 3 statement(s), 1 destructive", lines[0])
        self.assertIn("create-table=1", lines[1])


class RenameTests(unittest.TestCase):
    def test_pairs(self):
        self.assertEqual({"sources": ["a", "b"], "targets": ["x", "y"]},
                         planutil.parse_renames(["a:x", "b:y"], None))

    def test_none_without_input(self):
        self.assertIsNone(planutil.parse_renames(None, None))
        self.assertIsNone(planutil.parse_renames([], None))

    def test_bad_pairs(self):
        for pair in ("nocolon", ":x", "x:", "  :y"):
            with self.subTest(pair=pair):
                with self.assertRaises(InvalidError):
                    planutil.parse_renames([pair], None)
        with self.assertRaises(InvalidError):
            planutil.parse_renames(["a:x", "a:y"], None)

    def test_file_passthrough_and_conversions(self):
        with tempfile.TemporaryDirectory(prefix="bloodflow-rename-") as tmp:
            root = Path(tmp)
            drizzle = root / "drizzle.json"
            drizzle.write_text(json.dumps({"sources": ["a"], "targets": ["b"], "renames": []}), encoding="utf-8")
            document = planutil.parse_renames(None, str(drizzle))
            self.assertEqual({"sources": ["a"], "targets": ["b"], "renames": []}, document)

            mapping = root / "map.json"
            mapping.write_text(json.dumps({"z": "1", "a": "2"}), encoding="utf-8")
            self.assertEqual({"sources": ["a", "z"], "targets": ["2", "1"]}, planutil.parse_renames(None, str(mapping)))

            pairs = root / "pairs.json"
            pairs.write_text(json.dumps([{"from": "a", "to": "b"}]), encoding="utf-8")
            self.assertEqual({"sources": ["a"], "targets": ["b"]}, planutil.parse_renames(None, str(pairs)))

            bad = root / "bad.json"
            bad.write_text('"string"', encoding="utf-8")
            with self.assertRaises(InvalidError):
                planutil.parse_renames(None, str(bad))


class StatusNormalizerTests(unittest.TestCase):
    def test_documented_dict_shape(self):
        status = results.normalize_status({"applied": [{"tag": "0000_a", "checksum": "abc", "applied_at": "now"}],
                                           "pending": ["0001_b.sql"]})
        self.assertEqual("0000_a", status["applied"][0]["name"])
        self.assertEqual("abc", status["applied"][0]["checksum"])
        self.assertEqual("now", status["applied"][0]["appliedAt"])
        self.assertEqual("0001_b.sql", status["pending"][0]["name"])
        self.assertTrue(status["reported"])

    def test_bare_boolean_map(self):
        status = results.normalize_status({"0000_a.sql": True, "0001_b.sql": False})
        self.assertEqual(["0000_a.sql"], [e["name"] for e in status["applied"]])
        self.assertEqual(["0001_b.sql"], [e["name"] for e in status["pending"]])

    def test_bare_boolean_map(self):
        status = results.normalize_status({"0000_a.sql": True, "0001_b.sql": False})
        self.assertEqual(["0000_a.sql"], [e["name"] for e in status["applied"]])
        self.assertEqual(["0001_b.sql"], [e["name"] for e in status["pending"]])

    def test_list_shape_means_everything_applied(self):
        status = results.normalize_status(["0000_a", {"name": "0001_b"}])
        self.assertEqual(2, len(status["applied"]))
        self.assertEqual([], status["pending"])

    def test_migrations_state_variant(self):
        status = results.normalize_status({"migrationsState": {"a": True, "b": False}})
        self.assertEqual(["a"], [e["name"] for e in status["applied"]])
        self.assertEqual(["b"], [e["name"] for e in status["pending"]])

    def test_unusable(self):
        for raw in (None, 5, {"migrations": ["a"]}, "text"):
            with self.subTest(raw=str(raw)):
                with self.assertRaises(InvalidError):
                    results.normalize_status(raw)

    def test_apply_shapes(self):
        self.assertEqual({"applied": [], "count": None, "error": None, "reported": False, "shape": "none"},
                         results.normalize_apply(None))
        self.assertEqual(3, results.normalize_apply(3)["count"])
        listed = results.normalize_apply([{"name": "a"}, {"name": "b"}])
        self.assertEqual(2, listed["count"])
        self.assertEqual(["a", "b"], [e["name"] for e in listed["applied"]])
        failed = results.normalize_apply({"results": [{"name": "a", "error": "no such table"}]})
        self.assertEqual("no such table", failed["error"])
        self.assertEqual("boom", results.normalize_apply({"error": "boom", "applied": []})["error"])
        self.assertEqual(2, results.normalize_apply({"applied": ["a", "b"], "count": 2})["count"])
        with self.assertRaises(InvalidError):
            results.normalize_apply(3.5)

    def test_baseline_shapes(self):
        self.assertFalse(results.normalize_baseline(None)["reported"])
        self.assertEqual(1, results.normalize_baseline(1)["count"])
        self.assertEqual(2, results.normalize_baseline(["a", "b"])["count"])
        marked = results.normalize_baseline({"marked": [{"tag": "0000_a"}], "count": 1})
        self.assertEqual("0000_a", marked["marked"][0]["name"])
        with self.assertRaises(InvalidError):
            results.normalize_baseline("nope")


class MergeStatesTests(unittest.TestCase):
    def files(self, *names):
        return [{"name": name, "stem": name[:-4], "checksum": "local-" + name, "statements": ["select 1"]}
                for name in names]

    def test_join_by_name_or_stem(self):
        rows, orphans = results.merge_states(
            self.files("0000_a.sql", "0001_b.sql"),
            results.normalize_status({"applied": [{"name": "0000_a", "checksum": "remote"}], "pending": ["0001_b.sql"]}),
        )
        self.assertEqual(["applied", "pending"], [row["state"] for row in rows])
        self.assertEqual("remote", rows[0]["checksum"])
        self.assertEqual("local-0000_a.sql", rows[0]["localChecksum"])
        self.assertEqual(1, rows[0]["statements"])
        self.assertEqual([], orphans)

    def test_orphans_are_reported(self):
        rows, orphans = results.merge_states(
            self.files("0000_a.sql"),
            results.normalize_status({"applied": [{"name": "0000_a.sql"}, {"name": "9999_ghost.sql"}], "pending": []}),
        )
        self.assertEqual(["applied"], [row["state"] for row in rows])
        self.assertEqual(["9999_ghost.sql"], orphans)

    def test_unreported_history_is_treated_as_pending(self):
        rows, _orphans = results.merge_states(self.files("0000_a.sql"),
                                              results.normalize_status({"applied": [], "pending": []}))
        self.assertEqual("pending", rows[0]["state"])
        rows, _ = results.merge_states(self.files("0000_a.sql"),
                                       results.normalize_status({"applied": [], "pending": [], "extra": 1}))
        self.assertEqual("pending", rows[0]["state"])

    def test_unknown_state_when_sibling_marks_other_files_only(self):
        rows, _ = results.merge_states(self.files("0000_a.sql", "0002_c.sql"),
                                       results.normalize_status({"applied": ["0000_a.sql"], "pending": []}))
        self.assertEqual(["applied", "unknown"], [row["state"] for row in rows])


if __name__ == "__main__":
    unittest.main()
