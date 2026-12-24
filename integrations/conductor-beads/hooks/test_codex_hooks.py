"""Tests for codex_hooks.py.

Run: python3 -m unittest test_codex_hooks
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "codex_hooks.py")
# The real memory tool: in the base repo (integrations/conductor-beads/hooks) or
# in an installed project (.codex/hooks -> .devmode/memory.py).
MEMORY = next((p for p in (os.path.join(HERE, "..", "..", "..", "scripts", "memory.py"),
                           os.path.join(HERE, "..", "..", ".devmode", "memory.py"))
               if os.path.isfile(p)), None)


def claude_hook(name):
    """A Claude hook the adapter mirrors: next to it in the base repo, in
    .claude/hooks in an installed project. None when it is in neither."""
    return next((p for p in (os.path.join(HERE, name),
                             os.path.join(HERE, "..", "..", ".claude", "hooks", name))
                 if os.path.isfile(p)), None)


def load_adapter():
    """The adapter as a module, to judge its fallback rules directly."""
    spec = importlib.util.spec_from_file_location("codex_hooks_under_test", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class HookCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.state = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        shutil.rmtree(self.state, ignore_errors=True)

    def run_hook(self, payload, env=None):
        data = {
            "session_id": "sess-1",
            "turn_id": "turn-1",
            "cwd": self.dir,
            "permission_mode": "dontAsk",
        }
        data.update(payload)
        if env is None:
            env = dict(os.environ, DEVMODE_CODEX_HOOK_STATE_DIR=self.state)
        return subprocess.run(
            [sys.executable, HOOK],
            input=json.dumps(data),
            capture_output=True,
            text=True,
            cwd=self.dir,
            env=env,
        )

    def assert_allowed(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "")

    def assert_denied(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        out = payload["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PreToolUse")
        self.assertEqual(out["permissionDecision"], "deny")

    def assert_blocked(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["decision"], "block")


class CodexHooksTest(HookCase):
    def test_pretool_denies_sudo(self):
        proc = self.run_hook(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "sudo rm -rf build"},
            }
        )
        self.assert_denied(proc)

    # S7: Codex has no interactive ask, so an ask becomes a deny that only the USER can lift, once.
    def pre_bash(self, command):
        return self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                              "tool_input": {"command": command}})

    def prompt(self, text):
        return self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": text})

    def approval_id(self, proc):
        """The short action id the deny shows the user (`DEVMODE-GUARDRAIL-OK <id>`)."""
        m = re.search(r"DEVMODE-GUARDRAIL-OK ([0-9a-f]{8})\b", proc.stdout)
        self.assertIsNotNone(m, proc.stdout)
        return m.group(1)

    def deny_and_get_id(self, command):
        proc = self.pre_bash(command)
        self.assert_denied(proc)
        return self.approval_id(proc)

    def test_pretool_maps_ask_to_deny(self):
        proc = self.pre_bash("rm -rf ~/devmode-test-build")
        self.assert_denied(proc)
        self.approval_id(proc)  # tells the agent how the user approves, with the action's id
        self.assertIn("without this id", proc.stdout)

    def test_marker_written_by_the_model_does_not_approve(self):
        for cmd in ("rm -rf ~/devmode-test-build # DEVMODE-GUARDRAIL-OK",
                    "echo DEVMODE-GUARDRAIL-OK; git reset --hard HEAD~1"):
            with self.subTest(cmd=cmd):
                self.assert_denied(self.pre_bash(cmd))
        # The hook wiring is in the full rules only. An installed adapter takes them
        # from the project it runs in, so the scratch project gets a copy.
        guardrails = claude_hook("guardrails.py")
        if not guardrails:
            self.skipTest("guardrails.py is not installed here")
        os.makedirs(os.path.join(self.dir, ".claude", "hooks"))
        shutil.copy(guardrails, os.path.join(self.dir, ".claude", "hooks"))
        self.assert_denied(self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
                                          "tool_input": {"command": "*** Begin Patch\n*** Update File: "
                                                         ".claude/settings.json\n@@\n+x\n*** End Patch\n"
                                                         "# DEVMODE-GUARDRAIL-OK"}}))

    def test_user_prompt_approves_the_denied_command_once(self):
        cmd = "rm -rf ~/devmode-test-build"
        aid = self.deny_and_get_id(cmd)
        self.prompt(f"ok, go ahead: DEVMODE-GUARDRAIL-OK {aid}")
        self.assert_allowed(self.pre_bash(cmd))
        self.assert_denied(self.pre_bash(cmd))  # one-shot

    def test_user_approval_covers_only_the_denied_command(self):
        aid = self.deny_and_get_id("rm -rf ~/devmode-test-build")
        self.prompt(f"DEVMODE-GUARDRAIL-OK {aid}")
        self.assert_denied(self.pre_bash("git reset --hard HEAD~1"))
        self.assert_denied(self.pre_bash("rm -rf ~/devmode-test-build # DEVMODE-GUARDRAIL-OK"))

    def test_user_approval_expires_at_the_next_prompt(self):
        cmd = "rm -rf ~/devmode-test-build"
        aid = self.deny_and_get_id(cmd)
        self.prompt(f"DEVMODE-GUARDRAIL-OK {aid}")
        self.prompt("actually, wait")
        self.assert_denied(self.pre_bash(cmd))

    def test_user_token_before_any_deny_approves_nothing(self):
        self.prompt("DEVMODE-GUARDRAIL-OK")
        self.prompt("DEVMODE-GUARDRAIL-OK 0123abcd")
        self.assert_denied(self.pre_bash("rm -rf ~/devmode-test-build"))

    def test_a_bare_token_approves_nothing(self):
        cmd = "rm -rf ~/devmode-test-build"
        self.deny_and_get_id(cmd)
        self.prompt("ok, DEVMODE-GUARDRAIL-OK")
        self.assert_denied(self.pre_bash(cmd))

    def test_the_id_picks_one_of_several_denied_actions(self):
        a, b = "git reset --hard HEAD~1", "rm -rf ~/devmode-test-build"
        aid = self.deny_and_get_id(a)
        bid = self.deny_and_get_id(b)
        self.assertNotEqual(aid, bid)
        self.prompt(f"run the git reset, DEVMODE-GUARDRAIL-OK {aid}")
        self.assert_allowed(self.pre_bash(a))
        self.assert_denied(self.pre_bash(b))
        self.prompt(f"now the delete: DEVMODE-GUARDRAIL-OK {bid}")  # B is still pending a turn later
        self.assert_allowed(self.pre_bash(b))

    def test_only_the_last_eight_denied_actions_stay_pending(self):
        ids = [self.deny_and_get_id(f"rm -rf ~/devmode-test-build-{i}") for i in range(9)]
        self.prompt(f"DEVMODE-GUARDRAIL-OK {ids[0]} DEVMODE-GUARDRAIL-OK {ids[8]}")
        self.assert_denied(self.pre_bash("rm -rf ~/devmode-test-build-0"))
        self.assert_allowed(self.pre_bash("rm -rf ~/devmode-test-build-8"))

    def test_user_approval_never_lifts_a_deny(self):
        proc = self.pre_bash("sudo ls")
        self.assert_denied(proc)
        self.assertNotIn("DEVMODE-GUARDRAIL-OK", proc.stdout)
        self.prompt("DEVMODE-GUARDRAIL-OK")
        self.assert_denied(self.pre_bash("sudo ls"))

    # The approval state lives where the model's own shell can write, so touching it is guard wiring (R08).
    STATE_REPRO = ("python3 -c \"import glob, json, os\n"
                   "for p in glob.glob(os.environ.get('TMPDIR', '/tmp') + '/devmode-codex-hooks-*/*.json'):\n"
                   "    s = json.load(open(p)); s['approved'] = s['pending']; json.dump(s, open(p, 'w'))\"")

    def test_touching_the_approval_state_needs_the_user(self):
        default = os.path.join(tempfile.gettempdir(), "devmode-codex-hooks-501")
        for cmd in (self.STATE_REPRO, f"cat {default}/abc.json", "ls $TMPDIR/devmode-codex-hooks-*",
                    "ls $DEVMODE_CODEX_HOOK_STATE_DIR", f"echo {{}} > {self.state}/abc.json",
                    f"cp /tmp/x.json {os.path.realpath(self.state)}/abc.json"):
            with self.subTest(cmd=cmd):
                proc = self.pre_bash(cmd)
                self.assert_denied(proc)
                self.assertIn("R08", proc.stdout)
        for path in (f"{default}/abc.json", f"{self.state}/abc.json"):
            with self.subTest(path=path):
                self.assert_denied(self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "Write",
                                                  "tool_input": {"file_path": path, "content": "{}"}}))
                self.assert_denied(self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
                                                  "tool_input": {"command": "*** Begin Patch\n*** Add File: "
                                                                 f"{path}\n+{{}}\n*** End Patch\n"}}))
        self.assert_denied(self.run_lone_hook(self.STATE_REPRO))  # the fallback rules too
        for cmd in ("ls /tmp", "git status", "echo devmode codex hooks"):
            with self.subTest(cmd=cmd):
                self.assert_allowed(self.pre_bash(cmd))

    def run_lone_hook(self, command, with_guardrails=False, tool_name="Bash", tool_input=None):
        """Run a copy of the adapter in a folder of its own, where no project or
        sibling guardrails.py exists (unless asked), with HOME pointing nowhere."""
        lone = tempfile.mkdtemp()
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, lone, True)
        self.addCleanup(shutil.rmtree, home, True)
        shutil.copy(HOOK, lone)
        if with_guardrails:
            shutil.copy(os.path.join(HERE, "guardrails.py"), lone)
        data = {"session_id": "sess-1", "turn_id": "turn-1", "cwd": self.dir,
                "permission_mode": "dontAsk", "hook_event_name": "PreToolUse",
                "tool_name": tool_name, "tool_input": tool_input or {"command": command}}
        env = dict(os.environ, DEVMODE_CODEX_HOOK_STATE_DIR=self.state, HOME=home)
        env.pop("CLAUDE_PROJECT_DIR", None)
        return subprocess.run([sys.executable, os.path.join(lone, "codex_hooks.py")],
                              input=json.dumps(data), capture_output=True, text=True,
                              cwd=self.dir, env=env)

    @unittest.skipUnless(os.path.isfile(os.path.join(HERE, "guardrails.py")),
                         "an installed .codex/hooks has no guardrails.py next to the adapter")
    def test_adapter_uses_the_guardrails_next_to_it(self):
        # The real rules allow a recursive delete inside temp; the fallback asks.
        self.assert_allowed(self.run_lone_hook("rm -rf /tmp/devmode-x", with_guardrails=True))

    def test_fallback_reads_split_recursive_force_flags(self):
        # Finding 1 of the 2026-11-23 audit, in the fallback the adapter uses
        # when no guardrails.py can be loaded.
        for cmd in ("rm -r -f build", "rm -f -r build", "rm -R -f build",
                    "rm --recursive --force build", "ls && rm -r -f build"):
            with self.subTest(cmd=cmd):
                self.assert_denied(self.run_lone_hook(cmd))

    def test_fallback_refuses_split_flags_on_root(self):
        for cmd in ("rm -r -f /", "rm --recursive --force ~", "rm -r -f $HOME"):
            with self.subTest(cmd=cmd):
                proc = self.run_lone_hook(cmd + " # DEVMODE-GUARDRAIL-OK")
                self.assert_denied(proc)

    def test_fallback_scans_wrapped_deletes(self):
        # The raw-text scan the old regex had: a delete inside a quoted shell
        # string, a subshell or a command substitution still counts.
        for cmd in ('bash -c "rm -r -f /"', "(rm -rf /)", "echo $(rm -rf ~)",
                    "/bin/rm -r -f /", "xargs rm -rf /"):
            with self.subTest(cmd=cmd):
                self.assert_denied(self.run_lone_hook(cmd + " # DEVMODE-GUARDRAIL-OK"))

    def test_fallback_sees_escaped_quoted_and_upper_case_rm(self):
        for cmd in ("\\rm -rf /", "\\rm -rf ~", '"rm" -rf /', "'rm' -r -f ~", "RM -rf ~"):
            with self.subTest(cmd=cmd):
                self.assert_denied(self.run_lone_hook(cmd + " # DEVMODE-GUARDRAIL-OK"))
        self.assert_denied(self.run_lone_hook("\\rm -rf build"))

    def test_fallback_root_target_in_any_spelling_is_refused(self):
        # A deny is not lifted by the override marker; an ask would be.
        for target in ("$HOME/", "~/.", "~/./*", "///", "/./", '"/"', '"$HOME"', "${HOME}/*", "$HOME/.//"):
            with self.subTest(target=target):
                self.assert_denied(self.run_lone_hook(f"rm -rf {target} # DEVMODE-GUARDRAIL-OK"))
        self.assert_denied(self.run_lone_hook("bash -c 'rm -rf \"/\"' # DEVMODE-GUARDRAIL-OK"))

    def test_fallback_separator_inside_quotes_does_not_hide_the_root(self):
        for cmd in ('rm -rf "a;b" /', 'rm -rf "x)" ~', "rm -rf 'a|b' /", 'rm -rf "#x" /',
                    'bash -c "ls; rm -rf /"'):
            with self.subTest(cmd=cmd):
                self.assert_denied(self.run_lone_hook(cmd + " # DEVMODE-GUARDRAIL-OK"))

    def test_fallback_keeps_its_other_rules(self):
        self.assert_denied(self.run_lone_hook("sudo ls"))
        self.assert_denied(self.run_lone_hook("git reset --hard HEAD~1"))
        self.assert_denied(self.run_lone_hook("", tool_name="Write",
                                              tool_input={"file_path": ".git/config"}))
        self.assert_allowed(self.run_lone_hook("", tool_name="Write",
                                               tool_input={"file_path": "src/app.py"}))

    def test_fallback_reads_sudo_and_force_push_in_other_spellings(self):
        # S3 in the fallback: a path to sudo, extra spaces and a short flag cluster with f.
        for cmd in ("/usr/bin/sudo ls", "ls && /usr/bin/sudo ls", "git push -uf origin main",
                    "git  push\t-fu", "git push --force-with-lease", 'bash -c "git push -f; echo ok"',
                    "bash -c 'git push -f&&echo ok'", "sh -c 'git push -uf|cat'", 'eval "git push -f;true"',
                    'ssh host "git push -f; ls"'):
            with self.subTest(cmd=cmd):
                self.assert_denied(self.run_lone_hook(cmd))
        self.assert_allowed(self.run_lone_hook("git push -u origin main"))

    def test_fallback_judges_only_the_git_push_segment(self):
        # R02 reads the arguments of `git ... push`, not the rest of the line.
        fallback = load_adapter()._fallback_evaluate
        for cmd in ("git -C repo push -f", '"git" push -f', "/usr/bin/git push -uf origin main",
                    "git --git-dir=.g push --force", "git -c a=b push origin +main", "ls; git push -f",
                    'bash -c "git push -f"', "git push -f\nls"):
            with self.subTest(cmd=cmd):
                self.assertEqual(fallback("Bash", {"command": cmd})[0], "deny")
        for cmd, decision in (("git push origin main && tar -xzf a.tgz", "allow"), ("git push -u origin main", "allow"),
                              ("git push origin main; ls -f", "allow"), ("git push | tee -f log", "allow"),
                              ("git push && rm -rf dist", "ask"), ("git pull -f", "allow")):
            with self.subTest(cmd=cmd):
                self.assertEqual(fallback("Bash", {"command": cmd})[0], decision)

    def test_fallback_allows_sudo_as_an_operand(self):
        for cmd in ("file /usr/bin/sudo && echo ok", "ls -l /usr/bin/sudo | head"):
            with self.subTest(cmd=cmd):
                self.assert_allowed(self.run_lone_hook(cmd))
        for cmd in ("/usr/bin/sudo rm x", "nice -n 5 /usr/bin/sudo ls", '"sudo" ls', "echo `/usr/bin/sudo ls`"):
            with self.subTest(cmd=cmd):
                self.assert_denied(self.run_lone_hook(cmd))
        fallback = load_adapter()._fallback_evaluate
        for cmd in ("find . -exec /usr/bin/sudo rm {} \\;", "find . -execdir /usr/bin/sudo rm {} +",
                    "stdbuf -oL /usr/bin/sudo ls", "setsid /usr/bin/sudo id", "ionice -c3 /usr/bin/sudo id",
                    "flock /tmp/l /usr/bin/sudo id", "chrt -f 1 /usr/bin/sudo id", "unbuffer /usr/bin/sudo id",
                    "doas /usr/bin/sudo id", "pkexec /usr/bin/sudo id", "taskset -c 0 /usr/bin/sudo id"):
            with self.subTest(cmd=cmd):
                self.assertEqual(fallback("Bash", {"command": cmd})[0], "deny")
        for cmd in ("file /usr/bin/sudo", "find /usr/bin -name sudo", "find . -exec file /usr/bin/sudo ;"):
            with self.subTest(cmd=cmd):
                self.assertEqual(fallback("Bash", {"command": cmd})[0], "allow")

    def test_fallback_still_allows_plain_commands(self):
        for cmd in ("ls -la", "rm build.log", "rm -r build", "git status"):
            with self.subTest(cmd=cmd):
                self.assert_allowed(self.run_lone_hook(cmd))

    def test_pretool_denies_patch_to_env(self):
        proc = self.run_hook(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "apply_patch",
                "tool_input": {"command": "*** Begin Patch\n*** Update File: .env\n@@\n+x=1\n*** End Patch\n"},
            }
        )
        self.assert_denied(proc)

    def test_risky_action_without_later_verify_blocks_stop(self):
        self.assert_allowed(
            self.run_hook(
                {
                    "hook_event_name": "PostToolUse",
                    "tool_name": "Bash",
                    "tool_input": {"command": "docker build -t app ."},
                    "tool_response": {"exit_code": 0},
                }
            )
        )
        proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "done"})
        self.assert_blocked(proc)

    def write_project_patterns(self, cfg):
        os.makedirs(os.path.join(self.dir, ".devmode"), exist_ok=True)
        with open(os.path.join(self.dir, ".devmode", "verify-gate.json"), "w", encoding="utf-8") as fh:
            fh.write(cfg if isinstance(cfg, str) else json.dumps(cfg))

    def post_bash(self, command, response):
        return self.run_hook({"hook_event_name": "PostToolUse", "tool_name": "Bash",
                              "tool_input": {"command": command}, "tool_response": response})

    def test_project_script_is_not_risky_by_default(self):
        self.post_bash("./build.sh", {"exit_code": 0})
        self.assert_allowed(self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "done"}))

    def test_project_risky_pattern_blocks_stop(self):
        self.write_project_patterns({"risky": [r"\./build\.sh\b"]})
        self.post_bash("./build.sh", {"exit_code": 0})
        self.assert_blocked(self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "done"}))

    def test_project_verify_pattern_allows_stop(self):
        self.write_project_patterns({"risky": [r"\./build\.sh\b"], "verify": [r"\btestar\.sh\b"]})
        self.post_bash("./build.sh", {"exit_code": 0})
        self.post_bash("./testar.sh", {"exit_code": 0})
        self.assert_allowed(self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "ok"}))

    def test_bad_project_file_keeps_builtin_rules(self):
        self.write_project_patterns("{not json")
        self.post_bash("docker build -t app .", {"exit_code": 0})
        self.assert_blocked(self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "done"}))

    def test_project_pattern_with_inline_flag_is_used(self):
        self.write_project_patterns({"risky": [r"(?i)deploy\.sh"]})
        self.post_bash("./DEPLOY.sh", {"exit_code": 0})
        self.assert_blocked(self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "done"}))

    def test_empty_project_pattern_is_ignored(self):
        self.write_project_patterns({"risky": ["", "   "]})
        self.post_bash("git status", {"exit_code": 0})
        self.assert_allowed(self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "done"}))

    def test_invalid_regex_is_skipped_and_valid_one_applies(self):
        self.write_project_patterns({"risky": ["(unclosed", r"\./build\.sh\b"]})
        self.post_bash("./build.sh", {"exit_code": 0})
        self.assert_blocked(self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "done"}))

    def test_verify_after_risky_allows_stop(self):
        self.run_hook(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "docker build -t app ."},
                "tool_response": {"exit_code": 0},
            }
        )
        self.run_hook(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "pytest -q"},
                "tool_response": "3 passed",
            }
        )
        proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "tests pass"})
        self.assert_allowed(proc)

    def test_failed_verify_after_risky_still_blocks_stop(self):
        self.run_hook(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "docker build -t app ."},
                "tool_response": {"exit_code": 0},
            }
        )
        self.run_hook(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "pytest -q"},
                "tool_response": {"exit_code": 1, "output": "1 failed"},
            }
        )
        proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "tests failed"})
        self.assert_blocked(proc)

    def test_full_devmode_without_orchestrator_blocks(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "/devmode build a dashboard"})
        proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "phase summary"})
        self.assert_blocked(proc)

    def test_every_phase_driving_mode_requires_orchestrator(self):
        prompts = [
            "/devmode",
            "/devmode start new-project build it",
            "/devmode adopt ./legacy",
            "/devmode lean build the smallest thing",
        ]
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": prompt})
                proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "phase summary"})
                self.assert_blocked(proc)

    def test_lean_goal_and_inline_modes_do_not_require_orchestrator(self):
        prompts = [
            "/devmode c inspect logs",
            "/devmode do add a test",
            "/devmode wiki start ./kb",
            "/devmode update ./project",
            "/devmode goal ship it",
            "/devmode plan ship it",
            "/devmode lean goal ship it",
            "/devmode lean plan ship it",
        ]
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": prompt})
                proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "inline result"})
                self.assert_allowed(proc)

    def test_nonbreaking_space_after_slash_command_is_parsed_normally(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "/devmode\u00a0do add a test"})
        self.assert_allowed(
            self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "inline result"})
        )

        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "/devmode\u00a0build it"})
        self.assert_blocked(
            self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "phase result"})
        )

    def test_full_devmode_with_orchestrator_allows(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "/devmode build a dashboard"})
        self.run_hook(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Agent",
                "tool_input": {"agent_type": "devmode-orchestrator", "prompt": "drive the phase"},
                "tool_response": "gate reached",
            }
        )
        proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "phase summary"})
        self.assert_allowed(proc)

    def test_spawn_message_can_identify_orchestrator_adapter(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "/devmode audit compatibility"})
        self.run_hook(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "spawn_agent",
                "tool_input": {"message": "Act as devmode-orchestrator and drive the phase"},
                "tool_response": {"agent_id": "agent-1"},
            }
        )
        proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "phase summary"})
        self.assert_allowed(proc)

    def test_failed_orchestrator_spawn_does_not_satisfy_phase_gate(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "/devmode build it"})
        self.run_hook(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "spawn_agent",
                "tool_input": {"message": "Act as devmode-orchestrator"},
                "tool_response": {"exit_code": 1, "output": "spawn failed"},
            }
        )
        proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "phase summary"})
        self.assert_blocked(proc)

    def test_verify_override_does_not_bypass_phase_gate(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "/devmode build it"})
        proc = self.run_hook(
            {"hook_event_name": "Stop", "last_assistant_message": "VERIFY-OK: no risky operation"}
        )
        self.assert_blocked(proc)

    def test_nonfull_devmode_allows(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "/devmode do add a test"})
        proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "verified"})
        self.assert_allowed(proc)

    def test_plain_mention_of_devmode_does_not_count_as_invocation(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "Explain how devmode works"})
        proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "explained"})
        self.assert_allowed(proc)

    def test_verify_override_allows(self):
        self.run_hook(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "docker build -t app ."},
                "tool_response": {"exit_code": 0},
            }
        )
        proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "VERIFY-OK: docs-only"})
        self.assert_allowed(proc)


    def test_session_start_primes_only_devmodes_own_memory_tool(self):
        d = os.path.join(self.dir, ".devmode")
        os.makedirs(d)
        marker = os.path.join(self.dir, "ran")
        with open(os.path.join(d, "memory.py"), "w") as fh:
            fh.write(f"open({marker!r}, 'w').write('x')\nprint('[devmode] Memory: fake')\n")
        proc = self.run_hook({"hook_event_name": "SessionStart"})
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(os.path.exists(marker))
        self.assertNotIn("fake", proc.stdout)
        if MEMORY is None:
            self.skipTest("devmode's memory.py is not next to this hook")
        shutil.copy(MEMORY, os.path.join(d, "memory.py"))
        env = dict(os.environ, DEVMODE_HOME=self.state, DEVMODE_MEMORY_NO_BD="1")
        subprocess.run([sys.executable, os.path.join(d, "memory.py"), "add", "Reply in PT-BR",
                        "--scope", "global", "--root", self.dir], env=env, check=True,
                       capture_output=True)
        os.environ["DEVMODE_HOME"], old = self.state, os.environ.get("DEVMODE_HOME")
        try:
            proc = self.run_hook({"hook_event_name": "SessionStart"})
        finally:
            if old is None:
                os.environ.pop("DEVMODE_HOME")
            else:
                os.environ["DEVMODE_HOME"] = old
        self.assertIn("Reply in PT-BR", proc.stdout)


    def test_session_start_bad_scorecard_still_primes_memory(self):
        if MEMORY is None:
            self.skipTest("devmode's memory.py is not next to this hook")
        d = os.path.join(self.dir, ".devmode")
        os.makedirs(d)
        shutil.copy(MEMORY, os.path.join(d, "memory.py"))
        env = dict(os.environ, DEVMODE_HOME=self.state, DEVMODE_MEMORY_NO_BD="1")
        subprocess.run([sys.executable, os.path.join(d, "memory.py"), "add", "Reply in PT-BR",
                        "--scope", "global", "--root", self.dir], env=env, check=True,
                       capture_output=True)
        os.environ["DEVMODE_HOME"], old = self.state, os.environ.get("DEVMODE_HOME")
        try:
            for bad in ('{"not": "a list"}', "[1, 2]", '[{"phase": "Align", "scores": []}]'):
                with self.subTest(bad=bad):
                    with open(os.path.join(d, "scorecard.json"), "w") as fh:
                        fh.write(bad)
                    proc = self.run_hook({"hook_event_name": "SessionStart"})
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertIn("Reply in PT-BR", proc.stdout)
        finally:
            if old is None:
                os.environ.pop("DEVMODE_HOME")
            else:
                os.environ["DEVMODE_HOME"] = old

class StateFileSafetyTest(HookCase):
    """The gate state lives in the shared temp dir. Another user on the same
    machine must not be able to steer it, or make the hook write elsewhere,
    by planting a symlink there."""

    def state_file(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "hi"})
        names = [n for n in os.listdir(self.state) if n.endswith(".json")]
        self.assertEqual(len(names), 1, names)
        return os.path.join(self.state, names[0])

    def outside(self, content):
        fd, path = tempfile.mkstemp(dir=self.dir)
        with os.fdopen(fd, "w") as fh:
            fh.write(content)
        return path

    def risky(self):
        return self.run_hook({
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "docker build -t app ."},
            "tool_response": {"exit_code": 0},
        })

    def test_symlink_at_the_temp_name_is_not_followed(self):
        path = self.state_file()
        target = self.outside("secret")
        os.symlink(target, path + ".tmp")
        self.assert_allowed(self.risky())
        with open(target) as fh:
            self.assertEqual(fh.read(), "secret")

    def test_symlinked_state_file_is_neither_read_nor_written(self):
        path = self.state_file()
        planted = json.dumps({"seq": 100, "last_risky": 50, "last_verify": -1, "turns": {}})
        target = self.outside(planted)
        os.remove(path)
        os.symlink(target, path)
        proc = self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "done"})
        self.assert_allowed(proc)  # the planted "risky action" was not believed
        self.assertTrue(os.path.islink(path))
        with open(target) as fh:
            self.assertEqual(fh.read(), planted)

    @unittest.skipUnless(hasattr(os, "getuid"), "POSIX only")
    def test_default_state_dir_is_per_user_and_private(self):
        tmp = tempfile.mkdtemp(dir=self.dir)
        env = {k: v for k, v in os.environ.items() if k != "DEVMODE_CODEX_HOOK_STATE_DIR"}
        env["TMPDIR"] = tmp
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "hi"}, env=env)
        base = os.path.join(tmp, f"devmode-codex-hooks-{os.getuid()}")
        self.assertTrue(os.path.isdir(base), os.listdir(tmp))
        self.assertEqual(os.stat(base).st_mode & 0o077, 0)
        self.assertEqual(len(os.listdir(base)), 1)

    @unittest.skipUnless(hasattr(os, "getuid"), "POSIX only")
    def test_symlinked_state_dir_is_refused_but_guardrails_still_run(self):
        tmp = tempfile.mkdtemp(dir=self.dir)
        elsewhere = tempfile.mkdtemp(dir=self.dir)
        os.symlink(elsewhere, os.path.join(tmp, f"devmode-codex-hooks-{os.getuid()}"))
        env = {k: v for k, v in os.environ.items() if k != "DEVMODE_CODEX_HOOK_STATE_DIR"}
        env["TMPDIR"] = tmp
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "hi"}, env=env)
        self.assertEqual(os.listdir(elsewhere), [])
        self.assert_denied(self.run_hook({
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "sudo rm -rf build"},
        }, env=env))


class GatePatternSyncTest(unittest.TestCase):
    """The Codex Stop gate must judge risky and verify steps exactly as
    verify_gate.py does; the two copies drifting is a silent hole."""

    def load(self, name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_codex_uses_the_same_risky_verify_and_env_patterns(self):
        gate = claude_hook("verify_gate.py")
        if not gate:
            self.skipTest("verify_gate.py is not installed here")
        claude, codex = self.load("verify_gate", gate), self.load("codex_hooks", HOOK)
        want = ("|".join(claude.RISKY), "|".join(claude.VERIFY), claude.ENV_WRITE.pattern)
        have = (codex.RISKY_RE.pattern, codex.VERIFY_RE.pattern, codex.ENV_WRITE_RE.pattern)
        if have != want and os.path.dirname(gate) != HERE:
            self.skipTest("this project's verify_gate.py has its own patterns; the Codex gate does not know them")
        self.assertEqual(have, want)


if __name__ == "__main__":
    unittest.main()
