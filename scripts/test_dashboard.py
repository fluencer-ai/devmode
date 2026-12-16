#!/usr/bin/env python3
"""Tests for scripts/dashboard.py: the static HTML overview of a project.

Run: python3 scripts/test_dashboard.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dashboard  # noqa: E402
import scorecard  # noqa: E402

SCRIPT = os.path.join(HERE, "dashboard.py")


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, ".devmode"))

    def tearDown(self):
        self.tmp.cleanup()

    def write_history(self, hist):
        with open(os.path.join(self.root, ".devmode", "scorecard.json"), "w", encoding="utf-8") as fh:
            json.dump(hist, fh)

    def test_overall_matches_the_scorecard_for_partial_entries(self):
        scores = {"correctness": {"score": 8}, "clarity": {"score": 8}}
        self.assertEqual(scorecard.overall(scores), dashboard.overall_of({"scores": scores}))
        self.assertEqual(8.0, dashboard.overall_of({"scores": scores}))

    def test_entries_without_scores_or_with_bad_ones_still_render(self):
        self.write_history([{"phase": "Align", "scores": {"design": {"score": 7}}},
                            {"phase": "Language"},
                            {"phase": "Specify", "scores": {"design": 8}},
                            "not an entry"])
        page = dashboard.render(self.root)
        self.assertIn("<html", page)

    def test_failed_render_keeps_the_old_file(self):
        out = os.path.join(self.root, "devmode-dashboard.html")
        with open(out, "w", encoding="utf-8") as fh:
            fh.write("previous dashboard")
        real = dashboard.render
        dashboard.render = lambda root: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            with self.assertRaises(RuntimeError):
                dashboard.main([self.root])
        finally:
            dashboard.render = real
        with open(out, encoding="utf-8") as fh:
            self.assertEqual("previous dashboard", fh.read())

    def test_output_flag_is_not_taken_as_the_project(self):
        self.write_history([{"phase": "Align", "scores": {"design": {"score": 7}}}])
        out = os.path.join(self.root, "report.htm")
        proc = subprocess.run([sys.executable, SCRIPT, "-o", out], cwd=self.root,
                              capture_output=True, text=True)
        self.assertEqual(0, proc.returncode, proc.stderr)
        with open(out, encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn(os.path.basename(self.root), page)
        self.assertNotIn("devmode · report.htm", page)


if __name__ == "__main__":
    unittest.main()
