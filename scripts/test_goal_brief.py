#!/usr/bin/env python3
"""Tests for scripts/goal_brief.py: the /goal and /plan brief under a char budget.

The CLI (`check`, `scaffold`) runs as a subprocess in a temp dir and is judged by
exit code and output; the pure helpers (build_brief and the markdown readers)
are called directly.

Run: python3 scripts/test_goal_brief.py
"""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "goal_brief.py")
sys.path.insert(0, HERE)
import goal_brief  # noqa: E402

SPEC = """# Spec: Login rate limit

Some prose that is not a bullet.

## Acceptance criteria
- Five failed logins lock the account for 15 minutes
- A locked account returns 429

## Testing strategy
- unit test the counter
- integration test the 429
"""


def spec_with_acs(n: int) -> str:
    acs = "\n".join(f"- criterion number {i} with some words to take room" for i in range(n))
    return f"# Spec: Many criteria\n\n## Acceptance criteria\n{acs}\n"


class GoalBriefCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def run_cli(self, *args, stdin=""):
        return subprocess.run([sys.executable, SCRIPT, *args], input=stdin, cwd=self.dir,
                              capture_output=True, text=True, encoding="utf-8")

    def assertClean(self, proc):
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("Traceback", proc.stdout)

    # check -----------------------------------------------------------------

    def test_check_passes_under_and_at_the_budget(self):
        for text in ("x" * 10, "x" * 3800):
            with self.subTest(n=len(text)):
                proc = self.run_cli("check", self.write("brief.txt", text))
                self.assertEqual(0, proc.returncode, proc.stderr)
                self.assertIn(f"{len(text)}/3800 chars: PASS", proc.stdout)

    def test_check_fails_over_the_budget(self):
        proc = self.run_cli("check", self.write("brief.txt", "x" * 3801))
        self.assertEqual(1, proc.returncode)
        self.assertIn("3801/3800 chars: OVER by 1", proc.stdout)

    def test_check_reads_stdin_and_honours_budget_flag(self):
        self.assertEqual(0, self.run_cli("check", "--budget", "5", stdin="12345").returncode)
        proc = self.run_cli("check", "--budget", "5", stdin="123456")
        self.assertEqual(1, proc.returncode)
        self.assertIn("6/5 chars: OVER by 1", proc.stdout)

    def test_budget_counts_characters_not_bytes(self):
        # 3800 two-byte characters: 7600 bytes, but exactly at the char budget.
        text = "é" * 3800
        self.assertEqual(7600, len(text.encode("utf-8")))
        proc = self.run_cli("check", self.write("brief.txt", text))
        self.assertEqual(0, proc.returncode, proc.stdout)
        self.assertIn("3800/3800 chars: PASS", proc.stdout)

    def test_non_positive_budget_is_refused(self):
        for budget in ("0", "-1"):
            with self.subTest(budget=budget):
                proc = self.run_cli("check", "--budget", budget, stdin="x")
                self.assertEqual(2, proc.returncode)
                self.assertIn("budget must be greater than zero", proc.stderr)
                self.assertClean(proc)

    # bad input -------------------------------------------------------------

    def test_missing_files_fail_cleanly(self):
        spec = self.write("spec.md", SPEC)
        cases = {
            ("check", "nope.txt"): "brief file not found",
            ("scaffold", "nope.md"): "spec file not found",
            ("scaffold", spec, "--plan", "nope.md"): "plan file not found",
        }
        for args, message in cases.items():
            with self.subTest(args=args):
                proc = self.run_cli(*args)
                self.assertEqual(2, proc.returncode)
                self.assertIn(message, proc.stderr)
                self.assertClean(proc)

    def test_directory_instead_of_file_fails_cleanly(self):
        proc = self.run_cli("check", self.dir)
        self.assertEqual(2, proc.returncode)
        self.assertIn("cannot read brief file", proc.stderr)
        self.assertClean(proc)

    def test_non_utf8_files_fail_cleanly(self):
        path = os.path.join(self.dir, "latin1.md")
        with open(path, "wb") as fh:
            fh.write(b"# Spec: caf\xe9\n\xff\xfe\n")
        spec = self.write("spec.md", SPEC)
        for args, label in ((("check", path), "brief file"),
                            (("scaffold", path), "spec file"),
                            (("scaffold", spec, "--plan", path), "plan file")):
            with self.subTest(args=args):
                proc = self.run_cli(*args)
                self.assertEqual(2, proc.returncode, proc.stderr)
                self.assertIn(f"cannot read {label}", proc.stderr)
                self.assertClean(proc)

    def test_scaffold_without_a_spec_fails_cleanly(self):
        proc = self.run_cli("scaffold")
        self.assertEqual(2, proc.returncode)
        self.assertIn("scaffold needs a spec file", proc.stderr)
        self.assertClean(proc)

    def test_unknown_mode_and_kind_are_usage_errors(self):
        for args in (("bogus",), ("scaffold", "spec.md", "--kind", "ship")):
            with self.subTest(args=args):
                proc = self.run_cli(*args)
                self.assertEqual(2, proc.returncode)
                self.assertIn("invalid choice", proc.stderr)
                self.assertClean(proc)

    def test_empty_spec_is_refused(self):
        # An empty or whitespace-only spec has nothing to point at: refuse it
        # (exit 2, one line on stderr, nothing on stdout) instead of emitting a
        # generic brief that reads as a vague wish.
        for name, text in (("empty.md", ""), ("blank.md", "  \n\t\n\n")):
            with self.subTest(spec=name):
                path = self.write(name, text)
                proc = self.run_cli("scaffold", path)
                self.assertEqual(2, proc.returncode, proc.stdout)
                self.assertEqual("", proc.stdout)
                self.assertEqual(1, len(proc.stderr.strip().splitlines()), proc.stderr)
                self.assertIn(f"spec file is empty: {path}", proc.stderr)
                self.assertClean(proc)

    def test_empty_spec_is_refused_even_with_a_plan(self):
        plan = self.write("plan.md", "1. a step\n")
        proc = self.run_cli("scaffold", self.write("empty.md", "\n"), "--plan", plan)
        self.assertEqual(2, proc.returncode, proc.stdout)
        self.assertEqual("", proc.stdout)
        self.assertIn("spec file is empty", proc.stderr)

    # scaffold --------------------------------------------------------------

    def test_scaffold_emits_a_goal_command_with_the_spec_detail(self):
        spec = self.write("spec.md", SPEC)
        proc = self.run_cli("scaffold", spec)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("/goal GOAL: Login rate limit", proc.stdout)
        self.assertIn(f"Read `{spec}` IN FULL", proc.stdout)
        self.assertIn("- A locked account returns 429", proc.stdout)
        self.assertIn("Tests: unit test the counter; integration test the 429", proc.stdout)
        self.assertNotIn("not a bullet", proc.stdout)
        self.assertIn("within budget", proc.stdout)

    def test_scaffold_plan_kind_and_ref(self):
        spec = self.write("spec.md", SPEC)
        proc = self.run_cli("scaffold", spec, "--kind", "plan", "--ref", "conductor/x/spec.md")
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("/plan PLAN: Login rate limit", proc.stdout)
        self.assertIn("produce a phased plan", proc.stdout)
        self.assertIn("Plan the objective per `conductor/x/spec.md`", proc.stdout)
        self.assertNotIn(spec, proc.stdout)

    def test_scaffold_includes_plan_steps(self):
        spec = self.write("spec.md", SPEC)
        plan = self.write("plan.md", "# Plan\n1. Add the counter\n2) Wire the 429\n- [ ] Ship\n")
        proc = self.run_cli("scaffold", spec, "--plan", plan)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("Plan details:\n- Add the counter\n- Wire the 429\n- [ ] Ship", proc.stdout)

    def test_scaffold_with_200_acs_falls_back_to_a_pointer(self):
        proc = self.run_cli("scaffold", self.write("spec.md", spec_with_acs(200)))
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("Acceptance criteria: 200 items; see `", proc.stdout)
        self.assertNotIn("criterion number 0", proc.stdout)
        self.assertIn("within budget", proc.stdout)

    def test_scaffold_exits_1_when_even_the_pointer_is_over(self):
        proc = self.run_cli("scaffold", self.write("spec.md", SPEC), "--budget", "100")
        self.assertEqual(1, proc.returncode)
        self.assertIn("OVER by", proc.stdout)
        self.assertIn("even the pointer-only brief exceeds the budget", proc.stderr)
        self.assertClean(proc)


class BuildBriefTest(unittest.TestCase):
    def test_title_strips_spec_and_plan_prefix(self):
        self.assertEqual("Login rate limit", goal_brief._title(SPEC))
        self.assertEqual("Rollout", goal_brief._title("# plan: Rollout\n"))
        self.assertEqual("the objective", goal_brief._title("no heading here\n## Sub\n"))

    def test_section_returns_bullets_under_the_matching_heading_only(self):
        self.assertEqual(
            ["Five failed logins lock the account for 15 minutes", "A locked account returns 429"],
            goal_brief._section(SPEC, "acceptance criteria"),
        )
        self.assertEqual([], goal_brief._section(SPEC, "rollout"))

    def test_plan_steps_accept_bullets_and_numbers(self):
        self.assertEqual(["a", "b", "c"], goal_brief._plan_steps("- a\n1. b\n* c\nprose\n"))

    def test_fitting_brief_keeps_every_block(self):
        brief, ok = goal_brief.build_brief(SPEC, "s.md", "goal", 3800, "- step one\n")
        self.assertTrue(ok)
        self.assertLessEqual(len(brief), 3800)
        for part in ("A locked account returns 429", "- step one", "Tests: unit test"):
            self.assertIn(part, brief)

    def test_tests_block_is_dropped_before_the_criteria(self):
        full, _ = goal_brief.build_brief(SPEC, "s.md", "goal", 3800)
        without_tests = full.replace("\n\nTests: unit test the counter; integration test the 429", "")
        brief, ok = goal_brief.build_brief(SPEC, "s.md", "goal", len(without_tests) + 2)
        self.assertTrue(ok)
        self.assertIn("A locked account returns 429", brief)
        self.assertNotIn("Tests:", brief)

    def test_long_plan_is_summarized_to_a_count(self):
        plan = "\n".join(f"- step {i} with plenty of words to fill the budget" for i in range(200))
        brief, ok = goal_brief.build_brief(SPEC, "s.md", "goal", 3800, plan)
        self.assertTrue(ok)
        self.assertIn("Plan: 200 steps; read the supplied plan file in full.", brief)
        self.assertIn("Acceptance criteria: 2 items; see `s.md`.", brief)
        self.assertLessEqual(len(brief), 3800)

    def test_pointer_over_budget_reports_not_ok(self):
        brief, ok = goal_brief.build_brief(spec_with_acs(200), "s.md", "goal", 50)
        self.assertFalse(ok)
        self.assertIn("Acceptance criteria: 200 items", brief)


if __name__ == "__main__":
    unittest.main()
