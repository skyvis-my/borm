"""Every diagnostic code the tool can raise is documented, and every documented one is reachable.

The check is a source scan rather than a run: a code behind a path no fixture reaches is still a code
a user can hit, and a documented remedy for a code nobody raises is a lie that never gets corrected.
"""

from __future__ import annotations

import io
import os
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout

from support import C, G, TOOL, nearest


class Coverage(unittest.TestCase):
    def raised(self):
        found = set()
        for name in ("gen", "model", "emit", "manifest", "sqltypes", "diagnostics"):
            with open(os.path.join(TOOL, f"{name}.py"), encoding="utf-8") as handle:
                found |= set(re.findall(r'\.(?:error|warning|info)\("([a-z0-9_]+)"',
                                        handle.read()))
        return found

    def test_every_raised_code_has_a_remedy(self):
        missing = sorted(self.raised() - set(C.all_codes()))
        self.assertEqual(missing, [], f"undocumented: {', '.join(missing)}")

    def test_no_documented_code_is_unreachable(self):
        stale = sorted(set(C.all_codes()) - self.raised())
        self.assertEqual(stale, [], f"document but never raised: {', '.join(stale)}")

    def test_each_remedy_is_a_sentence_about_what_to_change(self):
        for code, text in sorted(C.all_codes().items()):
            self.assertTrue(text, code)
            self.assertLess(len(text), 220, code)
            self.assertNotIn("\n", text, code)

    def test_summary_answers_only_known_codes(self):
        self.assertIn("FROM scope", C.summary("unknown_column"))
        self.assertIsNone(C.summary("no_such_code"))

    def test_the_categories_add_up(self):
        self.assertEqual(len(C.all_codes()), len(C.LOADING))


class Explaining(unittest.TestCase):
    def run_explain(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = G.main(["explain", *args])
        return rc, out.getvalue()

    def test_naming_a_code_prints_its_remedy(self):
        rc, text = self.run_explain("unknown_column")
        self.assertEqual(rc, 0)
        self.assertEqual(text.splitlines()[0], "unknown_column")
        self.assertIn(C.summary("unknown_column"), text)

    def test_listing_prints_every_code_once(self):
        rc, text = self.run_explain()
        self.assertEqual(rc, 0)
        names = {line.split(" ", 1)[0] for line in text.splitlines()}
        self.assertEqual(names, set(C.all_codes()))

    def test_an_unknown_code_is_exit_usage_and_suggests_a_real_one(self):
        rc, text = self.run_explain("unknown_coumn")
        self.assertEqual(rc, 3)
        self.assertIn("no code 'unknown_coumn'", text)
        self.assertIn("unknown_column", text)

    def test_a_code_that_looks_like_nothing_says_so_plainly(self):
        rc, text = self.run_explain("zzzzzz")
        self.assertEqual(rc, 3)
        self.assertNotIn("did you mean", text)


class Suggesting(unittest.TestCase):
    def test_close_misspellings_come_back_first(self):
        self.assertEqual(nearest("unknown_coumn", ["unknown_column", "unknown_table_alias"])[0],
                         "unknown_column")

    def test_a_distant_name_is_not_offered(self):
        self.assertEqual(nearest("zzz", ["unknown_column"]), [])

    def test_the_shortlist_is_capped(self):
        options = [f"bad_{c}" for c in "abcdefghijklmnop"]
        self.assertEqual(len(nearest("bad_a", options, limit=3)), 3)


if __name__ == "__main__":
    unittest.main()
