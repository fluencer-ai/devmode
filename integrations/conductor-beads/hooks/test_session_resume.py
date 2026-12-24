"""Tests for session_resume.py: the SessionStart hook that prints a compact
warm-resume hint from .devmode/scorecard.json, and FAILS OPEN (prints nothing,
exit 0) on any missing or malformed input.

It reads `$CLAUDE_PROJECT_DIR/.devmode/scorecard.json` (a list of phase entries)
and emits the hint to stdout. So we drive it as a black box: point
CLAUDE_PROJECT_DIR at a crafted project dir and assert the hint shape on a good
scorecard, and silence on bad/absent state.

Run:  python3 -m unittest test_session_resume   (from this directory)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "session_resume.py")


def entry(phase, scores=None, summary=None, recommendations=None):
    e = {"phase": phase}
    if scores:
        e["scores"] = {k: {"score": v} for k, v in scores.items()}
    if summary:
        e["summary"] = summary
    if recommendations:
        e["recommendations"] = recommendations
    return e


FULL_SCORES = {"correctness": 8, "design": 7, "testing": 9, "safety": 8, "clarity": 8}  # avg 8.0


class SessionResumeTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def write_scorecard(self, content):
        d = os.path.join(self.root, ".devmode")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "scorecard.json"), "w", encoding="utf-8") as fh:
            fh.write(content if isinstance(content, str) else json.dumps(content))

    def add_track(self, name):
        d = os.path.join(self.root, "conductor", "tracks", name)
        os.makedirs(d)
        with open(os.path.join(d, "spec.md"), "w") as fh:
            fh.write("# spec")

    def run_hook(self):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.root)
        return subprocess.run([sys.executable, HOOK], input="",
                              capture_output=True, text=True, env=env)

    def assertSilent(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "",
                         f"fail-open expected (no output), got: {proc.stdout!r}")

    # --- the happy path: full hint shape ---
    def test_full_hint_shape(self):
        self.write_scorecard([entry(
            "Implement", scores=FULL_SCORES, summary="login core landed",
            recommendations={"correctness": "add a negative-path test"},
        )])
        self.add_track("auth-login")
        proc = self.run_hook()
        out = proc.stdout
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("[devmode] Warm resume", out)
        self.assertIn("Last phase: Implement", out)
        self.assertIn("(8.0/10)", out)
        self.assertIn("login core landed", out)
        self.assertIn("Active track: auth-login", out)
        self.assertIn("Next (correctness): add a negative-path test", out)
        self.assertIn("Full picture", out)

    def test_uses_last_entry(self):
        self.write_scorecard([
            entry("Align", summary="old phase"),
            entry("Refactor", scores={k: 6 for k in FULL_SCORES}, summary="newest phase"),
        ])
        out = self.run_hook().stdout
        self.assertIn("Last phase: Refactor", out)
        self.assertIn("newest phase", out)
        self.assertIn("(6.0/10)", out)
        self.assertNotIn("old phase", out)

    def test_partial_scores_average_present_only(self):
        # _overall must average only the criteria present, not divide by five.
        self.write_scorecard([entry("Architect", scores={"correctness": 10, "design": 5})])
        out = self.run_hook().stdout
        self.assertIn("Last phase: Architect (7.5/10)", out)

    def test_entry_without_scores_omits_score(self):
        self.write_scorecard([entry("Align")])
        out = self.run_hook().stdout
        self.assertIn("Last phase: Align", out)
        self.assertNotIn("/10)", out)
        self.assertIn("Full picture", out)

    def test_minimal_entry_skips_track_and_next(self):
        self.write_scorecard([entry("Specify", scores={k: 7 for k in FULL_SCORES})])
        out = self.run_hook().stdout
        self.assertIn("Last phase: Specify (7.0/10)", out)
        self.assertNotIn("Active track", out)
        self.assertNotIn("Next (", out)
        self.assertIn("Full picture", out)

    # --- fail-open: missing / malformed / empty state prints nothing ---
    def test_fail_open_missing_scorecard(self):
        # no .devmode/scorecard.json at all
        self.assertSilent(self.run_hook())

    def test_fail_open_malformed_json(self):
        self.write_scorecard("not valid json {{{")
        self.assertSilent(self.run_hook())

    def test_empty_list_prints_nothing(self):
        self.write_scorecard([])
        self.assertSilent(self.run_hook())



def load(name):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GOOD = entry("Implement", scores=FULL_SCORES, summary="login core landed",
             recommendations={"design": "split the parser"})
# Good, empty and badly shaped scorecards: both warm-resume copies must agree.
SCORECARDS = [
    [GOOD],
    [entry("Align", summary="old"), entry("Refactor", scores={"testing": 6})],
    [entry("Align")],
    [],
    {"not": "a list"},
    [1, 2],
    [GOOD, "last is not a dict"],
    [{"phase": "Align", "scores": []}],
    [{"phase": "Align", "scores": None}],
    [{"phase": "Align", "scores": "design"}],
    [{"phase": "Align", "scores": {"correctness": 8}}],
    [{"phase": "Align", "scores": {"correctness": {"score": "8"}, "design": {"score": 6}}}],
    [{"phase": "Align", "scores": {"correctness": {"score": True}, "design": {}}}],
    [{"phase": "Align", "recommendations": ["not", "a", "dict"]}],
    [{"phase": "Align", "recommendations": "fix it"}],
    [{"summary": "no phase", "recommendations": {"safety": "pin deps"}}],
    "not valid json {{{",
    None,  # no scorecard file at all
]


class WarmResumeParityTest(unittest.TestCase):
    """session_resume.py (Claude) and codex_hooks.py (Codex) each carry the
    warm-resume block, since they install to different dirs. Pin them to one
    behavior: the same lines for the same scorecard, good or bad."""

    def setUp(self):
        if not os.path.isfile(os.path.join(HERE, "codex_hooks.py")):
            self.skipTest("codex_hooks.py is not next to this hook")
        self.claude, self.codex = load("session_resume"), load("codex_hooks")

    def lines(self, root):
        try:
            claude = self.claude.resume_block(root)
        except Exception as exc:
            claude = f"raised {exc!r}"
        try:
            codex = self.codex._warm_resume(root).splitlines()
        except Exception as exc:
            codex = f"raised {exc!r}"
        return claude, codex

    def test_same_lines_for_the_same_scorecard(self):
        for card in SCORECARDS:
            with self.subTest(card=card):
                root = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, root, True)
                if card is not None:
                    os.makedirs(os.path.join(root, ".devmode"))
                    with open(os.path.join(root, ".devmode", "scorecard.json"), "w") as fh:
                        fh.write(card if isinstance(card, str) else json.dumps(card))
                d = os.path.join(root, "conductor", "tracks", "auth-login")
                os.makedirs(d)
                open(os.path.join(d, "spec.md"), "w").close()
                claude, codex = self.lines(root)
                self.assertIsInstance(claude, list)
                self.assertEqual(claude, codex)

    def test_a_bad_field_drops_only_that_field(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, ".devmode"))
        with open(os.path.join(root, ".devmode", "scorecard.json"), "w") as fh:
            json.dump([{"phase": "Align", "summary": "s",
                        "scores": {"correctness": 8, "design": {"score": 6}},
                        "recommendations": "fix it"}], fh)
        claude, codex = self.lines(root)
        self.assertEqual(claude[1], "  \u2022 Last phase: Align (6.0/10): s")
        self.assertEqual(claude, codex)


class MemoryPrimeTest(unittest.TestCase):
    """The hook also prints the memory block when .devmode/memory.py is present."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.home = tempfile.mkdtemp()
        d = os.path.join(self.root, ".devmode")
        os.makedirs(d)
        src = os.path.join(HERE, "..", "..", "..", "scripts", "memory.py")
        shutil.copy(src, os.path.join(d, "memory.py"))
        self.env = dict(os.environ, CLAUDE_PROJECT_DIR=self.root, DEVMODE_HOME=self.home,
                        DEVMODE_MEMORY_NO_BD="1")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.home, ignore_errors=True)

    def hook(self):
        return subprocess.run([sys.executable, HOOK], input="", capture_output=True,
                              text=True, env=self.env)

    def test_prints_memory_without_a_scorecard(self):
        subprocess.run([sys.executable, os.path.join(self.root, ".devmode", "memory.py"), "add",
                        "Reply in PT-BR", "--kind", "preference", "--scope", "global",
                        "--root", self.root], env=self.env, check=True, capture_output=True)
        out = self.hook()
        self.assertEqual(out.returncode, 0)
        self.assertIn("Reply in PT-BR", out.stdout)
        self.assertNotIn("Warm resume", out.stdout)

    def _write(self, kind, texts):
        os.makedirs(os.path.join(self.root, ".beads"), exist_ok=True)
        with open(os.path.join(self.root, ".beads", "memories.jsonl"), "a", encoding="utf-8") as fh:
            for i, text in enumerate(texts):
                fh.write(json.dumps({"v": 1, "id": f"m-{kind}{i}", "ts": f"2026-11-01T00:00:{i:02d}Z",
                                     "scope": "project", "kind": kind, "text": text}) + "\n")

    def test_every_rule_is_shown_and_the_facts_left_out_are_counted(self):
        self._write("decision", [f"decision number {i} " + "z" * 200 for i in range(20)])
        self._write("fact", [f"fact number {i}" for i in range(7)])
        out = self.hook().stdout
        self.assertEqual(20, out.count("[decision] decision number"))
        self.assertIn("7 facts not shown", out)

    def test_the_whole_hook_output_fits_what_claude_code_accepts(self):
        with open(os.path.join(self.root, ".devmode", "scorecard.json"), "w") as fh:
            json.dump([{"phase": "Review", "summary": "s" * 3000}], fh)
        self._write("decision", [f"decision number {i} " + "z" * 500 for i in range(50)])
        out = self.hook().stdout
        self.assertLessEqual(len(out), 10000)  # past this Claude Code hands over a 2,000-character preview
        self.assertIn("Warm resume", out)
        self.assertIn("decision number 49 ", out)
        self.assertRegex(out, r"\d+ more rules .*memory\.py prime")

    def test_never_runs_a_foreign_memory_py(self):
        marker = os.path.join(self.root, "ran")
        with open(os.path.join(self.root, ".devmode", "memory.py"), "w") as fh:
            fh.write(f"open({marker!r}, 'w').write('x')\nprint('[devmode] Memory: fake')\n")
        out = self.hook()
        self.assertEqual(out.returncode, 0)
        self.assertFalse(os.path.exists(marker))
        self.assertNotIn("fake", out.stdout)

    def test_a_bad_scorecard_does_not_hide_the_memory(self):
        subprocess.run([sys.executable, os.path.join(self.root, ".devmode", "memory.py"), "add",
                        "Reply in PT-BR", "--kind", "preference", "--scope", "global",
                        "--root", self.root], env=self.env, check=True, capture_output=True)
        for bad in ('[{"phase": "Align", "scores": {"correctness": 8}}]', '{"not": "a list"}', "[1, 2]"):
            with self.subTest(bad=bad):
                with open(os.path.join(self.root, ".devmode", "scorecard.json"), "w") as fh:
                    fh.write(bad)
                out = self.hook()
                self.assertEqual(out.returncode, 0)
                self.assertIn("Reply in PT-BR", out.stdout)

    def test_silent_with_empty_memory(self):
        self.assertEqual(self.hook().stdout, "")

if __name__ == "__main__":
    unittest.main()
