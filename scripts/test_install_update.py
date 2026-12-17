"""Installer and updater behavior: the shared wiring helper, --force backups,
symlink containment and the Codex config merge.

Every run happens in a temp project with HOME pointed at a temp dir, so no test
can reach the real home folder.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
LAYER = ROOT / "integrations" / "conductor-beads"
INSTALL = LAYER / "install.sh"
UPDATE = LAYER / "update.sh"
WIRING = LAYER / "wiring.py"
TEMPLATE_TOML = LAYER / "templates" / "codex.config.toml"

CLAUDE = 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/%s"'
CODEX = 'python3 "$(git rev-parse --show-toplevel 2>/dev/null || pwd)/.codex/hooks/codex_hooks.py"'


def command_group(command: str, matcher: str | None = None) -> dict:
    group: dict = {}
    if matcher is not None:
        group["matcher"] = matcher
    group["hooks"] = [{"type": "command", "command": command}]
    return group


def codex_group(matcher: str | None = None, **handler: object) -> dict:
    group: dict = {"hooks": [{"type": "command", "command": CODEX, **handler}]}
    if matcher is not None:
        group["matcher"] = matcher
    return group


CUSTOM_SETTINGS = {
    "permissions": {"allow": ["Bash(ls)"]},
    "hooks": {
        "PreToolUse": [command_group("custom-pre", "Bash")],
        "SessionEnd": [command_group("custom-end")],
    },
}

GATED_SETTINGS = {
    "permissions": {"allow": ["Bash(ls)"]},
    "hooks": {
        "PreToolUse": [
            command_group("custom-pre", "Bash"),
            command_group(CLAUDE % "guardrails.py", "Bash|Write|Edit|MultiEdit|NotebookEdit"),
        ],
        "SessionEnd": [command_group("custom-end")],
        "Stop": [
            command_group(CLAUDE % "verify_gate.py"),
            command_group(CLAUDE % "devmode_phase_gate.py"),
        ],
        "SessionStart": [command_group(CLAUDE % "session_resume.py")],
    },
}

CUSTOM_CODEX = {"hooks": {"Stop": [command_group("custom-stop")]}}

WIRED_CODEX = {
    "hooks": {
        "Stop": [command_group("custom-stop"), codex_group(timeout=30)],
        "SessionStart": [
            codex_group(
                "startup|resume|clear|compact",
                statusMessage="Loading devmode resume context",
                additionalContextLimit=5000,
            )
        ],
        "UserPromptSubmit": [codex_group()],
        "PreToolUse": [
            codex_group(
                "Bash|apply_patch|Edit|Write|MultiEdit|NotebookEdit",
                statusMessage="Checking devmode guardrails",
            )
        ],
        "PostToolUse": [
            codex_group("Bash|apply_patch|Edit|Write|MultiEdit|NotebookEdit|Agent|spawn_agent")
        ],
    },
    "description": "devmode Codex compatibility hooks.",
}


class InstallerCase(unittest.TestCase):
    """A temp project and a temp HOME for every test."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="devmode-installer-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.project = self.tmp / "project"
        self.project.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), DEVMODE_HOME=str(self.home / ".devmode"))

    def run_script(self, script: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            [str(script), *args], cwd=ROOT, capture_output=True, text=True, env=self.env
        )
        if check:
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        return proc

    def install(self, *flags: str, check: bool = True) -> subprocess.CompletedProcess:
        return self.run_script(INSTALL, str(self.project), *flags, check=check)

    def update(self, check: bool = True) -> subprocess.CompletedProcess:
        return self.run_script(UPDATE, str(self.project), check=check)

    @staticmethod
    def backup_name(relative: str) -> str:
        """Where a backup of <relative> lands under one stamp: a leading dot
        becomes `dot-` and the last part gains `.bak`, so no backed-up skill,
        CLAUDE.md or AGENTS.md is ever discovered by a host."""
        parts = ["dot-" + p[1:] if p.startswith(".") else p for p in relative.split("/")]
        parts[-1] += ".bak"
        return "/".join(parts)

    def backups(self, relative: str) -> list[Path]:
        root = self.project / ".devmode" / "backups"
        name = self.backup_name(relative)
        return sorted(p / name for p in root.glob("*") if (p / name).exists() or (p / name).is_symlink())

    def write(self, relative: str, text: str) -> Path:
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def read(self, relative: str) -> str:
        return (self.project / relative).read_text(encoding="utf-8")

    def wiring(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            ["python3", str(WIRING), *args], cwd=ROOT, capture_output=True, text=True, env=self.env
        )
        if check:
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        return proc


class WiringPinTests(InstallerCase):
    """Byte-for-byte pins of what install and update write, so the wiring can
    move into one shared helper with no change a project would see."""

    def test_install_and_update_wire_the_gates_byte_for_byte(self) -> None:
        self.write(".claude/settings.json", json.dumps(CUSTOM_SETTINGS))
        self.write(".codex/hooks.json", json.dumps(CUSTOM_CODEX))

        self.install("--with-guardrails")
        self.assertEqual(json.dumps(GATED_SETTINGS, indent=2), self.read(".claude/settings.json"))
        self.assertEqual(json.dumps(WIRED_CODEX, indent=2), self.read(".codex/hooks.json"))

        self.update()
        self.assertEqual(json.dumps(GATED_SETTINGS, indent=2), self.read(".claude/settings.json"))
        self.assertEqual(json.dumps(WIRED_CODEX, indent=2), self.read(".codex/hooks.json"))

    def test_default_install_and_update_wire_only_the_memory_hook(self) -> None:
        self.write(".claude/settings.json", json.dumps(CUSTOM_SETTINGS))
        expected = json.loads(json.dumps(CUSTOM_SETTINGS))
        expected["hooks"]["SessionStart"] = [command_group(CLAUDE % "session_resume.py")]

        self.install()
        self.assertEqual(json.dumps(expected, indent=2), self.read(".claude/settings.json"))
        self.update()
        self.assertEqual(json.dumps(expected, indent=2), self.read(".claude/settings.json"))

    def test_no_session_hook_with_gates_wires_no_session_start(self) -> None:
        self.install("--with-guardrails", "--no-session-hook")
        settings = json.loads(self.read(".claude/settings.json"))
        self.assertEqual(
            ["PreToolUse", "Stop"], list(settings["hooks"]), "no SessionStart, in this order"
        )
        codex = json.loads(self.read(".codex/hooks.json"))
        self.assertEqual(
            ["UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"], list(codex["hooks"])
        )

    def test_codex_config_merge_output_is_pinned(self) -> None:
        self.install()
        template = TEMPLATE_TOML.read_text(encoding="utf-8")
        drifted = template.replace("max_concurrent_threads_per_session = 8\n", "").replace(
            "65536", "32768"
        )
        self.write(
            ".codex/config.toml",
            'model_reasoning_effort = "high"\n' + drifted + '\n[mcp_servers.local]\ncommand = "echo"\n',
        )

        proc = self.update()

        self.assertEqual(
            'model_reasoning_effort = "high"\n' + template + '\n[mcp_servers.local]\ncommand = "echo"\n',
            self.read(".codex/config.toml"),
        )
        self.assertIn(
            ".codex/config.toml: refreshed project_doc_max_bytes; "
            "added agents.max_concurrent_threads_per_session",
            proc.stdout,
        )

    def test_user_owned_codex_config_merge_output_is_pinned(self) -> None:
        self.install()
        self.write(".codex/config.toml", "project_doc_max_bytes = 1024\n[features]\nhooks = false\n")

        proc = self.update()

        self.assertEqual(
            "project_doc_max_bytes = 1024\n[features]\nhooks = false\nmulti_agent = true\n\n"
            "[agents]\nmax_concurrent_threads_per_session = 8\n",
            self.read(".codex/config.toml"),
        )
        self.assertIn(
            "added features.multi_agent, agents.max_concurrent_threads_per_session; "
            "kept your value for project_doc_max_bytes, features.hooks (no devmode marker)",
            proc.stdout,
        )


class SharedWiringTests(InstallerCase):
    """install.sh and update.sh call one helper instead of carrying copies."""

    def test_scripts_carry_no_inline_python(self) -> None:
        for script in (INSTALL, UPDATE):
            text = script.read_text(encoding="utf-8")
            for heredoc in ("<<'PY'", "<<'VERIFY'"):
                self.assertFalse(heredoc in text, f"{script.name} still inlines Python ({heredoc})")
            self.assertTrue('. "$SCRIPT_DIR/common.sh"' in text, f"{script.name} does not source common.sh")
            self.assertTrue('python3 "$WIRING"' in text, f"{script.name} does not call wiring.py")
        self.assertIn("/wiring.py", (LAYER / "common.sh").read_text(encoding="utf-8"))

    def test_shell_helpers_are_defined_once(self) -> None:
        common = (LAYER / "common.sh").read_text(encoding="utf-8")
        for function in ("adapter_target_is_safe()", "validate_json_file()", "append_agents_pointer()",
                         "back_up()"):
            self.assertIn(function, common)
            for script in (INSTALL, UPDATE):
                self.assertFalse(function in script.read_text(encoding="utf-8"), f"{script.name} redefines {function}")

    def test_helper_wires_claude_gates_like_the_installer(self) -> None:
        settings = self.write(".claude/settings.json", json.dumps(CUSTOM_SETTINGS))
        self.wiring("claude-gates", str(settings))
        self.wiring("claude-gates", str(settings))  # idempotent
        self.assertEqual(json.dumps(GATED_SETTINGS, indent=2), settings.read_text(encoding="utf-8"))
        self.wiring("check-claude-gates", str(settings))

    def test_helper_check_fails_when_a_gate_is_missing(self) -> None:
        settings = self.write(".claude/settings.json", json.dumps(CUSTOM_SETTINGS))
        self.assertEqual(1, self.wiring("check-claude-gates", str(settings), check=False).returncode)

    def test_helper_wires_codex_hooks_like_the_installer(self) -> None:
        hooks = self.write(".codex/hooks.json", json.dumps(CUSTOM_CODEX))
        self.wiring("codex-hooks", str(hooks))
        self.wiring("codex-hooks", str(hooks))
        self.assertEqual(json.dumps(WIRED_CODEX, indent=2), hooks.read_text(encoding="utf-8"))

    def test_helper_refuses_invalid_json_and_leaves_it(self) -> None:
        settings = self.write(".claude/settings.json", "{ not json\n")
        for command in ("validate-json", "claude-gates", "session-hook"):
            proc = self.wiring(command, str(settings), check=False)
            self.assertEqual(1, proc.returncode, command)
            self.assertIn("invalid JSON", proc.stderr, command)
        self.assertEqual("{ not json\n", settings.read_text(encoding="utf-8"))


class WiringUsageTests(InstallerCase):
    def test_usage_lists_every_command(self) -> None:
        proc = self.wiring(check=False)
        self.assertEqual(2, proc.returncode)
        for command in ("validate-json", "codex-hooks", "codex-config", "--may-adopt", "beads-off", "inside"):
            self.assertIn(command, proc.stderr)


class SessionHookOffTests(InstallerCase):
    """Re-running install with --no-session-hook must take devmode's own
    SessionStart entry out again, not only report it off. Every other hook,
    a look-alike included, stays exactly where the user put it."""

    LOOKALIKE = 'python3 "$CLAUDE_PROJECT_DIR/tools/session_resume.py"'

    def user_settings(self) -> dict:
        settings = json.loads(json.dumps(CUSTOM_SETTINGS))
        settings["hooks"]["SessionStart"] = [command_group("custom-start"), command_group(self.LOOKALIKE)]
        return settings

    def session_commands(self, settings: dict) -> list[str]:
        return [h["command"] for g in settings["hooks"].get("SessionStart", []) for h in g["hooks"]]

    def test_rerun_without_gates_removes_only_devmode_session_hook(self) -> None:
        self.write(".claude/settings.json", json.dumps(self.user_settings()))
        self.install()
        self.assertIn(CLAUDE % "session_resume.py",
                      self.session_commands(json.loads(self.read(".claude/settings.json"))))

        proc = self.install("--no-session-hook")

        self.assertEqual(json.dumps(self.user_settings(), indent=2), self.read(".claude/settings.json"))
        self.assertIn("memory hook: off", proc.stdout)
        self.assertIn("removed", proc.stdout)

        again = self.install("--no-session-hook")
        self.assertEqual(json.dumps(self.user_settings(), indent=2), self.read(".claude/settings.json"))
        self.assertNotIn("removed", again.stdout)
        self.update()
        self.assertEqual(json.dumps(self.user_settings(), indent=2), self.read(".claude/settings.json"))

    def test_rerun_with_gates_removes_devmode_session_hooks_on_both_hosts(self) -> None:
        self.write(".claude/settings.json", json.dumps(self.user_settings()))
        self.install("--with-guardrails")

        self.install("--with-guardrails", "--no-session-hook")

        settings = json.loads(self.read(".claude/settings.json"))
        self.assertEqual(["custom-start", self.LOOKALIKE], self.session_commands(settings))
        self.wiring("check-claude-gates", str(self.project / ".claude/settings.json"), "--no-session")
        codex = json.loads(self.read(".codex/hooks.json"))
        self.assertNotIn("SessionStart", codex["hooks"])
        self.assertIn("Stop", codex["hooks"], "the other Codex gates stay wired")

        before = (self.read(".claude/settings.json"), self.read(".codex/hooks.json"))
        self.install("--with-guardrails", "--no-session-hook")
        self.update()
        self.assertEqual(before, (self.read(".claude/settings.json"), self.read(".codex/hooks.json")))

    def test_rerun_without_gates_also_takes_the_codex_session_hook_out(self) -> None:
        self.install("--with-guardrails")
        self.assertIn("SessionStart", json.loads(self.read(".codex/hooks.json"))["hooks"])

        self.install("--no-session-hook")

        codex = json.loads(self.read(".codex/hooks.json"))
        self.assertNotIn("SessionStart", codex["hooks"])
        self.assertIn("Stop", codex["hooks"], "the other Codex gates stay wired")
        self.assertNotIn(CLAUDE % "session_resume.py",
                         self.session_commands(json.loads(self.read(".claude/settings.json"))))

    def test_shared_group_keeps_the_user_hook(self) -> None:
        settings = self.write(".claude/settings.json", json.dumps({"hooks": {"SessionStart": [
            {"matcher": "startup", "hooks": [
                {"type": "command", "command": "custom-start"},
                {"type": "command", "command": CLAUDE % "session_resume.py"},
            ]},
        ]}}))

        self.wiring("session-hook", str(settings), "--no-session")

        self.assertEqual(
            {"hooks": {"SessionStart": [{"matcher": "startup", "hooks": [
                {"type": "command", "command": "custom-start"}]}]}},
            json.loads(settings.read_text(encoding="utf-8")),
        )


STAMP = r"\d{8}T\d{6}Z"


class ForceBackupTests(InstallerCase):
    """--force replaces devmode's files but never destroys the user's copy."""

    def test_force_moves_every_user_file_aside_before_replacing_it(self) -> None:
        self.write("CLAUDE.md", "my claude rules\n")
        self.write("AGENTS.md", "my codex rules\n")
        self.write(".claude/skills/tdd/SKILL.md", "my tdd skill\n")
        self.write(".claude/skills/tdd/notes.md", "my notes\n")
        self.write(".codex/config.toml", 'model = "mine"\n')

        proc = self.install("--force")

        for relative, content in (
            ("CLAUDE.md", "my claude rules\n"),
            ("AGENTS.md", "my codex rules\n"),
            (".codex/config.toml", 'model = "mine"\n'),
        ):
            backups = self.backups(relative)
            self.assertEqual(1, len(backups), relative)
            self.assertRegex(str(backups[0].relative_to(self.project)),
                             r"^\.devmode/backups/" + STAMP + "/" + re.escape(self.backup_name(relative)) + "$")
            self.assertEqual(content, backups[0].read_text(encoding="utf-8"))
            self.assertIn(str(backups[0].relative_to(self.project)), proc.stdout)
            self.assertNotEqual(content, self.read(relative), f"--force did not replace {relative}")

        skill_backups = self.backups(".claude/skills/tdd")
        self.assertEqual(1, len(skill_backups))
        self.assertEqual("my tdd skill\n", (skill_backups[0] / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual("my notes\n", (skill_backups[0] / "notes.md").read_text(encoding="utf-8"))
        self.assertIn(str(skill_backups[0].relative_to(self.project)), proc.stdout)
        self.assertEqual(
            (ROOT / "skills/tdd/SKILL.md").read_text(encoding="utf-8"), self.read(".claude/skills/tdd/SKILL.md")
        )
        self.assertFalse((self.project / ".claude/skills/tdd/notes.md").exists())

    def test_force_rerun_backs_up_nothing_that_already_matches(self) -> None:
        self.install()
        self.install("--force")
        self.assertFalse((self.project / ".devmode" / "backups").exists())

    def test_force_keeps_a_custom_codex_skill_link(self) -> None:
        self.install("--codex-full")
        link = self.project / ".agents/skills/tdd"
        link.unlink()
        link.symlink_to("../../.claude/skills/grill-me")

        proc = self.install("--codex-full", "--force")

        self.assertEqual(Path("../../.claude/skills/tdd"), Path(os.readlink(link)))
        backups = self.backups(".agents/skills/tdd")
        self.assertEqual(1, len(backups))
        self.assertTrue(backups[0].is_symlink())
        self.assertEqual(Path("../../.claude/skills/grill-me"), Path(os.readlink(backups[0])))
        self.assertIn(str(backups[0].relative_to(self.project)), proc.stdout)

    def test_help_says_force_keeps_a_backup(self) -> None:
        help_text = self.run_script(INSTALL, "--help").stdout
        self.assertIn(".devmode/backups/", help_text)

    def test_a_backed_up_skill_is_kept_out_of_the_skill_folders(self) -> None:
        self.write(".claude/skills/tdd/SKILL.md", "my tdd skill\n")
        self.write("CLAUDE.md", "my claude rules\n")
        self.write("AGENTS.md", "my codex rules\n")
        self.install("--force")
        root = self.project / ".devmode" / "backups"
        found = [p.relative_to(root) for p in root.rglob("*")]
        self.assertTrue(found)
        for path in found:
            self.assertFalse(any(part.startswith(".") for part in path.parts), path)
            self.assertNotIn(path.name, ("CLAUDE.md", "AGENTS.md"), path)
        for folder in (".claude/skills", ".agents/skills"):
            base = self.project / folder
            if base.exists():
                self.assertEqual([], [p.name for p in base.iterdir() if "bak" in p.name], folder)


class UpdateBackupTests(InstallerCase):
    """update replaces devmode's managed skills and files. What the user
    edited or added inside them is moved aside first, the same way
    install --force keeps it; what already matches is replaced silently."""

    def all_backups(self) -> list[str]:
        root = self.project / ".devmode" / "backups"
        if not root.exists():
            return []
        return sorted(str(p.relative_to(root).parent) + "|" + p.name
                      for stamp in root.iterdir() for p in stamp.rglob("*.bak"))

    def test_update_backs_up_an_edited_skill_and_file_before_replacing(self) -> None:
        self.install()
        self.write(".claude/skills/tdd/SKILL.md", "my tdd skill\n")
        self.write(".claude/skills/tdd/mine.md", "my own notes\n")
        self.write(".claude/commands/devmode.md", "my command\n")

        proc = self.update()

        skill = self.backups(".claude/skills/tdd")
        self.assertEqual(1, len(skill))
        self.assertRegex(str(skill[0].relative_to(self.project)),
                         r"^\.devmode/backups/" + STAMP + r"/dot-claude/skills/tdd\.bak$")
        self.assertEqual("my tdd skill\n", (skill[0] / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual("my own notes\n", (skill[0] / "mine.md").read_text(encoding="utf-8"))
        command = self.backups(".claude/commands/devmode.md")
        self.assertEqual(1, len(command))
        self.assertEqual("my command\n", command[0].read_text(encoding="utf-8"))
        for backup in skill + command:
            self.assertIn(str(backup.relative_to(self.project)), proc.stdout)

        self.assertEqual((ROOT / "skills/tdd/SKILL.md").read_text(encoding="utf-8"),
                         self.read(".claude/skills/tdd/SKILL.md"))
        self.assertFalse((self.project / ".claude/skills/tdd/mine.md").exists())
        self.assertEqual((LAYER / "commands/devmode.md").read_text(encoding="utf-8"),
                         self.read(".claude/commands/devmode.md"))
        self.assertEqual(2, len(self.all_backups()), "only what was edited is backed up")

        before = self.all_backups()
        self.update()
        self.assertEqual(before, self.all_backups(), "an unchanged update keeps no new backup")

    def test_update_backs_up_a_retired_skill_before_removing_it(self) -> None:
        self.install()
        self.write(".claude/skills/ux-design/SKILL.md", "my important notes\n")
        with open(self.project / ".devmode/managed-files", "a", encoding="utf-8") as managed:
            managed.write(".claude/skills/ux-design/\n")

        proc = self.update()

        self.assertFalse((self.project / ".claude/skills/ux-design").exists())
        kept = self.backups(".claude/skills/ux-design")
        self.assertEqual(1, len(kept))
        self.assertEqual("my important notes\n", (kept[0] / "SKILL.md").read_text(encoding="utf-8"))
        self.assertIn(str(kept[0].relative_to(self.project)), proc.stdout)

    def test_update_with_nothing_edited_backs_up_nothing(self) -> None:
        self.install("--with-guardrails")
        self.update()
        self.assertFalse((self.project / ".devmode" / "backups").exists())

    def test_update_stops_before_replacing_when_backups_lead_outside(self) -> None:
        self.install()
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.project / ".devmode" / "backups").symlink_to(outside)
        self.write(".claude/skills/tdd/SKILL.md", "my tdd skill\n")

        proc = self.update(check=False)

        self.assertNotEqual(0, proc.returncode)
        self.assertIn(".devmode/backups leads outside the project", proc.stderr)
        self.assertEqual("my tdd skill\n", self.read(".claude/skills/tdd/SKILL.md"))
        self.assertEqual([], list(outside.iterdir()))


class SymlinkContainmentTests(InstallerCase):
    """A target repo can ship symlinks. install and update must never write
    through one that leads outside the project (say, to the user's own
    ~/.claude); links that stay inside the project work as before."""

    def setUp(self) -> None:
        super().setUp()
        self.outside = self.tmp / "outside"
        self.outside.mkdir()

    def snapshot(self) -> dict[str, bytes | str]:
        state: dict[str, bytes | str] = {}
        for path in sorted(self.outside.rglob("*")):
            key = str(path.relative_to(self.outside))
            if path.is_symlink():
                state[key] = "link:" + os.readlink(path)
            elif path.is_file():
                state[key] = path.read_bytes()
            else:
                state[key] = "dir"
        return state

    def link(self, relative: str, target: Path) -> Path:
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
        return path

    def test_install_never_writes_through_a_linked_folder(self) -> None:
        user_claude = self.outside / "dot-claude"
        user_claude.mkdir()
        (user_claude / "settings.json").write_text('{"hooks": {}}', encoding="utf-8")
        self.link(".claude", user_claude)
        before = self.snapshot()

        proc = self.install("--with-guardrails")

        self.assertEqual(before, self.snapshot(), "install wrote outside the project")
        self.assertIn("outside the project", proc.stdout + proc.stderr)
        self.assertIn(".claude", proc.stdout + proc.stderr)
        self.assertTrue((self.project / "conductor/workflow.md").is_file(), "the rest must still install")

    def test_install_never_writes_through_linked_files(self) -> None:
        settings = self.outside / "settings.json"
        settings.write_text('{"hooks": {}}', encoding="utf-8")
        rules = self.outside / "CLAUDE.md"
        rules.write_text("user-level rules\n", encoding="utf-8")
        agents = self.outside / "AGENTS.md"
        agents.write_text("user-level codex rules\n", encoding="utf-8")
        self.link(".claude/settings.json", settings)
        self.link("CLAUDE.md", rules)
        self.link("AGENTS.md", agents)
        before = self.snapshot()

        proc = self.install()

        self.assertEqual(before, self.snapshot(), "install wrote through a link")
        self.assertIn("outside the project", proc.stdout + proc.stderr)
        self.assertTrue((self.project / "CLAUDE.md").is_symlink(), "the link itself is left alone")

    def test_force_does_not_replace_or_follow_an_outside_link(self) -> None:
        rules = self.outside / "CLAUDE.md"
        rules.write_text("user-level rules\n", encoding="utf-8")
        self.link("CLAUDE.md", rules)
        before = self.snapshot()

        self.install("--force")

        self.assertEqual(before, self.snapshot())
        self.assertTrue((self.project / "CLAUDE.md").is_symlink())
        self.assertFalse((self.project / ".devmode" / "backups").exists(), "an outside link is never backed up")

    def test_update_never_writes_through_an_outside_link(self) -> None:
        self.install("--with-guardrails")
        settings = self.outside / "settings.json"
        settings.write_text('{"hooks": {}}', encoding="utf-8")
        config = self.outside / "config.toml"
        config.write_text("project_doc_max_bytes = 1\n", encoding="utf-8")
        skill = self.outside / "tdd"
        skill.mkdir()
        (skill / "SKILL.md").write_text("user-level skill\n", encoding="utf-8")
        for relative, target in (
            (".claude/settings.json", settings),
            (".codex/config.toml", config),
            (".claude/skills/tdd", skill),
        ):
            path = self.project / relative
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
            path.symlink_to(target)
        before = self.snapshot()

        proc = self.update()

        self.assertEqual(before, self.snapshot(), "update wrote through a link")
        output = proc.stdout + proc.stderr
        for relative in (".claude/settings.json", ".codex/config.toml", ".claude/skills/tdd"):
            self.assertIn(relative, output)
        self.assertIn("outside the project", output)

    def test_state_folder_linked_outside_refuses_before_writing(self) -> None:
        state = self.outside / "state"
        state.mkdir()
        self.link(".devmode", state)
        before = self.snapshot()

        proc = self.install(check=False)

        self.assertNotEqual(0, proc.returncode)
        self.assertIn(".devmode", proc.stderr)
        self.assertEqual(before, self.snapshot())
        self.assertFalse((self.project / "CLAUDE.md").exists(), "refusal must come before any write")

        proc = self.update(check=False)
        self.assertNotEqual(0, proc.returncode)
        self.assertEqual(before, self.snapshot())

    def test_links_that_stay_inside_the_project_still_work(self) -> None:
        real = self.project / "config" / "codex"
        real.mkdir(parents=True)
        self.link(".codex", Path("config/codex"))

        self.install()
        self.assertTrue((real / "config.toml").is_file())
        (real / "config.toml").write_text(
            (real / "config.toml").read_text(encoding="utf-8").replace("65536", "1"), encoding="utf-8"
        )

        self.update()
        self.assertIn("project_doc_max_bytes = 65536", (real / "config.toml").read_text(encoding="utf-8"))


class CodexConfigShapeTests(InstallerCase):
    """update merges .codex/config.toml line by line. When the file uses a TOML
    shape that merge cannot edit safely, or Python cannot check it, update must
    leave it untouched, say what to add by hand, and not claim it as managed."""

    def install_with_config(self, text: str) -> Path:
        path = self.write(".codex/config.toml", text)
        self.install()
        self.assertEqual(text, path.read_text(encoding="utf-8"), "install must keep a user config")
        self.assertNotIn(".codex/config.toml", self.read(".devmode/managed-files").splitlines())
        return path

    def assert_refused(self, path: Path, text: str, proc: subprocess.CompletedProcess, *hand: str) -> None:
        self.assertEqual(text, path.read_text(encoding="utf-8"), "the config must be left untouched")
        self.assertNotIn(".codex/config.toml", self.read(".devmode/managed-files").splitlines())
        output = proc.stdout + proc.stderr
        self.assertIn(".codex/config.toml left untouched", output)
        self.assertIn("by hand", output)
        for line in hand:
            self.assertIn(line, output)

    def test_a_user_config_with_no_devmode_key_is_not_adopted(self) -> None:
        path = self.install_with_config('model = "o3"\n')

        proc = self.update()

        text = path.read_text(encoding="utf-8")
        self.assertNotIn("devmode-managed", text.splitlines()[0])
        self.assertIn('model = "o3"', text)
        self.assertNotIn(".codex/config.toml", self.read(".devmode/managed-files").splitlines())
        self.assertIn("no devmode marker", proc.stdout + proc.stderr)

    def test_a_user_config_stays_theirs_on_every_later_update(self) -> None:
        path = self.install_with_config('model = "o3"\n')
        self.update()

        proc = self.update()

        text = path.read_text(encoding="utf-8")
        self.assertNotIn("devmode-managed", text)
        self.assertNotIn(".codex/config.toml", self.read(".devmode/managed-files").splitlines())
        self.assertIn("no devmode marker", proc.stdout + proc.stderr)
        path.write_text(text.replace("max_concurrent_threads_per_session = 8",
                                     "max_concurrent_threads_per_session = 2"), encoding="utf-8")

        self.update()

        self.assertIn("max_concurrent_threads_per_session = 2", path.read_text(encoding="utf-8"))

    def drop_marker(self) -> str:
        path = self.project / ".codex/config.toml"
        text = "".join(line for line in path.read_text(encoding="utf-8").splitlines(keepends=True)
                       if "devmode-managed:" not in line)
        path.write_text(text, encoding="utf-8")
        return text

    def test_deleting_the_marker_gives_the_file_to_the_user(self) -> None:
        # The marker line itself says: delete this line to own the file.
        self.install()
        self.assertIn(".codex/config.toml", self.read(".devmode/managed-files").splitlines())
        mine = self.drop_marker()

        proc = self.update()

        self.assertEqual(mine, self.read(".codex/config.toml"), "devmode took the file back")
        self.assertNotIn(".codex/config.toml", self.read(".devmode/managed-files").splitlines())
        self.assertIn("no devmode marker", proc.stdout + proc.stderr)

        self.update()

        self.assertEqual(mine, self.read(".codex/config.toml"), "a repeat update took the file back")
        self.assertNotIn(".codex/config.toml", self.read(".devmode/managed-files").splitlines())

    def test_an_old_marker_less_template_is_still_adopted(self) -> None:
        # An old devmode wrote the template without the marker and kept no
        # ownership manifest: the first update adopts the unmodified file.
        self.install()
        old = self.drop_marker()
        (self.project / ".devmode/managed-files").unlink()

        self.update()

        adopted = self.read(".codex/config.toml")
        first, rest = adopted.split("\n", 1)
        self.assertRegex(first, r"^# devmode-managed: codex-config v\d+")
        self.assertEqual(old, rest)
        self.assertIn(".codex/config.toml", self.read(".devmode/managed-files").splitlines())

        proc = self.update()

        self.assertEqual(adopted, self.read(".codex/config.toml"))
        self.assertIn(".codex/config.toml: already current", proc.stdout)

    def test_inline_table_is_left_untouched(self) -> None:
        text = "project_doc_max_bytes = 1024\nfeatures = { hooks = false }\n"
        path = self.install_with_config(text)

        proc = self.update()

        self.assert_refused(
            path, text, proc, "inline table", "features.multi_agent = true",
            "agents.max_concurrent_threads_per_session = 8",
        )

    def test_dotted_keys_in_a_managed_file_are_left_untouched(self) -> None:
        text = (
            "# devmode-managed: codex-config v1\n"
            "project_doc_max_bytes = 65536\n"
            "features.hooks = true\n"
            "[agents]\n"
            "max_concurrent_threads_per_session = 8\n"
        )
        path = self.install_with_config(text)

        proc = self.update()

        self.assert_refused(path, text, proc, "dotted keys", "features.multi_agent = true")
        self.assertNotIn("features.hooks = true,", proc.stdout, "a matching value needs no hand edit")

    def test_unparseable_toml_is_left_untouched(self) -> None:
        text = "project_doc_max_bytes = \n[features]\nhooks = true\n"
        path = self.install_with_config(text)

        proc = self.update()

        self.assert_refused(path, text, proc, "does not parse")

    def test_without_tomllib_a_drifted_config_is_left_untouched(self) -> None:
        text = "project_doc_max_bytes = 1024\n[features]\nhooks = false\n"
        path = self.install_with_config(text)
        shim = self.tmp / "no-tomllib"
        shim.mkdir()
        (shim / "tomllib.py").write_text('raise ImportError("no tomllib here")\n', encoding="utf-8")
        self.env["PYTHONPATH"] = str(shim)

        proc = self.update()

        self.assert_refused(path, text, proc, "Python 3.11", "features.multi_agent = true")

    def test_merge_that_would_break_the_file_is_refused(self) -> None:
        # A quoted key is the same key to TOML, but not to the line merge, which
        # would append a duplicate and leave a file Codex cannot load.
        text = '"project_doc_max_bytes" = 1024\n[features]\nhooks = true\nmulti_agent = true\n'
        path = self.install_with_config(text)

        proc = self.update()

        self.assert_refused(path, text, proc, "agents.max_concurrent_threads_per_session = 8")


if __name__ == "__main__":
    unittest.main()
