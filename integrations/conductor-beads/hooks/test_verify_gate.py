"""Tests for verify_gate.py: the Stop hook that blocks ending a turn after a
risky action (docker build/compose, .env write, project pattern) until a fresh
end-to-end verification ran AFTER it.

Unlike guardrails (a pure core), this hook is an I/O script: it reads JSON on
stdin, follows `transcript_path` to a JSONL transcript, and prints a block
payload (or nothing) before exiting 0. So we test it as a black box exactly as
Claude Code invokes it (crafted stdin + crafted transcript via subprocess)
and assert the block-vs-allow decision and the VERIFY-OK override.

Run:  python3 -m unittest test_verify_gate   (from this directory)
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
HOOK = os.path.join(HERE, "verify_gate.py")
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


def msg_entry(typ, *blocks):
    """One transcript line: a message of `typ` carrying the given content blocks."""
    return {"type": typ, "message": {"role": typ, "content": list(blocks)}}


def tool_use(name, tool_id=None, **inp):
    block = {"type": "tool_use", "name": name, "input": inp}
    if tool_id:
        block["id"] = tool_id
    return block


def tool_result(text, tool_id=None, is_error=False):
    block = {"type": "tool_result", "content": text, "is_error": is_error}
    if tool_id:
        block["tool_use_id"] = tool_id
    return block


def text_block(s):
    return {"type": "text", "text": s}


class VerifyGateTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_gate(self, transcript, stdin_extra=None):
        stdin = {}
        if transcript is not None:
            tpath = os.path.join(self.dir, "transcript.jsonl")
            with open(tpath, "w", encoding="utf-8") as fh:
                for entry in transcript:
                    fh.write(json.dumps(entry) + "\n")
            stdin["transcript_path"] = tpath
        if stdin_extra:
            stdin.update(stdin_extra)
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        return subprocess.run([sys.executable, HOOK], input=json.dumps(stdin),
                              capture_output=True, text=True, env=env)

    def write_project_patterns(self, cfg):
        os.makedirs(os.path.join(self.dir, ".devmode"), exist_ok=True)
        with open(os.path.join(self.dir, ".devmode", "verify-gate.json"), "w", encoding="utf-8") as fh:
            fh.write(cfg if isinstance(cfg, str) else json.dumps(cfg))

    def assertBlocked(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.strip(), "expected a block payload on stdout")
        self.assertEqual(json.loads(proc.stdout)["decision"], "block")

    def assertAllowed(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "",
                         f"expected no output (allow), got: {proc.stdout!r}")

    # --- block: a risky action with no verification after it ---
    def test_docker_build_without_verify_blocks(self):
        proc = self.run_gate([msg_entry("assistant", tool_use("Bash", command="docker build -t app ."))])
        self.assertBlocked(proc)

    def test_docker_compose_up_without_verify_blocks(self):
        proc = self.run_gate([msg_entry("assistant", tool_use("Bash", command="docker compose up -d"))])
        self.assertBlocked(proc)

    # --- per-project patterns: .devmode/verify-gate.json ---
    def test_project_script_is_not_risky_by_default(self):
        proc = self.run_gate([msg_entry("assistant", tool_use("Bash", command="./build.sh"))],
                             {"cwd": self.dir})
        self.assertAllowed(proc)

    def test_project_risky_pattern_blocks(self):
        self.write_project_patterns({"risky": [r"\./build\.sh\b"]})
        proc = self.run_gate([msg_entry("assistant", tool_use("Bash", command="./build.sh"))],
                             {"cwd": self.dir})
        self.assertBlocked(proc)

    def test_project_verify_pattern_allows_after_risky(self):
        self.write_project_patterns({"risky": [r"\./build\.sh\b"], "verify": [r"\btestar\.sh\b"]})
        proc = self.run_gate([
            msg_entry("assistant", tool_use("Bash", "t1", command="./build.sh")),
            msg_entry("user", tool_result("pronto", "t1")),
            msg_entry("assistant", tool_use("Bash", "t2", command="./testar.sh")),
            msg_entry("user", tool_result("FIM", "t2")),
        ], {"cwd": self.dir})
        self.assertAllowed(proc)

    def test_project_dir_env_wins_over_cwd(self):
        self.write_project_patterns({"risky": [r"\./build\.sh\b"]})
        tpath = os.path.join(self.dir, "transcript.jsonl")
        with open(tpath, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(msg_entry("assistant", tool_use("Bash", command="./build.sh"))) + "\n")
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.dir)
        proc = subprocess.run([sys.executable, HOOK],
                              input=json.dumps({"transcript_path": tpath, "cwd": tempfile.gettempdir()}),
                              capture_output=True, text=True, env=env)
        self.assertBlocked(proc)

    def test_bad_project_file_keeps_builtin_rules(self):
        self.write_project_patterns('{"risky": ["(unclosed", "\\./build\\.sh"]')
        proc = self.run_gate([msg_entry("assistant", tool_use("Bash", command="docker build -t app ."))],
                             {"cwd": self.dir})
        self.assertBlocked(proc)

    def test_invalid_regex_is_skipped_and_valid_one_applies(self):
        self.write_project_patterns({"risky": ["(unclosed", r"\./build\.sh\b"]})
        proc = self.run_gate([msg_entry("assistant", tool_use("Bash", command="./build.sh"))],
                             {"cwd": self.dir})
        self.assertBlocked(proc)

    def test_env_write_without_verify_blocks(self):
        proc = self.run_gate([msg_entry("assistant", tool_use("Write", file_path="deploy/.env"))])
        self.assertBlocked(proc)

    def test_verify_before_risky_still_blocks(self):
        # verification must come AFTER the risky action: an earlier one doesn't count.
        proc = self.run_gate([
            msg_entry("assistant", tool_use("Bash", command="pytest -q")),
            msg_entry("assistant", tool_use("Bash", command="docker build -t app .")),
        ])
        self.assertBlocked(proc)

    # --- allow: a verification signal follows the risky action ---
    def test_pytest_after_risky_allows(self):
        proc = self.run_gate([
            msg_entry("assistant", tool_use("Bash", command="docker build -t app .")),
            msg_entry("assistant", tool_use("Bash", tool_id="verify", command="pytest -q")),
            msg_entry("user", tool_result("3 passed", tool_id="verify")),
        ])
        self.assertAllowed(proc)

    def test_docker_ps_after_risky_allows(self):
        proc = self.run_gate([
            msg_entry("assistant", tool_use("Bash", command="docker compose up -d")),
            msg_entry("assistant", tool_use("Bash", tool_id="verify", command="docker ps")),
            msg_entry("user", tool_result("container healthy", tool_id="verify")),
        ])
        self.assertAllowed(proc)

    def test_failed_verify_after_risky_still_blocks(self):
        proc = self.run_gate([
            msg_entry("assistant", tool_use("Bash", command="docker build -t app .")),
            msg_entry("assistant", tool_use("Bash", tool_id="verify", command="pytest -q")),
            msg_entry("user", tool_result("1 failed", tool_id="verify", is_error=True)),
        ])
        self.assertBlocked(proc)

    def test_completed_evidence_in_tool_result_allows(self):
        # the verification signal can land in tool_result output, not just a command.
        proc = self.run_gate([
            msg_entry("assistant", tool_use("Bash", command="docker build -t app .")),
            msg_entry("user", tool_result("queued; moved to jobs/completed/abc.json: COMPLETED")),
        ])
        self.assertAllowed(proc)

    # --- override: VERIFY-OK lets the stop through ---
    def test_verify_ok_override_allows(self):
        proc = self.run_gate([
            msg_entry("assistant", tool_use("Bash", command="docker build -t app .")),
            msg_entry("assistant", text_block("Image is CI-only, nothing to run locally. VERIFY-OK: build is CI-only")),
        ])
        self.assertAllowed(proc)

    def test_verify_ok_is_case_insensitive(self):
        proc = self.run_gate([
            msg_entry("assistant", tool_use("Bash", command="docker build -t app .")),
            msg_entry("assistant", text_block("verify-ok: lowercase still counts")),
        ])
        self.assertAllowed(proc)

    def test_verify_ok_before_the_risky_action_does_not_cover_it(self):
        proc = self.run_gate([
            msg_entry("assistant", text_block("Docs only. VERIFY-OK: docs only")),
            msg_entry("assistant", tool_use("Bash", command="docker build -t app .")),
        ])
        self.assertBlocked(proc)

    def test_verify_ok_in_user_text_does_not_count(self):
        proc = self.run_gate([
            msg_entry("assistant", tool_use("Bash", command="docker build -t app .")),
            msg_entry("user", text_block("what does VERIFY-OK: mean?")),
        ])
        self.assertBlocked(proc)

    def test_project_pattern_with_inline_flag_is_used(self):
        self.write_project_patterns({"risky": ["(?i)deploy\\.sh"]})
        proc = self.run_gate([msg_entry("assistant", tool_use("Bash", command="./DEPLOY.sh"))],
                             stdin_extra={"cwd": self.dir})
        self.assertBlocked(proc)

    def test_empty_project_pattern_is_ignored(self):
        self.write_project_patterns({"risky": ["", "   "]})
        proc = self.run_gate([msg_entry("assistant", tool_use("Bash", command="git status"))],
                             stdin_extra={"cwd": self.dir})
        self.assertAllowed(proc)

    # --- frictionless: no risky action at all ---
    def test_no_risky_action_allows(self):
        proc = self.run_gate([
            msg_entry("assistant", tool_use("Bash", command="git status")),
            msg_entry("assistant", tool_use("Bash", command="ls -la")),
        ])
        self.assertAllowed(proc)

    # --- loop guard & robustness: always allow ---
    def test_stop_hook_active_allows(self):
        # once we've blocked once and the model continued, let the stop through.
        proc = self.run_gate([msg_entry("assistant", tool_use("Bash", command="docker build -t app ."))],
                             stdin_extra={"stop_hook_active": True})
        self.assertAllowed(proc)

    def test_missing_transcript_path_allows(self):
        proc = self.run_gate(None)
        self.assertAllowed(proc)

    def test_json_that_is_not_an_object_allows(self):
        for raw in ("null", "[]", "3"):
            with self.subTest(raw=raw):
                proc = subprocess.run([sys.executable, HOOK], input=raw, capture_output=True, text=True)
                self.assertAllowed(proc)

    def test_odd_transcript_lines_do_not_hide_the_risky_action(self):
        tpath = os.path.join(self.dir, "transcript.jsonl")
        with open(tpath, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(msg_entry("assistant", tool_use("Bash", command="docker build -t app ."))) + "\n")
            fh.write("null\n[1, 2]\n7\n" + json.dumps({"message": "plain"}) + "\n")
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        proc = subprocess.run([sys.executable, HOOK], input=json.dumps({"transcript_path": tpath}),
                              capture_output=True, text=True, env=env)
        self.assertBlocked(proc)

    def test_malformed_stdin_allows(self):
        proc = subprocess.run([sys.executable, HOOK], input="not json{",
                              capture_output=True, text=True)
        self.assertAllowed(proc)


# --- the read state: a later stop reads only what was appended -------------------
# Each stop used to read the WHOLE transcript (about a minute of CPU on 400 MB).
# The gate now keeps what it concluded so far, with the byte offset it reached,
# under ~/.devmode/cache/gates, and reads only the new bytes. These tests pin the
# cost (bytes read, counted by the gate itself) and that the decision is always
# the one a first read of the same file gives.

def line(entry, ascii=True):
    return (json.dumps(entry, ensure_ascii=ascii) + "\n").encode("utf-8")


RISKY = msg_entry("assistant", tool_use("Bash", command="docker build -t app ."))
FILLER = msg_entry("user", tool_result("x" * 4000, "f0"))


def load_gate(path=HOOK):
    spec = importlib.util.spec_from_file_location(f"verify_gate_{random.getrandbits(48)}", path)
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
        self.t = os.path.join(self.dir, "transcript.jsonl")
        self.gate = load_gate()

    def write(self, data, mode="wb", path=None):
        with open(path or self.t, mode) as fh:
            fh.write(data)

    def stop(self, tpath=None, gate=None, cwd=None):
        """One Stop, in process: 'block', 'allow' or 'error' (the hook raised, which
        Claude Code reports as a hook error and does not block)."""
        gate = gate or self.gate
        payload = json.dumps({"transcript_path": tpath or self.t, "cwd": cwd or self.dir})
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(payload)), mock.patch.object(sys, "stdout", out):
            try:
                gate.main()
            except SystemExit:
                pass
            except Exception:
                return "error"
        return "block" if out.getvalue().strip() else "allow"

    def first_read(self, tpath=None):
        """The decision of a stop with no saved state at all (a fresh HOME)."""
        home = tempfile.mkdtemp(dir=self.dir)
        with mock.patch.dict(os.environ, {"HOME": home}):
            return self.stop(tpath)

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
        self.write(line(RISKY) + b"".join(line(FILLER) for _ in range(300)))
        size = os.path.getsize(self.t)
        self.assertEqual(self.stop(), "block")
        self.assertEqual(self.read(), size)
        new = line(msg_entry("assistant", text_block("one more turn")))
        self.write(new, "ab")
        self.assertEqual(self.stop(), "block")
        self.assertEqual(self.read(), len(new))
        self.assertEqual(self.stop(), "block")
        self.assertEqual(self.read(), 0)

    def test_an_old_risky_action_still_blocks_on_every_later_stop(self):
        # The gate does not forget: reading only the end must keep the risky action far behind.
        self.write(line(RISKY))
        self.assertEqual(self.stop(), "block")
        for n in range(5):
            self.write(line(FILLER) + line(msg_entry("assistant", text_block(f"turn {n}"))), "ab")
            self.assertEqual(self.stop(), "block")
        self.write(line(msg_entry("assistant", tool_use("Bash", "v", command="pytest -q"))), "ab")
        self.assertEqual(self.stop(), "block")  # asked for, no result yet
        self.write(line(msg_entry("user", tool_result("3 passed", "v"))), "ab")
        self.assertEqual(self.stop(), "allow")
        self.assertEqual(self.first_read(), "allow")

    def test_a_line_still_being_written_counts_now_and_is_read_again(self):
        whole = line(FILLER) + line(RISKY)
        cut = len(line(FILLER)) + 40
        self.write(whole[:cut])
        self.assertEqual(self.stop(), self.first_read())
        self.write(whole[cut:], "ab")
        self.assertEqual(self.stop(), "block")
        self.assertEqual(self.read(), len(whole) - len(line(FILLER)))

    def test_a_big_transcript_costs_little_once_read(self):
        """The CPU of a later stop must be a small fraction of the first read's.
        A relative bound: the machine's load moves both runs alike."""
        import resource
        heavy = line(msg_entry("user", tool_result("output of some command\n" * 2000, "f1")))
        with open(self.t, "wb") as fh:
            fh.write(line(RISKY))
            for _ in range(8 * 1024 * 1024 // len(heavy)):
                fh.write(heavy)

        def cpu_of_one_stop():
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            proc = subprocess.run([sys.executable, HOOK], input=json.dumps({"transcript_path": self.t}),
                                  capture_output=True, text=True, env=dict(os.environ), timeout=300)
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            self.assertEqual(json.loads(proc.stdout)["decision"], "block", proc.stderr)
            return (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)

        first = cpu_of_one_stop()
        self.write(line(msg_entry("assistant", text_block("one more turn"))), "ab")
        later = cpu_of_one_stop()
        self.assertLess(later * 4, first, f"first read {first:.2f}s of CPU, later stop {later:.2f}s")


class ReadStateTrustTest(ReadStateBase):
    def big(self):
        return line(RISKY) + b"".join(line(FILLER) for _ in range(20))

    def assertFullRead(self, why):
        decision = self.stop()
        self.assertEqual(self.read(), os.path.getsize(self.t), why)
        self.assertEqual(decision, self.first_read(), why)

    def test_any_doubt_about_the_transcript_means_a_full_read(self):
        clean = b"".join(line(FILLER) for _ in range(20))
        safe = line(msg_entry("assistant", tool_use("Bash", command="git status")))
        cases = {
            "shrank": lambda: self.write(line(RISKY)),
            "rewritten from the start, same size": lambda: self.write(
                line(msg_entry("assistant", tool_use("Bash", command="docker build -t ap2 ."))) + self.big()[len(line(RISKY)):]),
            "the end of the part already read changed": lambda: self.write(
                self.big()[:-len(line(FILLER))] + line(msg_entry("user", tool_result("y" * 4000, "f0"))) + safe),
            "rotated: a new file in its place": lambda: (self.write(clean, path=self.t + ".new"),
                                                         os.replace(self.t + ".new", self.t)),
            "replaced by a copy of the same bytes": lambda: (self.write(self.big() + safe, path=self.t + ".new"),
                                                             os.replace(self.t + ".new", self.t)),
        }
        for why, change in cases.items():
            with self.subTest(why):
                self.write(self.big())
                self.assertEqual(self.stop(), "block")
                change()
                self.assertFullRead(why)

    def test_a_changed_gate_file_means_a_full_read(self):
        copy = os.path.join(self.dir, "hook", "verify_gate.py")
        os.makedirs(os.path.dirname(copy))
        shutil.copy(HOOK, copy)
        gate = load_gate(copy)
        self.write(self.big())
        self.assertEqual(self.stop(gate=gate), "block")
        self.assertEqual(self.stop(gate=gate), "block")
        self.assertEqual(self.read(gate), 0)
        with open(copy, "a", encoding="utf-8") as fh:
            fh.write("# a newer gate\n")
        self.assertEqual(self.stop(gate=gate), "block")
        self.assertEqual(self.read(gate), os.path.getsize(self.t))

    def test_changed_project_patterns_mean_a_full_read(self):
        self.write(line(msg_entry("assistant", tool_use("Bash", command="./build.sh"))) + line(FILLER))
        self.assertEqual(self.stop(), "allow")
        os.makedirs(os.path.join(self.dir, ".devmode"))
        with open(os.path.join(self.dir, ".devmode", "verify-gate.json"), "w", encoding="utf-8") as fh:
            json.dump({"risky": [r"\./build\.sh\b"]}, fh)
        self.assertEqual(self.stop(), "block")
        self.assertEqual(self.read(), os.path.getsize(self.t))

    def test_a_corrupt_or_foreign_state_is_ignored(self):
        self.write(self.big())
        self.assertEqual(self.stop(), "block")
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
            "a flag as a number": mutated(lambda d: d["state"].update(crashed=0)),
            "a counter as a flag": mutated(lambda d: d["state"].update(last_risky=True)),
            "ids that are not text": mutated(lambda d: d["state"].update(pending=[1])),
            "an extra key": mutated(lambda d: d["state"].update(extra=1)),
            "a missing key": mutated(lambda d: d["state"].pop("last_verify")),
            "state not an object": mutated(lambda d: d.update(state=[])),
            "the other gate's state": mutated(lambda d: d.update(state={"offset": 0, "i": 0, "cands": []})),
        }
        for why, body in bodies.items():
            with self.subTest(why):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(body)
                self.assertFullRead(why)
                self.assertEqual(self.stop(), "block")
                self.assertEqual(self.read(), 0, "a sound state is written back")

    def test_the_state_is_private_and_holds_no_conversation_text(self):
        secret = "sk-live-MUST-NOT-REACH-THE-STATE"
        self.write(line(RISKY) + line(msg_entry("user", tool_result(secret, "t9")))
                   + line(msg_entry("assistant", text_block(secret))))
        self.stop()
        [path] = self.state_files()
        self.assertTrue(os.path.basename(path).startswith("verify_gate-"))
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
        self.write(line(RISKY))
        self.write(line(msg_entry("assistant", tool_use("Bash", command="git status"))), path=other)
        for n in range(3):
            self.assertEqual(self.stop(), "block")
            self.assertEqual(self.stop(other), "allow")
            new = line(msg_entry("assistant", text_block(f"turn {n}")))
            self.write(new, "ab")
            self.write(new, "ab", path=other)
            self.assertEqual(self.stop(), "block")
            self.assertEqual(self.read(), len(new))
            self.assertEqual(self.stop(other), "allow")
            self.assertEqual(self.read(), len(new))
        self.assertEqual(len(self.state_files()), 2)

    def test_parallel_stops_on_one_transcript_agree(self):
        self.write(line(RISKY) + b"".join(line(FILLER) for _ in range(2000)))
        procs = [subprocess.Popen([sys.executable, HOOK], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=dict(os.environ))
                 for _ in range(6)]
        for p in procs:
            out, err = p.communicate(json.dumps({"transcript_path": self.t}), timeout=120)
            self.assertEqual(p.returncode, 0, err)
            self.assertEqual(json.loads(out)["decision"], "block")
        self.assertEqual(len(self.state_files()), 1)
        self.assertEqual(self.stop(), "block")
        self.assertEqual(self.read(), 0, "the state left by the racing stops is sound")


class ReadStateRandomTest(ReadStateBase):
    """Random transcripts, cut at random points as if read while being written:
    at every cut the decision with the saved state is the decision of a first read."""

    def piece(self, r):
        tid = f"t{r.randrange(4)}"
        return r.choice([
            lambda: line(RISKY),
            lambda: line(msg_entry("assistant", tool_use("Bash", command="docker compose restart web"))),
            lambda: line(msg_entry("assistant", tool_use("Edit", file_path="/p/.env.local"))),
            lambda: line(msg_entry("assistant", tool_use("Bash", tid, command="python3 -m unittest"))),
            lambda: line(msg_entry("assistant", tool_use("Bash", command="pytest"))),
            lambda: line(msg_entry("assistant", tool_use("Bash", tid, command="ls"))),
            lambda: line(msg_entry("user", tool_result("ok", tid))),
            lambda: line(msg_entry("user", tool_result("ok"))),
            lambda: line(msg_entry("user", tool_result("2 failed", tid))),
            lambda: line(msg_entry("user", tool_result("boom", tid, is_error=True))),
            lambda: line(msg_entry("user", tool_result([{"type": "text", "text": "All containers healthy é"}], tid))),
            lambda: line(msg_entry("user", tool_result("COMPLETED"))),
            lambda: line(msg_entry("assistant", text_block("VERIFY-OK: does not apply"))),
            lambda: line(msg_entry("assistant", text_block("moving on"))),
            lambda: line(msg_entry("user", text_block("what is VERIFY-OK: for?"))),
            lambda: line({"type": "user", "message": {"role": "user", "content": "hi"}}),
            lambda: line(msg_entry("assistant", tool_use("Bash", command="docker build . x")), ascii=False),
            lambda: line(RISKY).replace(b"\n", b"\r\n"),
            lambda: line(msg_entry("assistant", text_block("a\rb VERIFY-OK: split"))).replace(b"\\r", b"\r"),
            lambda: line(FILLER),
            lambda: b"not json\n",
            lambda: b"\n",
            lambda: b"null\n",
        ])()

    ODD = [
        b'{"type":"assistant","message":{"content":"\xff\xfe"}}\n',                      # invalid UTF-8
        b'{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":5}]}}\n',  # the loop raises
        b'{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Write","input":{"file_path":3}}]}}\n',
        b"[1]\n",
    ]

    def test_cut_anywhere_the_decision_is_the_first_read_one(self):
        r = random.Random(20261217)
        for case in range(150):
            raw = b"".join(self.piece(r) for _ in range(r.randrange(1, 14)))
            if r.random() < 0.15:
                raw += r.choice(self.ODD) + b"".join(self.piece(r) for _ in range(r.randrange(0, 3)))
            cuts = sorted({r.randrange(1, len(raw) + 1) for _ in range(3)} | {len(raw)})
            tpath = os.path.join(self.dir, f"t{case}.jsonl")
            for cut in cuts:
                self.write(raw[:cut], path=tpath)
                self.assertEqual(self.stop(tpath), self.first_read(tpath), (case, cut, raw[:cut]))


if __name__ == "__main__":
    unittest.main()
