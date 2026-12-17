#!/usr/bin/env python3
"""devmode_phase_gate.py: devmode Stop hook that ENFORCES the devmode ceremony
that CLAUDE.md text alone loses under pressure (the "I skipped it" failure).

Two enforcements, both keyed off the transcript (deterministic, not vibes):

  1) DASHBOARD AUTO-REFRESH (side effect, never blocks): if a project's
     `.devmode/scorecard.json` is newer than its `devmode-dashboard.html`
     (or the HTML is missing), regenerate the dashboard via `.devmode/dashboard.py`.
     The agent can no longer "forget" to refresh it: the gate does it at turn end.

  2) ORCHESTRATOR DELEGATION on a full `/devmode` turn (blocks): if THIS turn's
     user prompt invoked `/devmode` in a phase-driving mode (blank resume,
     start, adopt, lean idea, or a bare idea) and NO `devmode-orchestrator` agent was
     spawned in the same turn, BLOCK ending the turn with a reminder to delegate.
     Conscious override: write `DEVMODE-OK: <reason>` in the reply.

Stop-hook protocol: JSON on stdin {transcript_path, stop_hook_active, cwd, ...}.
  - Block: print {"decision":"block","reason":"..."} to stdout, exit 0.
  - Allow: exit 0 with no output.
  - NEVER hard-fail: on any error, allow (exit 0); a gate must not break sessions.

Cost: a stop reads only what the transcript gained since the previous stop. What the
gate concluded so far (line counters, flags and the project folders named, never
conversation text) is kept with the byte offset it reached in
$DEVMODE_HOME/cache/gates (default ~/.devmode). The outcome is the one a full read
gives; on any doubt about that state, the gate reads the transcript from the start.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile

# /devmode invocation marker in a user message (command tag or injected body).
CMD_MARK = re.compile(r"<command-name>/?devmode</command-name>|/devmode\s*(?:\u2014|:)\s+guided mode")
# Modes that run inline. Lean only runs inline for its goal/plan variants.
# The token must END the argument or be followed by a space: `\b` also fires on
# punctuation, so `wiki-like docs feature` and `goal: ship the beta` (bare ideas,
# not modes) would silently skip the orchestrator gate.
INLINE = re.compile(r"^(c|do|wiki|update|goal|plan)(\s|$)", re.IGNORECASE)
LEAN_INLINE = re.compile(r"^lean\s+(goal|plan)(\s|$)", re.IGNORECASE)
OVERRIDE = re.compile(r"DEVMODE-OK:", re.IGNORECASE)


def allow() -> None:
    sys.exit(0)


def block(reason: str) -> None:
    print(json.dumps({"decision": "block", "reason": reason}))
    sys.exit(0)


def devmode_args(text: str) -> str:
    m = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
    if m:
        return m.group(1).strip()
    m = re.search(r"Raw input:\s*\*\*(.*?)\*\*", text, re.S)
    if m:
        return m.group(1).strip()
    return ""


def iter_blocks(entry):
    msg = entry.get("message") if isinstance(entry, dict) else None
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, list):
        return content
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return []


def project_candidates(p: str) -> list:
    """The folders a path names as a devmode project, in order."""
    out = []
    m = re.search(r"(.*?)/\.devmode/", p)
    if m:
        out.append(m.group(1))
    m = re.search(r"(.*?)/devmode-dashboard\.html", p)
    if m:
        out.append(m.group(1))
    return out


def find_project(cands, cwd):
    """Locate the project dir that owns .devmode/scorecard.json: robust to the
    session being rooted somewhere else (the cwd-vs-project-root pitfall).
    `cands` are the folders the transcript named, in the order they showed up."""
    seen = set()
    for c in ([cwd] if cwd else []) + list(cands):
        if c and c not in seen:
            seen.add(c)
            if os.path.isfile(os.path.join(c, ".devmode", "scorecard.json")):
                return c
    return None


def command_tokens(cmd: str) -> list:
    """Split a Bash command into shell words, so the path regexes in
    find_project see one path at a time, not 'echo hi && python3 /proj'.
    Operators (&&, ;, |, >) split too; quotes keep a path with spaces whole."""
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        return list(lex)
    except ValueError:
        return cmd.split()


def inside_session(proj: str, cwd: str) -> bool:
    """True when proj sits under the session's own project (cwd or
    CLAUDE_PROJECT_DIR). The transcript can name any folder the agent read,
    so a project found only there is never trusted to run its own code. A
    root counts only when it is a project itself (it has .git or .devmode):
    a session opened in /, the home folder or a plain folder of clones
    trusts nothing below it."""
    real = os.path.realpath(proj)
    plain = {os.path.realpath(os.sep), os.path.realpath(os.path.expanduser("~"))}
    for root in (cwd, os.environ.get("CLAUDE_PROJECT_DIR")):
        if not root:
            continue
        root = os.path.realpath(root)
        if root in plain or not any(os.path.exists(os.path.join(root, m))
                                    for m in (".git", ".devmode")):
            continue
        if real == root or real.startswith(root + os.sep):
            return True
    return False


def refresh_dashboard(proj: str) -> None:
    try:
        sc = os.path.join(proj, ".devmode", "scorecard.json")
        html = os.path.join(proj, "devmode-dashboard.html")
        dash = os.path.join(proj, ".devmode", "dashboard.py")
        if not (os.path.isfile(sc) and os.path.isfile(dash)):
            return
        if os.path.isfile(html) and os.path.getmtime(html) >= os.path.getmtime(sc):
            return  # already fresh
        subprocess.run([sys.executable, dash, proj], cwd=proj, timeout=30,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


# --- what the gate concludes from the transcript, one line at a time ---------------
HOOK_NAME = "devmode_phase_gate"


def new_state() -> dict:
    """What a read of the transcript concluded so far. JSON values only: it is saved.
    i counts lines; the *_idx fields are the line of the last such event."""
    return {"offset": 0, "i": 0, "prompt_idx": -1, "full": False, "orch_idx": -1,
            "override_idx": -1, "cands": [], "crashed": False}


def feed(st: dict, line: str) -> None:
    """One transcript line into the state: the body of the loop a full read runs."""
    i = st["i"]
    st["i"] = i + 1
    try:
        e = json.loads(line)
    except Exception:
        return
    if not isinstance(e, dict):
        return
    typ = e.get("type")
    for b in iter_blocks(e):
        if not isinstance(b, dict):
            continue
        bt = b.get("type")
        txt = b.get("text") if isinstance(b.get("text"), str) else ""
        inp = b.get("input") if isinstance(b.get("input"), dict) else {}
        if bt == "tool_use":
            cmd = inp.get("command", "")
            words = command_tokens(cmd) if isinstance(cmd, str) else []
            for v in [inp.get("file_path", "")] + words:
                if isinstance(v, str) and (".devmode" in v or "devmode-dashboard" in v):
                    for c in project_candidates(v):
                        if c and c not in st["cands"]:
                            st["cands"].append(c)
            if b.get("name") in ("Task", "Agent") and inp.get("subagent_type") == "devmode-orchestrator":
                st["orch_idx"] = i
        elif bt == "text" and txt:
            if typ == "user":
                # A real user prompt (tool_result blocks are not type 'text').
                st["prompt_idx"] = i
                if CMD_MARK.search(txt):
                    args = devmode_args(txt)
                    st["full"] = not (INLINE.match(args) or LEAN_INLINE.match(args))
                else:
                    st["full"] = False
            elif typ == "assistant" and OVERRIDE.search(txt):
                st["override_idx"] = i


def take(st: dict, raw: bytes) -> None:
    """One piece of the file, up to and including its newline, into the state."""
    if st["crashed"]:
        return
    try:
        for line in raw.decode("utf-8", errors="replace").splitlines():
            feed(st, line)
    except Exception:
        st["crashed"] = True    # a full read dies on this line, at every later stop too


def rules() -> str:
    """Who may reuse a saved state: this exact gate file."""
    with open(os.path.abspath(__file__), "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


# --- transcript cache: begin (identical in verify_gate.py and devmode_phase_gate.py) ---
# The transcript only grows, and a full read at every stop cost about a minute of CPU
# on a 400 MB transcript. The state a read reaches is saved with its byte offset, and
# the next stop reads only what was appended. A saved state is used only when the
# same gate file (and rules) wrote it, the transcript is the same file and did not
# shrink, and its first and last bytes up to that offset are unchanged. Any other
# case, or any trouble with the state, means reading the transcript from the start.
CACHE_VERSION = 1
CHECKPOINT = 16 * 1024 * 1024  # a first read of a huge transcript saves its progress this often
PROBE = 4096
STATS = {"bytes": 0}           # transcript bytes read by this stop (the tests pin the cost on it)


def _private_dir(path: str) -> bool:
    """A real directory (not a link) that only this user can write to."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode):
        return False
    if hasattr(os, "getuid"):
        return st.st_uid == os.getuid() and not st.st_mode & 0o022
    return True


def _cache_path(tpath) -> str:
    """Where the state for this transcript lives, or "" when there is no safe place."""
    try:
        home = os.environ.get("DEVMODE_HOME") or os.path.join(os.path.expanduser("~"), ".devmode")
        base = os.path.join(home, "cache", "gates")
        os.makedirs(base, mode=0o700, exist_ok=True)
        if not _private_dir(base):
            return ""
        key = hashlib.sha256(os.path.abspath(tpath).encode("utf-8", "surrogateescape")).hexdigest()[:32]
        return os.path.join(base, f"{HOOK_NAME}-{key}.json")
    except Exception:
        return ""


def _probe(head: bytes, tail: bytes) -> str:
    return hashlib.sha256(head + b"|" + tail).hexdigest()


def _sound(st, ref: dict) -> bool:
    if not isinstance(st, dict) or set(st) != set(ref):
        return False
    for key, value in ref.items():
        if type(st[key]) is not type(value):
            return False
        if isinstance(value, list) and not all(isinstance(x, str) for x in st[key]):
            return False
    return st["offset"] >= 0 and st["i"] >= 0


def _load_state(path: str, fh, rules_id: str):
    """(state, head, tail): the saved state when it can be trusted, else a fresh one.
    head and tail are the first and last PROBE bytes of the part already read."""
    fresh = (new_state(), b"", b"")
    if not path:
        return fresh
    try:
        # O_NOFOLLOW: never read a state through a planted link.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, encoding="utf-8") as sf:
            if os.path.islink(path):  # hosts without O_NOFOLLOW
                return fresh
            saved = json.load(sf)
        info = os.fstat(fh.fileno())
        st = saved["state"]
        if (saved["v"] != CACHE_VERSION or saved["rules"] != rules_id or not _sound(st, new_state())
                or saved["dev"] != info.st_dev or saved["ino"] != info.st_ino
                or st["offset"] > info.st_size):
            return fresh
        size = min(st["offset"], PROBE)
        fh.seek(0)
        head = fh.read(size)
        fh.seek(st["offset"] - size)
        tail = fh.read(size)
        if len(head) != size or len(tail) != size or _probe(head, tail) != saved["probe"]:
            return fresh
        return st, head, tail
    except Exception:
        return fresh


def _save_state(path: str, fh, rules_id: str, st: dict, head: bytes, tail: bytes) -> None:
    """Write via a fresh private temp file and an atomic rename; never through a link."""
    if not path or os.path.islink(path):
        return
    tmp = ""
    try:
        info = os.fstat(fh.fileno())
        body = json.dumps({"v": CACHE_VERSION, "rules": rules_id, "dev": info.st_dev, "ino": info.st_ino,
                           "probe": _probe(head, tail), "state": st})
        fd, tmp = tempfile.mkstemp(prefix=f".{HOOK_NAME}-", suffix=".tmp", dir=os.path.dirname(path))
        with os.fdopen(fd, "w", encoding="utf-8") as sf:
            sf.write(body)
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp:
                os.unlink(tmp)
        except OSError:
            pass


def read_transcript(tpath) -> dict:
    """The state to decide on: the one saved for this transcript plus what it gained since.
    Raises only when the transcript itself cannot be opened or read."""
    try:
        rules_id = rules()
        path = _cache_path(tpath)
    except Exception:
        rules_id, path = "", ""  # no way to tell who wrote a state: read it all, save nothing
    last = b""
    with open(tpath, "rb") as fh:
        st, head, tail = _load_state(path, fh, rules_id)
        saved = st["offset"]
        fh.seek(saved)
        while True:
            raw = fh.readline()
            if not raw:
                break
            STATS["bytes"] += len(raw)
            if not raw.endswith(b"\n"):
                last = raw  # a line still being written: it counts now and is read again next stop
                break
            take(st, raw)
            st["offset"] += len(raw)
            if len(head) < PROBE:
                head = (head + raw)[:PROBE]
            tail = (tail + raw)[-PROBE:]
            if st["offset"] - saved >= CHECKPOINT:
                _save_state(path, fh, rules_id, st, head, tail)
                saved = st["offset"]
        if st["offset"] != saved:
            _save_state(path, fh, rules_id, st, head, tail)
    if last:
        st = json.loads(json.dumps(st))  # the saved state stays as it was
        take(st, last)
    return st
# --- transcript cache: end ---


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        allow()
    if not isinstance(data, dict):
        allow()
    if data.get("stop_hook_active"):
        allow()
    cwd = data.get("cwd") or os.getcwd()
    tpath = data.get("transcript_path")
    STATS["bytes"] = 0
    st = new_state()
    if tpath:
        try:
            st = read_transcript(tpath)
        except Exception:
            st = new_state()  # a transcript that cannot be read counts as empty
    if st["crashed"]:
        # As a full read: a line the loop cannot judge makes the hook fail (exit 1,
        # nothing on stdout), which does not block the stop.
        raise RuntimeError("devmode_phase_gate: a transcript line could not be judged")
    prompt_idx = st["prompt_idx"]        # line of THIS turn's real user prompt
    prompt_is_devmode_full = st["full"]
    orch_idx = st["orch_idx"]            # last devmode-orchestrator spawn
    override_idx = st["override_idx"]    # last DEVMODE-OK override (assistant)

    # 1) keep the dashboard fresh: no excuses.
    #    Only a project inside this session: dashboard.py is code, and a folder
    #    the agent merely read (a cloned repo) must not get to run it.
    proj = find_project(st["cands"], cwd)
    if proj and inside_session(proj, cwd):
        refresh_dashboard(proj)

    # 2) enforce orchestrator delegation on a full /devmode turn.
    if prompt_is_devmode_full and prompt_idx >= 0:
        delegated = orch_idx > prompt_idx
        overridden = override_idx > prompt_idx
        if not delegated and not overridden:
            block(
                "🚦 devmode gate: you ran /devmode (phase-driving mode) and are "
                "ending the turn WITHOUT having delegated to the devmode-orchestrator "
                "agent. Drive the phase by delegating: "
                "Task(subagent_type='devmode-orchestrator', ...): do not embody the "
                "process inline. If delegation genuinely does not apply this turn, "
                "write in your text: DEVMODE-OK: <reason>."
            )
    allow()


if __name__ == "__main__":
    main()
