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


if __name__ == "__main__":
    unittest.main()
