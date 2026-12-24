#!/usr/bin/env python3
"""Codex hook adapter for devmode.

Claude Code and Codex expose similar lifecycle events, but their hook wire
formats differ in enough places that sharing the same script would either weaken
one side or depend on unstable transcript details. This adapter preserves the
existing Claude files and implements the equivalent Codex behavior:

- PreToolUse safety guardrails.
- PostToolUse state tracking for risky actions and verification evidence.
- Stop verification gate and devmode-orchestrator gate.
- SessionStart warm-resume context.

Fail open on unexpected errors. A broken hook must not break an honest session.
"""
from __future__ import annotations

import glob
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from typing import Any

CRITERIA = ["correctness", "design", "testing", "safety", "clarity"]

RISKY_RE = re.compile(
    r"\bdocker\s+build\b"
    r"|\bdocker\s+compose\s+build\b"
    r"|\bdocker\s+compose\s+(up|restart|down)\b",
    re.IGNORECASE,
)
VERIFY_RE = re.compile(
    r"jobs/completed/"
    r"|\bdocker\s+run\b"
    r"|\bdocker\s+exec\b"
    r"|http_code"
    r"|\b(unittest|pytest|jest|vitest)\b"
    r"|\bdocker\s+ps\b"
    r"|/logs/.*\.log"
    r"|COMPLETED|All containers healthy|status\":\"success",
    re.IGNORECASE,
)
ENV_WRITE_RE = re.compile(r"(^|/)\.env(\.|$|\")")
# A project may add its own patterns in .devmode/verify-gate.json:
# {"risky": [regex, ...], "verify": [regex, ...]}. The installer never writes it.
PROJECT_PATTERNS = os.path.join(".devmode", "verify-gate.json")
VERIFY_OVERRIDE_RE = re.compile(r"VERIFY-OK:", re.IGNORECASE)
DEVMODE_OVERRIDE_RE = re.compile(r"DEVMODE-OK:", re.IGNORECASE)
FAILED_RESULT_RE = re.compile(
    r"\b(?:exit(?:ed)?(?: with)?(?: code)?|returncode)\s*[:=]?\s*[1-9]\d*\b"
    r"|\b[1-9]\d*\s+failed\b|\bcommand failed\b",
    re.IGNORECASE,
)
# Codex has no interactive "ask": an ask becomes a deny that only the user can lift. The deny shows a short
# id of the action; `DEVMODE-GUARDRAIL-OK <id>` in the USER's prompt (UserPromptSubmit), never in a command
# or in the agent's text, approves that one action, once, until the next prompt. A bare token approves
# nothing. The last PENDING_MAX denied actions stay pending. See _pre_tool_use and _user_prompt_submit.
GUARDRAIL_OVERRIDE = "DEVMODE-GUARDRAIL-OK"
GUARDRAIL_APPROVAL_RE = re.compile(re.escape(GUARDRAIL_OVERRIDE) + r"\s+([0-9a-f]{8})(?![0-9a-f])", re.IGNORECASE)
PENDING_MAX = 8
# The approval state lives in a folder the agent's own shell can write (same user), so touching it is
# guard wiring: it needs the user, like an edit to the hook settings. A seat belt, not a hard boundary.
STATE_DIR_ENV = "DEVMODE_CODEX_HOOK_STATE_DIR"
STATE_MARK_RE = re.compile(r"devmode-codex-hooks|" + STATE_DIR_ENV, re.IGNORECASE)

# The slash is optional: Codex Desktop resolves `/devmode`, but on CLI/IDE the
# launcher skill is reached through the `/skills` picker, so the prompt can carry
# the bare name. Requiring the slash left the gate inert exactly where the docs
# send those users. Anchored to a line start so prose ("the devmode gate…") misses.
DEVMODE_MARK_RE = re.compile(r"(?m)^\s*/?devmode\b", re.IGNORECASE)
# The token must END the argument or be followed by a space: see the note in
# devmode_phase_gate.py: `\b` also fires on punctuation, so `wiki-like docs
# feature` and `goal: ship the beta` would be misread as inline modes.
INLINE_RE = re.compile(r"^(c|do|wiki|update|goal|plan)(\s|$)", re.IGNORECASE)
LEAN_INLINE_RE = re.compile(r"^lean\s+(goal|plan)(\s|$)", re.IGNORECASE)
ORCH_RE = re.compile(r"devmode[-_]orchestrator", re.IGNORECASE)

ENV_RE = re.compile(r"\.env(rc)?(\b|$|[./\s'\"])")
SECRET_SUBSTR = ("id_rsa", "id_ed25519", ".pem", "credential", "secret", ".ssh/")


def _allow() -> int:
    return 0


def _print_json(payload: dict[str, Any]) -> int:
    print(json.dumps(payload))
    return 0


def _pretool_deny(reason: str) -> int:
    return _print_json(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    )


def _stop_block(reason: str) -> int:
    return _print_json({"decision": "block", "reason": reason})


def _safe_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=True)
    except Exception:
        return str(value)


def _project_root(cwd: str) -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd or os.getcwd(),
            text=True,
            capture_output=True,
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception:
        pass
    return os.path.abspath(cwd or os.getcwd())


def _project_patterns(root: str) -> tuple[list[str], list[str]]:
    """Extra (risky, verify) regexes from the project's verify-gate.json.
    Unreadable files and invalid regexes are skipped: the hook never breaks."""
    try:
        with open(os.path.join(root, PROJECT_PATTERNS), encoding="utf-8") as fh:
            cfg = json.load(fh)
    except Exception:
        return [], []
    out = []
    for key in ("risky", "verify"):
        good = []
        for pat in cfg.get(key) or [] if isinstance(cfg, dict) else []:
            if not str(pat).strip():
                continue  # an empty pattern would match every command
            try:
                re.compile(str(pat), re.IGNORECASE)
                good.append(str(pat))
            except re.error:
                pass
        out.append(good)
    return out[0], out[1]


def _load_project_patterns(root: str) -> None:
    global RISKY_RE, VERIFY_RE
    risky, verify = _project_patterns(root)
    if risky:
        RISKY_RE = _AnyOf([RISKY_RE] + risky)
    if verify:
        VERIFY_RE = _AnyOf([VERIFY_RE] + verify)


class _AnyOf:
    """Match if any pattern matches. Each one compiles on its own, so a project
    pattern may carry its own inline flags such as (?i)."""

    def __init__(self, patterns):
        self.res = [p if hasattr(p, "search") else re.compile(p, re.IGNORECASE) for p in patterns]

    def search(self, text):
        return any(r.search(text) for r in self.res)


def _private_dir(path: str) -> bool:
    """A real directory (not a symlink) that only this user can write to."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode):
        return False
    if hasattr(os, "getuid"):
        return st.st_uid == os.getuid() and not st.st_mode & 0o022
    return True


def _state_path(data: dict[str, Any], root: str) -> str:
    """Where this session's gate state lives, or "" when that place is not safe.
    The shared temp dir is writable by every user on the machine, so the default
    dir is per user, private, and refused if someone else planted it."""
    base = os.environ.get(STATE_DIR_ENV)
    if not base:
        uid = os.getuid() if hasattr(os, "getuid") else "user"
        base = os.path.join(tempfile.gettempdir(), f"devmode-codex-hooks-{uid}")
    session = str(data.get("session_id") or "no-session")
    digest = hashlib.sha256(f"{root}\0{session}".encode("utf-8")).hexdigest()[:24]
    try:
        os.makedirs(base, mode=0o700, exist_ok=True)
    except OSError:
        return ""
    if not _private_dir(base):
        return ""
    return os.path.join(base, f"{digest}.json")


def _load_state(path: str) -> dict[str, Any]:
    try:
        # O_NOFOLLOW: never read state through a planted symlink.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, encoding="utf-8") as fh:
            if os.path.islink(path):  # hosts without O_NOFOLLOW
                raise OSError("state path is a symlink")
            data = json.load(fh)
        if isinstance(data, dict):
            data.setdefault("seq", 0)
            data.setdefault("last_risky", -1)
            data.setdefault("last_verify", -1)
            data.setdefault("turns", {})
            return data
    except Exception:
        pass
    return {"seq": 0, "last_risky": -1, "last_verify": -1, "turns": {}}


def _save_state(path: str, state: dict[str, Any]) -> None:
    """Write via a fresh temp file (O_EXCL, so never through a planted link) and
    an atomic rename; refuse a state path that is itself a symlink."""
    if not path or os.path.islink(path):
        return
    try:
        fd, tmp = tempfile.mkstemp(prefix=".state-", suffix=".tmp", dir=os.path.dirname(path))
    except Exception:
        return
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _bump(state: dict[str, Any]) -> int:
    state["seq"] = int(state.get("seq") or 0) + 1
    return int(state["seq"])


def _trim_turns(state: dict[str, Any]) -> None:
    turns = state.get("turns")
    if not isinstance(turns, dict) or len(turns) <= 30:
        return
    ordered = sorted(
        turns.items(),
        key=lambda item: int((item[1] or {}).get("seq") or 0),
        reverse=True,
    )
    state["turns"] = dict(ordered[:30])


def _tool_input(data: dict[str, Any]) -> dict[str, Any]:
    value = data.get("tool_input")
    return value if isinstance(value, dict) else {}


def _command_from_input(tool_input: dict[str, Any]) -> str:
    return str(tool_input.get("command") or tool_input.get("cmd") or "")


def _paths_from_patch(patch: str) -> list[str]:
    paths: list[str] = []
    for line in patch.splitlines():
        m = re.match(r"\*\*\* (?:Add|Update|Delete) File: (.+)$", line)
        if m:
            paths.append(m.group(1).strip())
    return paths


def _tool_blob(tool_name: str, tool_input: dict[str, Any], tool_response: Any = None) -> str:
    bits = [tool_name, _command_from_input(tool_input)]
    for key in ("file_path", "path"):
        if tool_input.get(key):
            bits.append(str(tool_input[key]))
    cmd = _command_from_input(tool_input)
    if tool_name == "apply_patch" and cmd:
        bits.extend(_paths_from_patch(cmd))
    if tool_response is not None:
        bits.append(_safe_text(tool_response))
    return " ".join(bits)


def _is_secretish(text: str) -> bool:
    low = text.lower()
    return bool(ENV_RE.search(low)) or any(s in low for s in SECRET_SUBSTR)


_ROOT_TARGETS = {"/", "/*", "~", "~/*", "$home", "$home/*", "${home}", "${home}/*", "*"}


def _is_root_target(arg: str) -> bool:
    """`/`, `///`, `/./`, `~/./*`, `$HOME/.//` all name the root they look like."""
    parts = [p for p in arg.split("/") if p not in ("", ".")]
    if not parts:
        return arg.startswith("/")
    return ("/" if arg.startswith("/") else "") + "/".join(parts) in _ROOT_TARGETS


def _fallback_text(cmd: str) -> str:
    """The raw text in lower case with escapes and quotes dropped, so `\\rm`, `"rm"` and
    `bash -c "rm ..."` read as `rm`. A separator or `#` inside quotes is part of a word."""
    text = re.sub(r"\\(?=\w)", "", cmd.lower())
    text = re.sub(r"\"[^\"]*\"|'[^']*'", lambda q: re.sub(r"[;&|\n)`#]", "_", q.group(0)), text)
    return text.replace('"', "").replace("'", "")


# Words that run what follows them as a command (a shell runs its `-c` string, which _fallback_text opened).
_FALLBACK_WRAPPERS = {"env", "command", "builtin", "nohup", "time", "exec", "xargs", "nice", "caffeinate",
                      "timeout", "sh", "bash", "zsh", "dash", "ksh", "eval", "su", "ssh", "watch", "stdbuf",
                      "setsid", "ionice", "chrt", "flock", "unbuffer", "doas", "pkexec", "taskset", "numactl",
                      "chroot", "runuser", "unshare", "nsenter", "firejail", "systemd-run", "strace", "ltrace",
                      "valgrind", "torsocks", "proxychains", "proxychains4", "arch", "sandbox-exec", "parallel"}
_FALLBACK_PREFIX = {"then", "do", "else", "if", "while", "until", "!", "{"}
_FALLBACK_EXEC_FLAGS = {"-exec", "-execdir", "-ok", "-okdir"}  # `find` runs the word after these


def _fallback_runs_sudo_from(words: list[str], start: int) -> bool:
    wrapped = False
    for i in range(start, len(words)):
        word = words[i]
        name = os.path.basename(word)
        if name == "sudo":
            return True
        if wrapped:
            continue
        if name in ("command", "builtin") and words[i + 1:i + 2] in (["-v"], ["-V"]):
            return False
        wrapped = name in _FALLBACK_WRAPPERS
        if not (wrapped or re.match(r"^\w+=", word) or word in _FALLBACK_PREFIX):
            return False
    return False


def _fallback_runs_sudo(cmd: str) -> bool:
    """R01 for the fallback: sudo by any path in command position, anywhere after a word that runs its
    arguments (`nice -n 5 /usr/bin/sudo`), or as the command after `find -exec`. Named as an operand
    (`file /usr/bin/sudo`) it does not run."""
    for seg in re.split(r"[;&|\n()`]+", _fallback_text(cmd)):
        words = seg.split()
        starts = [0] + [i + 1 for i, word in enumerate(words) if word in _FALLBACK_EXEC_FLAGS]
        if any(_fallback_runs_sudo_from(words, start) for start in starts):
            return True
    return False


# git options that take a value, lower case (`-C dir` reads as `-c dir`).
_FALLBACK_GIT_VALUE_OPTS = {"-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}


def _fallback_force_push(cmd: str) -> bool:
    """R02 for the fallback: a force flag (`--force*`, a short cluster with `f`, `+refspec`) among the
    arguments of `git ... push`, read in _fallback_text up to the end of that command, so `git -C dir push -f`
    and `"git" push -f` count and `git push && tar -xzf a.tgz` does not. A second reading opens the quotes
    with their separators live, so `bash -c "git push -f; echo ok"` ends the push at the `;` too."""
    joined = cmd.replace("\\\n", " ")  # a line continuation does not end the command
    opened = re.sub(r"\\(?=\w)", "", joined.lower()).replace('"', " ").replace("'", " ")
    for text in (_fallback_text(joined), opened):
        for m in re.finditer(r"(?:^|[\s;&|(`/])git(?=\s)", text):
            words = re.split(r"[;&|\n)`]", text[m.end():], maxsplit=1)[0].split()
            i = 0
            while i < len(words) and words[i].startswith("-"):
                i += 2 if words[i] in _FALLBACK_GIT_VALUE_OPTS else 1
            if i >= len(words) or words[i] != "push":
                continue
            for arg in words[i + 1:]:
                if arg.startswith("#"):
                    break
                if arg.startswith("--force") or re.fullmatch(r"-[a-z]*f[a-z]*", arg) or (arg.startswith("+") and len(arg) > 1):
                    return True
    return False


def _fallback_rm(cmd: str) -> tuple[str, str] | None:
    """R05 for the fallback: a recursive force delete in any flag spelling
    (`-rf`, `-r -f`, `--recursive --force`). It scans _fallback_text, so `\\rm`,
    `"rm"`, `bash -c "rm ..."`, a subshell and `$(...)` all count. Root targets
    are refused."""
    text = _fallback_text(cmd)
    for m in re.finditer(r"(?:^|[\s;&|(`/])rm(?=\s)", text):
        rest = re.split(r"[;&|\n)`]", text[m.end():], maxsplit=1)[0]
        recursive = force = False
        targets: list[str] = []
        flags_done = False
        for arg in rest.split():
            if arg.startswith("#"):
                break
            if not flags_done and arg == "--":
                flags_done = True
            elif not flags_done and arg.startswith("--"):
                recursive |= arg == "--recursive"
                force |= arg == "--force"
            elif not flags_done and arg.startswith("-") and len(arg) > 1:
                recursive |= "r" in arg
                force |= "f" in arg
            else:
                targets.append(arg)
        if recursive and force:
            if any(_is_root_target(t) for t in targets):
                return "deny", "R05: refuse rm -rf on / ~ or wildcard root"
            return "ask", "R05: recursive force delete"
    return None


def _fallback_evaluate(tool_name: str, tool_input: dict[str, Any]) -> tuple[str, str]:
    # Used only when no guardrails.py loads (see _load_claude_evaluate): a
    # smaller copy of its rules, so a broken install still has a seatbelt.
    if tool_name == "Bash":
        cmd = _command_from_input(tool_input)
        low = cmd.lower()
        if re.search(r"(^|[\s;&|(`])sudo\s", cmd) or _fallback_runs_sudo(cmd):
            return "deny", "R01: refuse sudo / privilege escalation"
        if _fallback_force_push(cmd):
            return "deny", "R02: refuse force-push"
        if "--no-verify" in low or "--no-gpg-sign" in low:
            return "deny", "R03: refuse hook bypass"
        if re.search(r"git\s+reset\s+--hard", low) or re.search(r"git\s+clean\s+-\w*f", low) or re.search(
            r"git\s+(checkout|restore)\s+--?\s*\.", low
        ):
            return "ask", "R04: destructive git operation"
        rm = _fallback_rm(cmd)
        if rm:
            return rm
        if re.search(r"\b(cat|less|more|head|tail|bat|strings)\b", low) and _is_secretish(low):
            return "ask", "R06: reading a possible secret file"
        return "allow", ""
    if tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = str(tool_input.get("file_path") or tool_input.get("path") or "").lower()
        if ".git/" in path or _is_secretish(path):
            return "deny", f"R07: refuse write to protected/secret path ({path})"
    return "allow", ""


def _load_claude_evaluate(root: str):
    candidates = [
        os.path.join(root, ".claude", "hooks", "guardrails.py"),
        os.path.join(root, "integrations", "conductor-beads", "hooks", "guardrails.py"),
        # The rules shipped next to this adapter (the base repo keeps both in one folder).
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "guardrails.py"),
    ]
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            spec = importlib.util.spec_from_file_location("devmode_guardrails", path)
            if not spec or not spec.loader:
                continue
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if callable(getattr(mod, "evaluate", None)):
                return mod.evaluate
        except Exception:
            continue
    return _fallback_evaluate


def _state_dirs() -> list[str]:
    """The custom approval state folder, as written and resolved, lower case; [] when unset."""
    custom = os.environ.get(STATE_DIR_ENV) or ""
    out: list[str] = []
    try:
        real = os.path.realpath(custom) if custom else ""
    except (OSError, ValueError):
        real = ""
    for d in (custom, real):
        d = d.rstrip("/\\").lower()
        if len(d) > 1 and d not in out:
            out.append(d)
    return out


def _touches_hook_state(tool_name: str, tool_input: dict[str, Any]) -> bool:
    """True when the action names the approval state folder: a shell command that mentions it (read or
    write), or a file tool or patch that writes into it. Judged here, whatever rules loaded."""
    dirs = _state_dirs()
    if tool_name == "Bash":
        text = _command_from_input(tool_input)
        return bool(STATE_MARK_RE.search(text)) or any(d in text.lower() for d in dirs)
    if tool_name == "apply_patch":
        paths = _paths_from_patch(_command_from_input(tool_input))
    else:
        paths = [str(tool_input.get(k) or "") for k in ("file_path", "path", "notebook_path")]
    for path in filter(None, paths):
        if STATE_MARK_RE.search(path):
            return True
        full = os.path.abspath(os.path.expanduser(path))
        try:
            real = os.path.realpath(full)
        except (OSError, ValueError):  # a NUL in the path
            real = full
        for p in (full.lower(), real.lower()):
            if any(p == d or p.startswith(d + os.sep) for d in dirs):
                return True
    return False


def _evaluate_guardrail(root: str, tool_name: str, tool_input: dict[str, Any]) -> tuple[str, str]:
    decision, reason = _evaluate_rules(root, tool_name, tool_input)
    if decision == "allow" and _touches_hook_state(tool_name, tool_input):
        return "ask", "R08: touches the guardrail approval state (the hook's own wiring); confirm"
    return decision, reason


def _evaluate_rules(root: str, tool_name: str, tool_input: dict[str, Any]) -> tuple[str, str]:
    evaluate = _load_claude_evaluate(root)
    if tool_name == "apply_patch":
        patch = _command_from_input(tool_input)
        for path in _paths_from_patch(patch):
            decision, reason = evaluate("Write", {"file_path": path})
            if decision != "allow":
                return decision, reason
        return "allow", ""
    return evaluate(tool_name, tool_input)


def _action_id(tool_name: str, tool_input: dict[str, Any]) -> str:
    """The exact action a user approves: the tool and its whole input."""
    blob = json.dumps([tool_name, tool_input], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _action_ids(value: Any) -> list[str]:
    """A list of action ids from the state; anything else (an older state's single string) is []."""
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v)]


def _pre_tool_use(data: dict[str, Any], root: str, state_path: str) -> int:
    tool_name = str(data.get("tool_name") or "")
    tool_input = _tool_input(data)
    decision, reason = _evaluate_guardrail(root, tool_name, tool_input)
    if decision == "allow":
        return _allow()
    if decision == "ask":
        state = _load_state(state_path)
        action = _action_id(tool_name, tool_input)
        approved = _action_ids(state.get("approved"))
        if action in approved:  # the user's own prompt named this exact action
            approved.remove(action)
            state["approved"] = approved
            _save_state(state_path, state)
            return _allow()
        pending = [a for a in _action_ids(state.get("pending")) if a != action] + [action]
        state["pending"] = pending[-PENDING_MAX:]
        _save_state(state_path, state)
        short = action[:8]
        return _pretool_deny(
            "devmode guardrail requires the user's confirmation before this action: "
            f"{reason}. Show the user this exact action and its id {short}, and ask. To approve it, the "
            f"user sends a message containing {GUARDRAIL_OVERRIDE} {short}; then rerun the same action "
            "unchanged. The token without this id, in a command, or in your own text approves nothing."
        )
    return _pretool_deny(f"devmode guardrail blocked this action: {reason}")


def _is_risky(tool_name: str, tool_input: dict[str, Any]) -> bool:
    blob = _tool_blob(tool_name, tool_input)
    if RISKY_RE.search(blob):
        return True
    if tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = str(tool_input.get("file_path") or tool_input.get("path") or "")
        return bool(ENV_WRITE_RE.search(path))
    if tool_name == "apply_patch":
        return any(ENV_WRITE_RE.search(path) for path in _paths_from_patch(_command_from_input(tool_input)))
    return False


def _tool_succeeded(tool_response: Any) -> bool:
    if isinstance(tool_response, dict):
        for key in ("is_error", "isError", "error"):
            if tool_response.get(key) is True:
                return False
        for key in ("exit_code", "exitCode", "returncode"):
            value = tool_response.get(key)
            if isinstance(value, int) and value != 0:
                return False
        if tool_response.get("success") is False:
            return False
        status = str(tool_response.get("status") or "").lower()
        if status in ("error", "failed", "failure"):
            return False
    return not bool(FAILED_RESULT_RE.search(_safe_text(tool_response)))


def _is_verify(tool_name: str, tool_input: dict[str, Any], tool_response: Any) -> bool:
    return _tool_succeeded(tool_response) and bool(
        VERIFY_RE.search(_tool_blob(tool_name, tool_input, tool_response))
    )


def _is_orchestrator_spawn(tool_name: str, tool_input: dict[str, Any]) -> bool:
    if tool_name not in ("Agent", "spawn_agent", "Task"):
        return False
    blob = _tool_blob(tool_name, tool_input)
    for key in ("subagent_type", "agent_type", "type", "name", "profile", "message", "prompt"):
        if tool_input.get(key):
            blob += " " + str(tool_input[key])
    return bool(ORCH_RE.search(blob))


def _post_tool_use(data: dict[str, Any], state_path: str) -> int:
    state = _load_state(state_path)
    seq = _bump(state)
    tool_name = str(data.get("tool_name") or "")
    tool_input = _tool_input(data)
    tool_response = data.get("tool_response")
    if _is_risky(tool_name, tool_input):
        state["last_risky"] = seq
    if _is_verify(tool_name, tool_input, tool_response):
        state["last_verify"] = seq
    if _is_orchestrator_spawn(tool_name, tool_input) and _tool_succeeded(tool_response):
        turn_id = str(data.get("turn_id") or "unknown")
        turn = state.setdefault("turns", {}).setdefault(turn_id, {})
        turn["orchestrator_seen"] = True
        turn["seq"] = seq
    _trim_turns(state)
    _save_state(state_path, state)
    return _allow()


def _devmode_args(prompt: str) -> str | None:
    match = DEVMODE_MARK_RE.search(prompt)
    if not match:
        return None
    return prompt[match.end() :].strip()


def _is_full_devmode_prompt(prompt: str) -> bool:
    args = _devmode_args(prompt)
    if args is None:
        return False
    return not bool(INLINE_RE.match(args) or LEAN_INLINE_RE.match(args))


def _user_prompt_submit(data: dict[str, Any], state_path: str) -> int:
    state = _load_state(state_path)
    seq = _bump(state)
    turn_id = str(data.get("turn_id") or "unknown")
    prompt = str(data.get("prompt") or "")
    state.setdefault("turns", {})[turn_id] = {
        "seq": seq,
        "devmode_full": _is_full_devmode_prompt(prompt),
        "orchestrator_seen": False,
    }
    # A guardrail approval lives for one prompt: `DEVMODE-GUARDRAIL-OK <id>` approves the one pending action
    # with that id. An id that matches no pending action, or more than one, approves nothing.
    state.pop("approved", None)
    pending = _action_ids(state.get("pending"))
    approved = []
    for short in {m.group(1).lower() for m in GUARDRAIL_APPROVAL_RE.finditer(prompt)}:
        hits = [a for a in pending if a.startswith(short)]
        if len(hits) == 1:
            approved.append(hits[0])
    state["pending"] = [a for a in pending if a not in approved]
    if approved:
        state["approved"] = approved
    _trim_turns(state)
    _save_state(state_path, state)
    return _allow()


def _overall(entry: dict[str, Any]) -> float | None:
    """Mean of the numeric criterion scores present, or None. A badly shaped
    scores field drops the score, not the whole hint. session_resume.py carries
    the Claude copy; test_session_resume.WarmResumeParityTest keeps them in step."""
    scores = entry.get("scores")
    if not isinstance(scores, dict):
        return None
    vals = []
    for c in CRITERIA:
        item = scores.get(c)
        score = item.get("score") if isinstance(item, dict) else None
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            vals.append(score)
    return round(sum(vals) / len(vals), 1) if vals else None


def _warm_resume(root: str) -> str:
    try:
        with open(os.path.join(root, ".devmode", "scorecard.json"), encoding="utf-8") as fh:
            hist = json.load(fh)
    except Exception:
        return ""
    if not isinstance(hist, list) or not hist or not isinstance(hist[-1], dict):
        return ""
    last = hist[-1]
    lines = ["[devmode] Warm resume, pick up where the loop left off:"]
    overall = _overall(last)
    suffix = f" ({overall}/10)" if overall is not None else ""
    if last.get("summary"):
        suffix += f": {last['summary']}"
    lines.append(f"  • Last phase: {last.get('phase', '?')}{suffix}")
    tracks = [
        d
        for d in glob.glob(os.path.join(root, "conductor", "tracks", "*"))
        if os.path.isdir(d) and os.path.exists(os.path.join(d, "spec.md"))
    ]
    if tracks:
        latest = max(tracks, key=os.path.getmtime)
        lines.append(f"  • Active track: {os.path.basename(latest)}")
    recs = last.get("recommendations")
    recs = recs if isinstance(recs, dict) else {}
    for c in CRITERIA:
        if recs.get(c):
            lines.append(f"  • Next ({c}): {recs[c]}")
            break
    lines.append("  • Full picture: open devmode-dashboard.html (refresh: python3 .devmode/dashboard.py .)")
    return "\n".join(lines)


def _is_devmode_memory(script: str) -> bool:
    """Run only devmode's own memory tool, never a same-named project file."""
    try:
        with open(script, encoding="utf-8", errors="replace") as fh:
            return '"""devmode memory:' in fh.read(400)
    except OSError:
        return False


# Codex hands the model about 2,500 tokens of a hook's output; past that it shows a head-and-tail preview.
_MAX_SESSION_OUTPUT = 7500


def _memory_prime(root: str, max_chars: int = _MAX_SESSION_OUTPUT) -> str:
    """`.devmode/memory.py prime` within max_chars; "" when absent. Once per session, never per turn."""
    script = os.path.join(root, ".devmode", "memory.py")
    if not _is_devmode_memory(script):
        return ""
    try:
        proc = subprocess.run([sys.executable, script, "prime", "--root", root, "--limit", "8",
                               "--max-chars", str(max_chars)],
                              capture_output=True, text=True, timeout=5)
    except Exception:
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _session_start(root: str) -> int:
    parts: list[str] = []
    for block in (_warm_resume,  # each fails open on its own
                  lambda r: _memory_prime(r, max(0, _MAX_SESSION_OUTPUT - sum(len(p) + 1 for p in parts)))):
        try:
            parts.append(block(root))
        except Exception:
            pass
    text = "\n".join(t for t in parts if t)
    if text:
        print(text)
    return _allow()


def _refresh_dashboard(root: str) -> None:
    try:
        scorecard = os.path.join(root, ".devmode", "scorecard.json")
        dashboard = os.path.join(root, ".devmode", "dashboard.py")
        html = os.path.join(root, "devmode-dashboard.html")
        if not (os.path.isfile(scorecard) and os.path.isfile(dashboard)):
            return
        if os.path.isfile(html) and os.path.getmtime(html) >= os.path.getmtime(scorecard):
            return
        subprocess.run(
            [sys.executable, dashboard, root],
            cwd=root,
            timeout=30,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def _stop(data: dict[str, Any], root: str, state_path: str) -> int:
    _refresh_dashboard(root)
    if data.get("stop_hook_active"):
        return _allow()
    state = _load_state(state_path)
    seq = _bump(state)
    last_message = str(data.get("last_assistant_message") or "")
    if VERIFY_OVERRIDE_RE.search(last_message):
        state["last_verify"] = seq
    if int(state.get("last_risky") or -1) >= 0 and int(state.get("last_verify") or -1) < int(
        state.get("last_risky") or -1
    ):
        _save_state(state_path, state)
        return _stop_block(
            "devmode gate: a risky action ran (docker build/compose, .env, or a project pattern), "
            "but no fresh end-to-end verification has run after it. Run a real "
            "check and show the evidence, or write VERIFY-OK: <reason> if it does "
            "not apply."
        )
    turn_id = str(data.get("turn_id") or "unknown")
    turn = (state.get("turns") or {}).get(turn_id) or {}
    if turn.get("devmode_full") and not turn.get("orchestrator_seen") and not DEVMODE_OVERRIDE_RE.search(last_message):
        _save_state(state_path, state)
        return _stop_block(
            "devmode gate: this was a phase-driving devmode turn, but it did not "
            "delegate to the devmode-orchestrator custom agent. Spawn that agent "
            "and relay its gate, or write DEVMODE-OK: <reason> if delegation does "
            "not apply."
        )
    _save_state(state_path, state)
    return _allow()


def main() -> int:
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            return _allow()
    except Exception:
        return _allow()
    try:
        root = _project_root(str(data.get("cwd") or os.getcwd()))
        _load_project_patterns(root)
        state_path = _state_path(data, root)
        event = str(data.get("hook_event_name") or "")
        if event == "SessionStart":
            return _session_start(root)
        if event == "UserPromptSubmit":
            return _user_prompt_submit(data, state_path)
        if event == "PreToolUse":
            return _pre_tool_use(data, root, state_path)
        if event == "PostToolUse":
            return _post_tool_use(data, state_path)
        if event == "Stop":
            return _stop(data, root, state_path)
    except Exception:
        return _allow()
    return _allow()


if __name__ == "__main__":
    sys.exit(main())
