#!/usr/bin/env python3
"""verify_gate.py: devmode Stop hook that blocks ending a turn after a risky action
(docker build, docker compose build/up/restart/down, a .env write, or a project
pattern from .devmode/verify-gate.json) until a verification ran after it.

This makes `verification-before-completion` ENFORCED instead of advisory. It is the
deterministic counterpart to the `/devmode c` command (which carries the intent).

Protocol (Claude Code Stop hook):
- Receives JSON on stdin: { "transcript_path": "...", "stop_hook_active": bool, ... }
- To block the stop: print {"decision":"block","reason":"..."} to stdout, exit 0.
- Otherwise: exit 0 with no output (allow).
- Never hard-fail: on any error, allow (exit 0); the gate must not break sessions.

Per-project patterns: `.devmode/verify-gate.json` in the project root may add
{"risky": [regex, ...], "verify": [regex, ...]} on top of the built-in lists (e.g. a
project's own `./build.sh` that reinstalls an app). The installer never writes it.

Override: if a verification genuinely doesn't apply, the assistant writes the literal
marker  VERIFY-OK: <reason>  in its message; the gate then allows the stop.

Cost: a stop reads only what the transcript gained since the previous stop. What the
gate concluded so far (counters, flags and tool ids, never conversation text) is kept
with the byte offset it reached in $DEVMODE_HOME/cache/gates (default ~/.devmode). The
decision is the one a full read gives; on any doubt about that state, the gate reads
the transcript from the start.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import tempfile

# Risky / state-applying actions that demand a fresh end-to-end verification
# before "done" (incl. restart/recreate: `docker compose restart` does NOT reload
# .env, so a config change can silently not take effect in the running container).
RISKY = [
    r"\bdocker\s+build\b",
    r"\bdocker\s+compose\s+build\b",
    r"\bdocker\s+compose\s+(up|restart|down)\b",
]
# Signals that a verification actually happened AFTER the risky action.
VERIFY = [
    r"jobs/completed/",            # a job reached completed/
    r"\bdocker\s+run\b",           # ran something in the image
    r"\bdocker\s+exec\b",          # checked the running container (env/state) after restart
    r"http_code",                  # curl status check
    r"\b(unittest|pytest|jest|vitest)\b",
    r"\bdocker\s+ps\b",
    r"/logs/.*\.log",              # read a container log to confirm
    r"COMPLETED|All containers healthy|status\":\"success",
]
ENV_WRITE = re.compile(r"(^|/)\.env(\.|$|\")")
OVERRIDE = re.compile(r"VERIFY-OK:", re.IGNORECASE)


class AnyOf:
    """Match if any pattern matches. Each pattern compiles on its own, so a
    project pattern may carry its own inline flags such as (?i)."""

    def __init__(self, patterns):
        self.res = [re.compile(p, re.IGNORECASE) for p in patterns]

    def search(self, text):
        return any(r.search(text) for r in self.res)


RISKY_RE = AnyOf(RISKY)
VERIFY_RE = AnyOf(VERIFY)
PROJECT_PATTERNS = os.path.join(".devmode", "verify-gate.json")
FAILED_RESULT_RE = re.compile(
    r"\b(?:exit(?:ed)?(?: with)?(?: code)?|returncode)\s*[:=]?\s*[1-9]\d*\b"
    r"|\b[1-9]\d*\s+failed\b|\bcommand failed\b",
    re.IGNORECASE,
)


def project_patterns(root: str) -> tuple[list[str], list[str]]:
    """Extra (risky, verify) regexes from the project's verify-gate.json.
    Unreadable files and invalid regexes are skipped: the gate never breaks."""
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


def load_project_patterns(root: str) -> None:
    global RISKY_RE, VERIFY_RE
    risky, verify = project_patterns(root)
    if risky:
        RISKY_RE = AnyOf(RISKY + risky)
    if verify:
        VERIFY_RE = AnyOf(VERIFY + verify)


def allow():
    sys.exit(0)


def block(reason: str):
    print(json.dumps({"decision": "block", "reason": reason}))
    sys.exit(0)


# --- what the gate concludes from the transcript, one line at a time ---------------
HOOK_NAME = "verify_gate"


def new_state() -> dict:
    """What a read of the transcript concluded so far. JSON values only: it is saved."""
    return {"offset": 0, "i": 0, "last_risky": -1, "last_verify": -1, "last_override": -1,
            "pending": [], "pending_no_id": False, "bad_utf8": False, "crashed": False}


def feed(st: dict, line: str) -> None:
    """One transcript line into the state: the body of the loop a full read runs."""
    try:
        e = json.loads(line)
    except Exception:
        return
    if not isinstance(e, dict):
        return
    msg = e.get("message")
    if not isinstance(msg, dict):
        msg = {}
    role = msg.get("role") or e.get("type")
    content = msg.get("content")
    blocks = content if isinstance(content, list) else [{"type": "text", "text": content}] if content else []
    pending = st["pending"]
    for b in blocks:
        if not isinstance(b, dict):
            continue
        i = st["i"]
        t = b.get("type")
        if t == "tool_use":
            name = b.get("name", "")
            inp = b.get("input", {}) or {}
            cmd = inp.get("command", "") if isinstance(inp, dict) else ""
            fp = inp.get("file_path", "") if isinstance(inp, dict) else ""
            blob = f"{name} {cmd} {fp}"
            if RISKY_RE.search(blob) or (name in ("Write", "Edit", "MultiEdit") and ENV_WRITE.search(fp or "")):
                st["last_risky"] = i
            if VERIFY_RE.search(blob):
                tool_id = str(b.get("id") or "")
                if tool_id:
                    if tool_id not in pending:
                        pending.append(tool_id)
                else:
                    st["pending_no_id"] = True
        elif t == "tool_result":
            out = b.get("content")
            text = out if isinstance(out, str) else json.dumps(out) if out else ""
            tool_id = str(b.get("tool_use_id") or "")
            matched_pending = tool_id in pending if tool_id else st["pending_no_id"]
            # The failure regex runs only on a result that would count as a verification.
            if (not b.get("is_error") and (matched_pending or VERIFY_RE.search(text or ""))
                    and not FAILED_RESULT_RE.search(text or "")):
                st["last_verify"] = i
            if tool_id:
                if tool_id in pending:
                    pending.remove(tool_id)
            elif st["pending_no_id"]:
                st["pending_no_id"] = False
        elif t == "text" and role == "assistant":
            # Only the assistant's own reply counts, and only after the risky action.
            if OVERRIDE.search(b.get("text", "") or ""):
                st["last_override"] = i
        st["i"] = i + 1


def take(st: dict, raw: bytes) -> None:
    """One piece of the file, up to and including its newline, into the state."""
    if st["bad_utf8"]:
        return
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        st["bad_utf8"] = True   # a full read fails on these bytes, and that lets the stop through
        return
    if st["crashed"]:
        return
    try:
        for line in text.splitlines():
            feed(st, line)
    except Exception:
        st["crashed"] = True    # a full read dies on this line, at every later stop too


def rules() -> str:
    """Who may reuse a saved state: this exact gate file with these exact patterns."""
    with open(os.path.abspath(__file__), "rb") as fh:
        h = hashlib.sha256(fh.read())
    h.update(json.dumps([[r.pattern for r in RISKY_RE.res], [r.pattern for r in VERIFY_RE.res]]).encode())
    return h.hexdigest()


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
    # Avoid infinite loop: if we already blocked once and the model continued, let it stop.
    if data.get("stop_hook_active"):
        allow()
    load_project_patterns(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd())
    tpath = data.get("transcript_path")
    if not tpath:
        allow()
    STATS["bytes"] = 0
    try:
        st = read_transcript(tpath)
    except Exception:
        allow()
    if st["bad_utf8"]:
        allow()
    if st["crashed"]:
        # As a full read: a line the loop cannot judge makes the hook fail (exit 1,
        # nothing on stdout), which does not block the stop.
        raise RuntimeError("verify_gate: a transcript line could not be judged")

    if st["last_risky"] >= 0 and st["last_verify"] <= st["last_risky"] and st["last_override"] <= st["last_risky"]:
        block(
            "🚦 devmode gate: you performed a risky action (docker build/compose, .env, "
            "or a project pattern) and have NOT yet verified the end-to-end behavior after it.\n"
            "Before concluding: run a fresh verification (e.g. enqueue a job and "
            "confirm it reaches completed/; or run the tests; or check the container "
            "log). Show the evidence.\n"
            "If verification genuinely does not apply, write in your text: "
            "VERIFY-OK: <reason>."
        )
    allow()


if __name__ == "__main__":
    main()
