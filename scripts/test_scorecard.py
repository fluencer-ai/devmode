#!/usr/bin/env python3
"""Tests for scripts/scorecard.py: the per-phase self-score history.

The script keeps .devmode/scorecard.json in the cwd, so each test runs it as a
subprocess inside a temp project and checks the exit code and the file bytes.

Run: python3 scripts/test_scorecard.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "scorecard.py")

GOOD = {"phase": "Align", "scores": {c: {"score": 8, "note": "ok"} for c in
                                     ("correctness", "design", "testing", "safety", "clarity")}}


class ScorecardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.history = os.path.join(self.dir, ".devmode", "scorecard.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_card(self, *args, stdin=""):
        return subprocess.run([sys.executable, SCRIPT, *args], input=stdin, cwd=self.dir,
                              capture_output=True, text=True)

    def read_history(self):
        with open(self.history, encoding="utf-8") as fh:
            return fh.read()

    def test_good_entry_is_saved_and_rendered(self):
        proc = self.run_card(stdin=json.dumps(GOOD))
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("8.0/10", proc.stdout)
        self.assertEqual(1, len(json.loads(self.read_history())))

    def write_history(self, hist):
        os.makedirs(os.path.dirname(self.history), exist_ok=True)
        with open(self.history, "w", encoding="utf-8") as fh:
            json.dump(hist, fh)

    def test_an_old_history_with_bare_scores_still_renders(self):
        # Older scorecards wrote {"correctness": 8}; reading them must not crash
        # --final or the comparison drawn when a new phase is recorded.
        legacy = [{"phase": "Align", "scores": {"correctness": 8, "design": "x"}},
                  "not an entry", {"phase": "Language"}]
        self.write_history(legacy)
        proc = self.run_card("--final")
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("Align n/a", proc.stdout, "an unreadable phase is not shown as a zero")
        self.assertNotIn("Align 0.0", proc.stdout)
        proc = self.run_card(stdin=json.dumps(GOOD))
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        saved = json.loads(self.read_history())
        self.assertEqual(legacy, saved[:3], "old entries are kept as they were")
        self.assertEqual(GOOD, saved[3])

    def test_malformed_scores_are_refused_and_not_saved(self):
        self.run_card(stdin=json.dumps(GOOD))
        before = self.read_history()
        for bad in ({"scores": {"correctness": 8}},
                    {"scores": {"correctness": {"score": 11}}},
                    {"scores": {"correctness": {"score": "8"}}},
                    {"scores": []},
                    ["not", "an", "object"]):
            with self.subTest(bad=bad):
                proc = self.run_card(stdin=json.dumps(bad))
                self.assertEqual(1, proc.returncode)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertEqual(before, self.read_history())

    def test_corrupt_history_is_not_overwritten(self):
        os.makedirs(os.path.dirname(self.history))
        with open(self.history, "w", encoding="utf-8") as fh:
            fh.write('[{"phase": "Align", "scores": {}}, {"pha')
        proc = self.run_card(stdin=json.dumps(GOOD))
        self.assertNotEqual(0, proc.returncode)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual('[{"phase": "Align", "scores": {}}, {"pha', self.read_history())

    def test_final_without_history_and_reset(self):
        self.assertIn("No scorecard history", self.run_card("--final").stdout)
        self.run_card(stdin=json.dumps(GOOD))
        self.assertEqual(0, self.run_card("--reset").returncode)
        self.assertFalse(os.path.exists(self.history))

    def test_delta_against_the_previous_phase(self):
        self.run_card(stdin=json.dumps(GOOD))
        nxt = json.loads(json.dumps(GOOD))
        nxt["phase"] = "Specify"
        nxt["scores"]["testing"]["score"] = 9
        self.assertIn("+1", self.run_card(stdin=json.dumps(nxt)).stdout)


if __name__ == "__main__":
    unittest.main()
