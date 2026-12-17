"""Tests for devmode_phase_gate.py: the Stop hook that enforces the devmode
ceremony. Two behaviors, both keyed off the transcript:

  1) DASHBOARD AUTO-REFRESH: a pure side effect that must NEVER block.
  2) ORCHESTRATOR DELEGATION: blocks ending a FULL `/devmode` turn (a
     phase-driving mode, including blank resume/start/adopt/lean idea)
     that never spawned the `devmode-orchestrator` subagent. Override: DEVMODE-OK.

Like verify_gate, this is an I/O script, so we drive it as a black box: crafted
stdin (`transcript_path`, `cwd`) + crafted JSONL transcript via subprocess, and
assert block-vs-allow, mode recognition, the override, and that the dashboard
refresh path never raises a block.

Run:  python3 -m unittest test_devmode_phase_gate   (from this directory)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "devmode_phase_gate.py")


def user(text):
    """A real user prompt (string content, as Claude Code records slash commands)."""
    return {"type": "user", "message": {"role": "user", "content": text}}


def assistant(*blocks):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}


def devmode_cmd(args):
    """The command-tag form of a /devmode invocation with the given args."""
    return f"<command-name>/devmode</command-name>\n<command-args>{args}</command-args>"


def orchestrator_spawn():
    return {"type": "tool_use", "name": "Task",
            "input": {"subagent_type": "devmode-orchestrator", "prompt": "drive the phase"}}


def text_block(s):
    return {"type": "text", "text": s}


class PhaseGateTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env_extra = {}

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_gate(self, transcript, cwd=None, stdin_extra=None):
        stdin = {"cwd": cwd or self.dir}
        if transcript is not None:
            tpath = os.path.join(self.dir, "transcript.jsonl")
            with open(tpath, "w", encoding="utf-8") as fh:
                for entry in transcript:
                    fh.write(json.dumps(entry) + "\n")
            stdin["transcript_path"] = tpath
        if stdin_extra:
            stdin.update(stdin_extra)
        env = dict(os.environ)
        env.pop("CLAUDE_PROJECT_DIR", None)
        env.update(self.env_extra)
        return subprocess.run([sys.executable, HOOK], input=json.dumps(stdin),
                              capture_output=True, text=True, env=env)

    def make_project(self, name, dashboard_body):
        """A project dir with .devmode/scorecard.json + a stand-in dashboard.py."""
        proj = os.path.join(self.dir, name)
        os.makedirs(os.path.join(proj, ".devmode"))
        with open(os.path.join(proj, ".devmode", "scorecard.json"), "w") as fh:
            fh.write("[]")
        with open(os.path.join(proj, ".devmode", "dashboard.py"), "w") as fh:
            fh.write(dashboard_body)
        return proj

    def assertBlocked(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.strip(), "expected a block payload on stdout")
        self.assertEqual(json.loads(proc.stdout)["decision"], "block")

    def assertAllowed(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "",
                         f"expected no output (allow), got: {proc.stdout!r}")

    # --- block: a full /devmode turn with no orchestrator delegation ---
    def test_full_devmode_without_orchestrator_blocks(self):
        proc = self.run_gate([user(devmode_cmd("build a login form"))])
        self.assertBlocked(proc)

    def test_raw_input_full_form_blocks(self):
        # the other recognized form: the injected guided-mode body + "Raw input: **...**".
        body = "/devmode: guided mode\nRaw input: **build a dashboard**"
        proc = self.run_gate([user(body)])
        self.assertBlocked(proc)

    def test_raw_input_form_from_an_older_command_still_blocks(self):
        # projects installed before the heading changed carry a dash there.
        body = "/devmode \u2014 guided mode\nRaw input: **build a dashboard**"
        proc = self.run_gate([user(body)])
        self.assertBlocked(proc)

    # --- allow: the orchestrator was spawned in the same turn ---
    def test_full_devmode_with_orchestrator_allows(self):
        proc = self.run_gate([
            user(devmode_cmd("build a login form")),
            assistant(orchestrator_spawn()),
        ])
        self.assertAllowed(proc)

    # --- allow: DEVMODE-OK override ---
    def test_devmode_ok_override_allows(self):
        proc = self.run_gate([
            user(devmode_cmd("build a login form")),
            assistant(text_block("Just answered a quick question. DEVMODE-OK: pure Q&A turn")),
        ])
        self.assertAllowed(proc)

    # --- block: every phase-driving mode delegates before the turn ends ---
    def test_phase_driving_modes_block_without_orchestrator(self):
        for args in ["", "lean build a thing", "adopt ./legacy", "start newproj an idea"]:
            with self.subTest(args=args):
                proc = self.run_gate([user(devmode_cmd(args))])
                self.assertBlocked(proc)

    # --- allow: inline modes run without the orchestrator ---
    def test_nonfull_modes_allow(self):
        for args in ["c just an ops comment", "do add a health endpoint",
                     "wiki start ./kb", "update ./proj", "goal ship it",
                     "plan the thing", "lean goal ship it", "lean plan the thing"]:
            with self.subTest(args=args):
                proc = self.run_gate([user(devmode_cmd(args))])
                self.assertAllowed(proc)

    # --- allow: not a /devmode turn at all ---
    def test_non_devmode_turn_allows(self):
        proc = self.run_gate([user("hey, can you explain this function?")])
        self.assertAllowed(proc)

    # --- loop guard & robustness: always allow ---
    def test_stop_hook_active_allows(self):
        proc = self.run_gate([user(devmode_cmd("build a login form"))],
                             stdin_extra={"stop_hook_active": True})
        self.assertAllowed(proc)

    def test_json_that_is_not_an_object_allows(self):
        for raw in ("null", "[]", "3"):
            with self.subTest(raw=raw):
                proc = subprocess.run([sys.executable, HOOK], input=raw, capture_output=True, text=True)
                self.assertAllowed(proc)

    def test_odd_transcript_lines_never_crash(self):
        tpath = os.path.join(self.dir, "odd.jsonl")
        with open(tpath, "w", encoding="utf-8") as fh:
            fh.write("null\n[1, 2]\n7\n" + json.dumps({"message": "plain"}) + "\n")
        proc = subprocess.run([sys.executable, HOOK], input=json.dumps({"transcript_path": tpath, "cwd": self.dir}),
                              capture_output=True, text=True)
        self.assertAllowed(proc)

    def test_malformed_stdin_allows(self):
        proc = subprocess.run([sys.executable, HOOK], input="not json{",
                              capture_output=True, text=True)
        self.assertAllowed(proc)

    # --- dashboard refresh: a side effect that must NEVER block ---
    def test_dashboard_refresh_runs_and_never_blocks(self):
        proj = self.make_project(
            "proj_ok",
            "import os, sys\n"
            "open(os.path.join(sys.argv[1], 'devmode-dashboard.html'), 'w').write('ok')\n",
        )
        # a plain, non-devmode turn: refresh fires purely as a side effect.
        proc = self.run_gate([user("just chatting")], cwd=proj)
        self.assertAllowed(proc)
        self.assertTrue(os.path.isfile(os.path.join(proj, "devmode-dashboard.html")),
                        "dashboard refresh should have produced the html artifact")

    def test_dashboard_refresh_failure_never_blocks(self):
        # a dashboard.py that crashes must be swallowed: the gate still allows.
        proj = self.make_project("proj_boom", "import sys\nsys.exit(2)\n")
        proc = self.run_gate([user("just chatting")], cwd=proj)
        self.assertAllowed(proc)

    def test_dashboard_refresh_runs_even_when_turn_blocks(self):
        # refresh (enforcement #1) is independent of delegation (enforcement #2):
        # a full /devmode turn with no orchestrator still blocks, AND the dashboard
        # is refreshed first; the block is about delegation, not the refresh.
        proj = self.make_project(
            "proj_block",
            "import os, sys\n"
            "open(os.path.join(sys.argv[1], 'devmode-dashboard.html'), 'w').write('ok')\n",
        )
        proc = self.run_gate([user(devmode_cmd("build a login form"))], cwd=proj)
        self.assertBlocked(proc)
        self.assertTrue(os.path.isfile(os.path.join(proj, "devmode-dashboard.html")),
                        "dashboard should refresh even on a turn that ends up blocked")

    WRITES_HTML = ("import os, sys\n"
                   "open(os.path.join(sys.argv[1], 'devmode-dashboard.html'), 'w').write('ok')\n")

    def touched(self, proj):
        """A turn whose only trace of the project is a Read of its scorecard."""
        path = os.path.join(proj, ".devmode", "scorecard.json")
        return [user("look at the score"),
                assistant({"type": "tool_use", "name": "Read", "input": {"file_path": path}})]

    def test_dashboard_of_a_folder_outside_the_session_is_never_run(self):
        # Reading a cloned repo's .devmode/ must not run its dashboard.py:
        # that would be code from outside the session, run with no prompt.
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside, True)
        self.dir, home = outside, self.dir
        proj = self.make_project("cloned", self.WRITES_HTML)
        self.dir = home
        session = os.path.join(self.dir, "session")
        os.makedirs(session)
        proc = self.run_gate(self.touched(proj), cwd=session)
        self.assertAllowed(proc)
        self.assertFalse(os.path.exists(os.path.join(proj, "devmode-dashboard.html")),
                         "a dashboard.py outside cwd and CLAUDE_PROJECT_DIR must not run")

    def test_a_session_root_that_is_not_a_project_trusts_nothing_below(self):
        # A session opened in a plain folder (home, ~/Projects, /) holds clones
        # the agent may only read: none of them gets to run its dashboard.py.
        proj = self.make_project(os.path.join("clones", "repo"), self.WRITES_HTML)
        proc = self.run_gate(self.touched(proj), cwd=self.dir)
        self.assertAllowed(proc)
        self.assertFalse(os.path.exists(os.path.join(proj, "devmode-dashboard.html")))

    def test_root_and_home_are_never_a_session_root(self):
        sys.path.insert(0, HERE)
        try:
            import devmode_phase_gate as gate
        finally:
            sys.path.remove(HERE)
        self.assertFalse(gate.inside_session(os.path.join(self.dir, "x"), os.sep))
        self.assertFalse(gate.inside_session(os.path.join(os.path.expanduser("~"), "x"),
                                             os.path.expanduser("~")))

    def test_dashboard_of_a_project_under_the_session_still_refreshes(self):
        os.makedirs(os.path.join(self.dir, ".git"))  # the session root is a repo
        proj = self.make_project(os.path.join("workspaces", "exp"), self.WRITES_HTML)
        proc = self.run_gate(self.touched(proj), cwd=self.dir)
        self.assertAllowed(proc)
        self.assertTrue(os.path.isfile(os.path.join(proj, "devmode-dashboard.html")))

    def test_dashboard_under_claude_project_dir_refreshes_from_any_cwd(self):
        proj = self.make_project("proj", self.WRITES_HTML)
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere, True)
        self.env_extra = {"CLAUDE_PROJECT_DIR": proj}
        proc = self.run_gate(self.touched(proj), cwd=elsewhere)
        self.assertAllowed(proc)
        self.assertTrue(os.path.isfile(os.path.join(proj, "devmode-dashboard.html")))

    def ran(self, command):
        """A turn whose only trace of the project is a Bash command."""
        return [user("refresh it"),
                assistant({"type": "tool_use", "name": "Bash", "input": {"command": command}})]

    def run_from_outside(self, proj, command):
        # cwd holds no .devmode and the project sits under CLAUDE_PROJECT_DIR,
        # so only the path inside the Bash command can name the project. The
        # session root is a repo (.git), the only kind of root that is trusted.
        os.makedirs(os.path.join(self.dir, ".git"), exist_ok=True)
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere, True)
        self.env_extra = {"CLAUDE_PROJECT_DIR": self.dir}
        return self.run_gate(self.ran(command), cwd=elsewhere)

    def test_project_named_mid_command_in_bash_is_found(self):
        proj = self.make_project("proj", self.WRITES_HTML)
        proc = self.run_from_outside(
            proj, f"echo hi && python3 {proj}/.devmode/dashboard.py {proj}")
        self.assertAllowed(proc)
        self.assertTrue(os.path.isfile(os.path.join(proj, "devmode-dashboard.html")),
                        "the path token in the Bash command should locate the project")

    def test_quoted_project_path_with_spaces_in_bash_is_found(self):
        proj = self.make_project("my proj", self.WRITES_HTML)
        proc = self.run_from_outside(proj, f'cat "{proj}/.devmode/scorecard.json"')
        self.assertAllowed(proc)
        self.assertTrue(os.path.isfile(os.path.join(proj, "devmode-dashboard.html")),
                        "a quoted path with spaces should locate the project")


if __name__ == "__main__":
    unittest.main()
