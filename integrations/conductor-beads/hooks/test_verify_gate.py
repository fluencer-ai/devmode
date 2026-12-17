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
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "verify_gate.py")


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


if __name__ == "__main__":
    unittest.main()
