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
import importlib.util
import io
import json
import os
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "devmode_phase_gate.py")
_HOME_PATCH = None


def setUpModule():
    """Every test runs with a throwaway HOME: the gate keeps its read state under
    ~/.devmode/cache/gates, and a test must never write to the real one."""
    global _HOME_PATCH
    home = tempfile.mkdtemp()
    _HOME_PATCH = mock.patch.dict(os.environ, {"HOME": home})
    _HOME_PATCH.start()
    os.environ.pop("DEVMODE_HOME", None)
    _HOME_PATCH.home = home


def tearDownModule():
    home = _HOME_PATCH.home
    _HOME_PATCH.stop()
    shutil.rmtree(home, ignore_errors=True)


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


# --- the read state: a later stop reads only what was appended -------------------
# Each stop used to read the WHOLE transcript and keep every parsed line in memory.
# The gate now keeps what it concluded so far (line counters, flags and the project
# folders named, never conversation text) with the byte offset it reached, under
# ~/.devmode/cache/gates, and reads only the new bytes. These tests pin the cost
# (bytes read, counted by the gate itself) and that the decision, and the project
# whose dashboard would refresh, are always those of a first read of the same file.

def line(entry, ascii=True):
    return (json.dumps(entry, ensure_ascii=ascii) + "\n").encode("utf-8")


FULL = user(devmode_cmd("build a login form"))
FILLER = {"type": "user", "message": {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "f0", "content": "x" * 4000}]}}


def load_gate(path=HOOK):
    spec = importlib.util.spec_from_file_location(f"phase_gate_{random.getrandbits(48)}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ReadStateBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.home = os.path.join(self.dir, "home")
        os.makedirs(self.home)
        patch = mock.patch.dict(os.environ, {"HOME": self.home})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("CLAUDE_PROJECT_DIR", None)
        os.environ.pop("DEVMODE_HOME", None)
        self.session = os.path.join(self.dir, "session")
        os.makedirs(os.path.join(self.session, ".git"))
        self.t = os.path.join(self.dir, "transcript.jsonl")
        self.gate = load_gate()

    def project(self, name):
        proj = os.path.join(self.session, name)
        os.makedirs(os.path.join(proj, ".devmode"), exist_ok=True)
        with open(os.path.join(proj, ".devmode", "scorecard.json"), "w") as fh:
            fh.write("[]")
        return proj

    def write(self, data, mode="wb", path=None):
        with open(path or self.t, mode) as fh:
            fh.write(data)

    def stop(self, tpath=None, gate=None, cwd=None):
        """One Stop, in process: (decision, project whose dashboard would refresh).
        The decision is 'block', 'allow' or 'error' (the hook raised: no block)."""
        gate = gate or self.gate
        refreshed = []
        payload = json.dumps({"transcript_path": tpath or self.t, "cwd": cwd or self.session})
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(payload)), mock.patch.object(sys, "stdout", out), \
                mock.patch.object(gate, "refresh_dashboard", refreshed.append):
            try:
                gate.main()
            except SystemExit:
                pass
            except Exception:
                return "error", None
        return ("block" if out.getvalue().strip() else "allow"), (refreshed[0] if refreshed else None)

    def first_read(self, tpath=None, cwd=None):
        """The outcome of a stop with no saved state at all (a fresh HOME)."""
        home = tempfile.mkdtemp(dir=self.dir)
        with mock.patch.dict(os.environ, {"HOME": home}):
            return self.stop(tpath, cwd=cwd)

    def read(self, gate=None):
        """Transcript bytes the last stop read (the gate's own counter)."""
        return (gate or self.gate).STATS["bytes"]

    def cache_dir(self):
        return os.path.join(self.home, ".devmode", "cache", "gates")

    def state_files(self):
        d = self.cache_dir()
        return sorted(os.path.join(d, f) for f in os.listdir(d)) if os.path.isdir(d) else []


class ReadStateCostTest(ReadStateBase):
    def test_a_later_stop_reads_only_the_appended_bytes(self):
        self.write(line(FULL) + b"".join(line(FILLER) for _ in range(300)))
        size = os.path.getsize(self.t)
        self.assertEqual(self.stop()[0], "block")
        self.assertEqual(self.read(), size)
        new = line(assistant(orchestrator_spawn()))
        self.write(new, "ab")
        self.assertEqual(self.stop()[0], "allow")
        self.assertEqual(self.read(), len(new))
        self.assertEqual(self.stop()[0], "allow")
        self.assertEqual(self.read(), 0)

    def test_a_project_named_long_ago_still_gets_its_dashboard(self):
        proj = self.project("proj")
        elsewhere = os.path.join(self.dir, "elsewhere")
        os.makedirs(elsewhere)
        os.environ["CLAUDE_PROJECT_DIR"] = self.session
        self.write(line(user("look")) + line(assistant({"type": "tool_use", "name": "Read",
                   "input": {"file_path": os.path.join(proj, ".devmode", "scorecard.json")}})))
        self.assertEqual(self.stop(cwd=elsewhere), ("allow", proj))
        for _ in range(3):
            self.write(line(FILLER), "ab")
            self.assertEqual(self.stop(cwd=elsewhere), ("allow", proj))
            self.assertEqual(self.read(), len(line(FILLER)))

    def test_a_line_still_being_written_counts_now_and_is_read_again(self):
        whole = line(FILLER) + line(FULL)
        cut = len(line(FILLER)) + 40
        self.write(whole[:cut])
        self.assertEqual(self.stop(), self.first_read())
        self.write(whole[cut:], "ab")
        self.assertEqual(self.stop()[0], "block")
        self.assertEqual(self.read(), len(whole) - len(line(FILLER)))

    def test_a_big_transcript_costs_little_once_read(self):
        """The CPU of a later stop must be a small fraction of the first read's.
        A relative bound: the machine's load moves both runs alike."""
        import resource
        # A turn as real sessions have them: a shell command, then its output.
        heavy = line(assistant({"type": "tool_use", "name": "Bash", "input": {"command": (
            "cd /work/app && grep -rn 'pattern' src | sort | uniq -c > /tmp/out.txt; "
            "python3 -m pytest tests/unit -q --maxfail=1 && echo \"done: $(date)\" ") * 3}})) + line(
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "f1", "content": "some output line\n" * 120}]}})
        with open(self.t, "wb") as fh:
            fh.write(line(FULL))
            for _ in range(8 * 1024 * 1024 // len(heavy)):
                fh.write(heavy)

        def cpu_of_one_stop():
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            proc = subprocess.run([sys.executable, HOOK], input=json.dumps({"transcript_path": self.t, "cwd": self.dir}),
                                  capture_output=True, text=True, env=dict(os.environ), timeout=300)
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            self.assertEqual(json.loads(proc.stdout)["decision"], "block", proc.stderr)
            return (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)

        first = cpu_of_one_stop()
        self.write(line(assistant(text_block("one more turn"))), "ab")
        later = cpu_of_one_stop()
        self.assertLess(later * 4, first, f"first read {first:.2f}s of CPU, later stop {later:.2f}s")


class ReadStateTrustTest(ReadStateBase):
    def big(self):
        return line(FULL) + b"".join(line(FILLER) for _ in range(20))

    def assertFullRead(self, why):
        outcome = self.stop()
        self.assertEqual(self.read(), os.path.getsize(self.t), why)
        self.assertEqual(outcome, self.first_read(), why)

    def test_any_doubt_about_the_transcript_means_a_full_read(self):
        clean = b"".join(line(FILLER) for _ in range(20))
        spawn = line(assistant(orchestrator_spawn()))
        cases = {
            "shrank": lambda: self.write(line(FULL)),
            "rewritten from the start, same size": lambda: self.write(
                line(user(devmode_cmd("build a login forx"))) + self.big()[len(line(FULL)):]),
            "the end of the part already read changed": lambda: self.write(
                self.big()[:-len(line(FILLER))] + line(user("y" * 4000)) + spawn),
            "rotated: a new file in its place": lambda: (self.write(clean, path=self.t + ".new"),
                                                         os.replace(self.t + ".new", self.t)),
            "replaced by a copy of the same bytes": lambda: (self.write(self.big() + spawn, path=self.t + ".new"),
                                                             os.replace(self.t + ".new", self.t)),
        }
        for why, change in cases.items():
            with self.subTest(why):
                self.write(self.big())
                self.assertEqual(self.stop()[0], "block")
                change()
                self.assertFullRead(why)

    def test_a_changed_gate_file_means_a_full_read(self):
        copy = os.path.join(self.dir, "hook", "devmode_phase_gate.py")
        os.makedirs(os.path.dirname(copy))
        shutil.copy(HOOK, copy)
        gate = load_gate(copy)
        self.write(self.big())
        self.assertEqual(self.stop(gate=gate)[0], "block")
        self.assertEqual(self.stop(gate=gate)[0], "block")
        self.assertEqual(self.read(gate), 0)
        with open(copy, "a", encoding="utf-8") as fh:
            fh.write("# a newer gate\n")
        self.assertEqual(self.stop(gate=gate)[0], "block")
        self.assertEqual(self.read(gate), os.path.getsize(self.t))

    def test_a_corrupt_or_foreign_state_is_ignored(self):
        self.write(self.big())
        self.assertEqual(self.stop()[0], "block")
        [path] = self.state_files()
        with open(path, encoding="utf-8") as fh:
            good = json.load(fh)

        def mutated(fn):
            doc = json.loads(json.dumps(good))
            fn(doc)
            return json.dumps(doc)

        size = os.path.getsize(self.t)
        bodies = {
            "empty": "", "cut short": "{", "a list": "[]", "null": "null", "only a version": '{"v": 1}',
            "another version": mutated(lambda d: d.update(v=999)),
            "another gate wrote it": mutated(lambda d: d.update(rules="0" * 64)),
            "probe does not match": mutated(lambda d: d.update(probe="0" * 64)),
            "offset past the end": mutated(lambda d: d["state"].update(offset=size + 10)),
            "negative offset": mutated(lambda d: d["state"].update(offset=-1)),
            "offset as text": mutated(lambda d: d["state"].update(offset=str(size))),
            "a flag as a number": mutated(lambda d: d["state"].update(full=1)),
            "a counter as a flag": mutated(lambda d: d["state"].update(prompt_idx=False)),
            "folders that are not text": mutated(lambda d: d["state"].update(cands=[1])),
            "an extra key": mutated(lambda d: d["state"].update(extra=1)),
            "a missing key": mutated(lambda d: d["state"].pop("orch_idx")),
            "state not an object": mutated(lambda d: d.update(state=[])),
            "the other gate's state": mutated(lambda d: d.update(state={"offset": 0, "i": 0, "pending": []})),
        }
        for why, body in bodies.items():
            with self.subTest(why):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(body)
                self.assertFullRead(why)
                self.assertEqual(self.stop()[0], "block")
                self.assertEqual(self.read(), 0, "a sound state is written back")

    def test_the_state_is_private_and_holds_no_conversation_text(self):
        secret = "sk-live-MUST-NOT-REACH-THE-STATE"
        self.write(line(FULL) + line(user(secret)) + line(assistant(text_block(secret))))
        self.stop()
        [path] = self.state_files()
        self.assertTrue(os.path.basename(path).startswith("devmode_phase_gate-"))
        self.assertEqual(stat.S_IMODE(os.stat(self.cache_dir()).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path, encoding="utf-8") as fh:
            self.assertNotIn(secret, fh.read())

    def test_an_unsafe_cache_folder_is_never_used(self):
        self.write(self.big())
        os.makedirs(os.path.dirname(self.cache_dir()))
        with open(self.cache_dir(), "w") as fh:
            fh.write("a file where the folder should be")
        for _ in range(2):
            self.assertFullRead("the cache folder is a file")
        os.remove(self.cache_dir())
        os.makedirs(self.cache_dir())
        os.chmod(self.cache_dir(), 0o777)
        for _ in range(2):
            self.assertFullRead("others can write to the cache folder")
        self.assertEqual(self.state_files(), [])

    def test_a_state_file_that_is_a_link_is_never_followed(self):
        self.write(self.big())
        self.stop()
        [path] = self.state_files()
        elsewhere = os.path.join(self.dir, "elsewhere.json")
        shutil.move(path, elsewhere)
        with open(elsewhere, encoding="utf-8") as fh:
            before = fh.read()
        os.symlink(elsewhere, path)
        for _ in range(2):
            self.assertFullRead("the state is a link")
        self.assertTrue(os.path.islink(path))
        with open(elsewhere, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), before)


class ReadStateSessionsTest(ReadStateBase):
    def test_sessions_are_keyed_apart(self):
        other = os.path.join(self.dir, "other", "transcript.jsonl")
        os.makedirs(os.path.dirname(other))
        self.write(line(FULL))
        self.write(line(user("just chatting")), path=other)
        for n in range(3):
            self.assertEqual(self.stop()[0], "block")
            self.assertEqual(self.stop(other)[0], "allow")
            new = line(assistant(text_block(f"turn {n}")))
            self.write(new, "ab")
            self.write(new, "ab", path=other)
            self.assertEqual(self.stop()[0], "block")
            self.assertEqual(self.read(), len(new))
            self.assertEqual(self.stop(other)[0], "allow")
            self.assertEqual(self.read(), len(new))
        self.assertEqual(len(self.state_files()), 2)

    def test_parallel_stops_on_one_transcript_agree(self):
        self.write(line(FULL) + b"".join(line(FILLER) for _ in range(2000)))
        procs = [subprocess.Popen([sys.executable, HOOK], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=dict(os.environ))
                 for _ in range(6)]
        for p in procs:
            out, err = p.communicate(json.dumps({"transcript_path": self.t, "cwd": self.dir}), timeout=120)
            self.assertEqual(p.returncode, 0, err)
            self.assertEqual(json.loads(out)["decision"], "block")
        self.assertEqual(len(self.state_files()), 1)
        self.assertEqual(self.stop()[0], "block")
        self.assertEqual(self.read(), 0, "the state left by the racing stops is sound")

    def test_both_gates_carry_the_same_cache_code(self):
        """The cache block is copied in both gates (each hook is one standalone file):
        a fix in one and not in the other is a silent hole."""
        def block_of(name):
            with open(os.path.join(HERE, name), encoding="utf-8") as fh:
                text = fh.read()
            start = text.index("# --- transcript cache: begin")
            return text[start:text.index("# --- transcript cache: end", start)]
        self.assertEqual(block_of("devmode_phase_gate.py"), block_of("verify_gate.py"))


class ReadStateRandomTest(ReadStateBase):
    """Random transcripts, cut at random points as if read while being written: at
    every cut the outcome with the saved state is the outcome of a first read."""

    def piece(self, r, projects):
        p = r.choice(projects)
        return r.choice([
            lambda: line(user(devmode_cmd(r.choice(["build a login", "", "c note", "lean goal x",
                                                     "lean build", "goal: ship it", "do it"])))),
            lambda: line(user("something else")),
            lambda: line({"type": "user", "message": {"role": "user", "content": [text_block("one more ask")]}}),
            lambda: line(assistant(orchestrator_spawn())),
            lambda: line(assistant({"type": "tool_use", "name": "Agent", "input": {"subagent_type": "Explore"}})),
            lambda: line(assistant(text_block("devmode-ok: a plain question"))),
            lambda: line(assistant(text_block("moving on"))),
            lambda: line(user("DEVMODE-OK: said by the user does not count")),
            lambda: line(assistant({"type": "tool_use", "name": "Read",
                                    "input": {"file_path": os.path.join(p, ".devmode", "scorecard.json")}})),
            lambda: line(assistant({"type": "tool_use", "name": "Bash",
                                    "input": {"command": f"cat '{p}/devmode-dashboard.html' && python3 {p}/.devmode/x.py"}})),
            lambda: line(assistant({"type": "tool_use", "name": "Bash",
                                    "input": {"command": f'cat "{p}/.devmode/scorecard.json'}})),
            lambda: line(user(devmode_cmd("build   it")), ascii=False),
            lambda: line(FULL).replace(b"\n", b"\r\n"),
            lambda: line(FILLER),
            lambda: b"not json\n",
            lambda: b"null\n",
            lambda: b"\n",
        ])()

    ODD = [b"7\n", b"[1]\n", b'{"type":"user","message":{"content":"\xff"}}\n',
           b'{"type":"user","message":"plain"}\n', b'{"type":"user","message":{"content":5}}\n']

    def test_cut_anywhere_the_outcome_is_the_first_read_one(self):
        r = random.Random(17122026)
        projects = [self.project("with-score"), os.path.join(self.session, "no-score"), self.project("other")]
        for case in range(150):
            raw = b"".join(self.piece(r, projects) for _ in range(r.randrange(1, 14)))
            if r.random() < 0.15:
                raw += r.choice(self.ODD) + b"".join(self.piece(r, projects) for _ in range(r.randrange(0, 3)))
            cwd = r.choice([self.session, projects[2], self.dir])
            cuts = sorted({r.randrange(1, len(raw) + 1) for _ in range(3)} | {len(raw)})
            tpath = os.path.join(self.dir, f"t{case}.jsonl")
            for cut in cuts:
                self.write(raw[:cut], path=tpath)
                self.assertEqual(self.stop(tpath, cwd=cwd), self.first_read(tpath, cwd=cwd), (case, cut, raw[:cut]))


if __name__ == "__main__":
    unittest.main()
