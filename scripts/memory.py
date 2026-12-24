#!/usr/bin/env python3
"""devmode memory: what the orchestrator learns about the user and the project.

Two append-only JSONL files are the source of truth:
  project  <root>/.beads/memories.jsonl     facts, decisions, preferences for THIS project
  global   $DEVMODE_HOME/memories.jsonl     the user's own preferences, every project
           (DEVMODE_HOME defaults to ~/.devmode)

Nothing is ever deleted. `forget` appends a tombstone and `--supersedes` replaces
an entry while keeping it in the file. Project entries are mirrored into
`bd remember` when Beads is live, so `bd prime` sees them too. The mirror is best
effort and the file stays the source.

  memory.py init                                   create .beads/memories.jsonl
  memory.py add "<text>" [--kind K] [--scope project|global] [--tags a,b] [--supersedes ID]
  memory.py list [--scope all|project|global] [--query Q] [--json]
  memory.py forget <id> [--reason R]
  memory.py prime [--limit N] [--max-chars N]      block for a fresh context: every rule, then facts

Kinds: preference, decision, fact, correction. Secret-looking text is refused (exit 2).
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone

KINDS = ("preference", "decision", "fact", "correction")
RULE_KINDS = ("preference", "decision", "correction")  # shown whole at session start; facts take what is left
SCOPES = ("project", "global")

# ---------------------------------------------------------------- pure core

_SECRET_RES = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    # No leading \b: DB_PASSWORD= and OPENAI_API_KEY= have "_" before the word.
    re.compile(r"(password|passwd|senha|secret|token|api[_-]?key)\s*[:=]\s*\S{6,}", re.I),
    re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]{3,}@", re.I),  # user:pass@ in a URL
    re.compile(r"\b[rs]k_(live|test)_[A-Za-z0-9]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),  # JWT
    re.compile(r"\bauthorization\s*:\s*\S{6,}", re.I),
    re.compile(r"\bauthorization\s*:\s*(basic|digest|negotiate|ntlm|token)\s+\S{4,}", re.I),
    re.compile(r"\bbearer\s+[A-Za-z0-9._~+/-]{16,}=*", re.I),
]
_ID_RE = re.compile(r"^m-[0-9a-f]{10}$")


def looks_secret(text: str) -> bool:
    """True when the text carries a credential. Memory must never hold one."""
    return any(r.search(text) for r in _SECRET_RES)


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def make_record(text, *, kind, scope, now, tags=None, source="devmode-orchestrator", supersedes=None):
    """Build one memory record. The id derives from the normalized text, so the
    same memory added twice folds into one entry."""
    text = " ".join(str(text).split())
    if not text:
        raise ValueError("memory text is empty")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {', '.join(SCOPES)}")
    mid = "m-" + hashlib.sha1(f"{scope}:{_norm(text)}".encode()).hexdigest()[:10]
    return {"v": 1, "id": mid, "ts": now, "scope": scope, "kind": kind, "text": text,
            "tags": list(tags or []), "source": source, "supersedes": supersedes}


def fold(lines):
    """Replay the append-only log into the live set, oldest first.

    A repeated id keeps its newest copy, a tombstone removes its id, and an entry
    with `supersedes` removes the entry it replaces. Malformed lines are skipped."""
    live = {}
    for rec in lines:
        if not isinstance(rec, dict) or not rec.get("id"):
            continue
        if rec.get("op") == "forget":
            live.pop(rec["id"], None)
            continue
        if not rec.get("text"):
            continue
        if rec.get("supersedes"):
            live.pop(rec["supersedes"], None)
        live.pop(rec["id"], None)  # re-insert so order follows the newest write
        live[rec["id"]] = rec
    return list(live.values())


def _clip(text, n):
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _row(r, max_text=None):
    text = " ".join(str(r["text"]).split())
    return f"   - [{r.get('kind', 'fact')}] {text if max_text is None else _clip(text, max_text)}  ({r['id']})"


def prime_lines(global_live, project_live, *, limit=12, max_text=160, max_chars=None):
    """The compact block injected into a fresh context.

    Every rule (decision, correction, preference) is shown whole, newest first,
    global ones before the project's. Facts take the lines the rules leave free
    under `limit`, clipped at `max_text`, shared between the scopes; the last
    line counts the facts left out. `max_chars` is the room the host gives a
    hook: past it the facts go first, then the oldest rules, and the second line
    says how many rules are missing and how to read them. An entry that looks
    like a credential (written before the screen existed) is never shown."""
    def newest(rs):
        rs = [r for r in rs if not looks_secret(str(r.get("text", "")))]
        order = sorted(enumerate(rs), key=lambda p: (str(p[1].get("ts", "")), p[0]), reverse=True)
        return [r for _, r in order]

    scopes = [("About you (global)", newest(global_live)), ("This project", newest(project_live))]
    scopes = [(title, [r for r in rs if r.get("kind") in RULE_KINDS],
               [r for r in rs if r.get("kind") not in RULE_KINDS]) for title, rs in scopes if rs]
    if not scopes:
        return []
    n_facts = sum(len(facts) for _, _, facts in scopes)

    def render(rules, take):
        """The block with these rule ids and the newest `take[i]` facts of each scope."""
        missing = sum(len(rs) for _, rs, _ in scopes) - len(rules)
        out = ["[devmode] Memory: apply these, and record new ones with .devmode/memory.py add"]
        if missing:
            out.append(f"  ! {missing} more rule{'s' if missing > 1 else ''} did not fit here. Before any work, "
                       "read them all: python3 .devmode/memory.py prime")
        for (title, rs, facts), n in zip(scopes, take):
            rows = [_row(r) for r in rs if r["id"] in rules] + [_row(r, max_text) for r in facts[:n]]
            if rows:
                out += [f"  {title}:"] + rows
        hidden = n_facts - sum(take)
        if hidden:
            out.append(f"  ({hidden} fact{'s' if hidden > 1 else ''} not shown: python3 .devmode/memory.py list)")
        return out

    def fits(lines):
        return max_chars is None or len("\n".join(lines)) <= max_chars

    every = [r for _, rs, _ in scopes for r in rs]
    room = max(0, limit - 1 - len(scopes) - len(every))
    share = room // len(scopes)
    take = [min(len(facts), share) for _, _, facts in scopes]
    for i, (_, _, facts) in enumerate(scopes):  # hand the leftover room to whoever can use it
        take[i] = min(len(facts), take[i] + room - sum(take))
    rules = {r["id"] for r in every}
    while sum(take) and not fits(render(rules, take)):
        take[take.index(max(take))] -= 1
    if fits(render(rules, take)):
        return render(rules, take)
    # Too many rules for the host: the newest that fit, whole. The empty block already carries both notices.
    left = max_chars - len("\n".join(render(set(), take))) - sum(len(title) + 4 for title, _, _ in scopes)
    rules = set()
    for r in newest(every):
        size = len(_row(r)) + 1
        if size <= left:
            rules.add(r["id"])
            left -= size
    return render(rules, take)


# ---------------------------------------------------------------- shell


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _path(scope, root):
    if scope == "global":
        home = os.environ.get("DEVMODE_HOME") or os.path.join(os.path.expanduser("~"), ".devmode")
        return os.path.join(home, "memories.jsonl")
    return os.path.join(root, ".beads", "memories.jsonl")


def _read(path):
    """Every parseable record. A line that is not UTF-8 or not JSON is skipped
    on its own, so one damaged line never hides the rest of the file."""
    rows = []
    try:
        with open(path, "rb") as fh:
            for raw in fh:
                try:
                    line = raw.decode("utf-8").strip()
                    if line:
                        rows.append(json.loads(line))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
    except FileNotFoundError:
        pass
    return rows


class Redirected(OSError):
    """The memory path is a link or not a regular file: never written through."""


def _open_private(path):
    """Open the log for appending, owner-only (0600), never through a link.

    A file the user already owns is tightened to 0600 in place (an older install
    created it 0644); its content is never rewritten."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as e:
        if os.path.islink(path):
            raise Redirected(f"{path} is a link; memory is never written through one") from e
        raise
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise Redirected(f"{path} is not a regular file")
    if st.st_uid == os.getuid() and st.st_mode & 0o077:
        os.fchmod(fd, 0o600)
    return fd


def _touch_private(path):
    """Create the file owner-only (0600) without touching what is already in it."""
    os.close(_open_private(path))


def _append(path, rec):
    line = json.dumps(rec, ensure_ascii=False) + "\n"
    fd = _open_private(path)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


MIRRORED = "mirrored to bd"


def _bd(root, *args):
    """Mirror into Beads. Best effort: returns a short status, never raises."""
    if os.environ.get("DEVMODE_MEMORY_NO_BD") or not shutil.which("bd"):
        return "mirror skipped (bd not available)"
    try:
        p = subprocess.run(["bd", "-C", root, *args], capture_output=True, text=True, timeout=15)
        return MIRRORED if p.returncode == 0 else "mirror skipped (bd returned an error)"
    except Exception:
        return "mirror skipped (bd did not answer)"


def cmd_init(a):
    path = _path("project", a.root)
    try:
        _touch_private(path)
    except Redirected as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    print(f"ok {os.path.relpath(path, a.root)}")
    return 0


def _refuse_secrets(*fields):
    """Every persisted field is screened, not just the text. True when refused."""
    if any(f and looks_secret(str(f)) for f in fields):
        print("refused: a field looks like a credential; memory never stores secrets", file=sys.stderr)
        return True
    return False


def cmd_add(a):
    if _refuse_secrets(a.text, a.tags, a.supersedes):
        return 2
    if a.supersedes and not _ID_RE.match(a.supersedes):
        print("error: --supersedes takes a memory id (m-xxxxxxxxxx)", file=sys.stderr)
        return 1
    try:
        rec = make_record(a.text, kind=a.kind, scope=a.scope, now=_now(),
                          tags=[t for t in (a.tags or "").split(",") if t], supersedes=a.supersedes)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if a.supersedes and not any(r["id"] == a.supersedes for r in _live(a.scope, a.root)):
        other = next(s for s in SCOPES if s != a.scope)
        hint = (f"; it lives in the {other} scope, pass --scope {other}"
                if any(r["id"] == a.supersedes for r in _live(other, a.root)) else "")
        print(f"error: no live {a.scope} memory {a.supersedes}{hint}", file=sys.stderr)
        return 1
    path = _path(a.scope, a.root)
    try:
        _append(path, rec)
    except Redirected as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    if a.scope == "project":
        status = _bd(a.root, "remember", rec["text"], "--key", f"devmode-{rec['id']}")
        if status == MIRRORED and a.supersedes and a.supersedes != rec["id"]:
            # the replaced key leaves bd only once the new one is safely there
            gone = _bd(a.root, "forget", f"devmode-{a.supersedes}")
            if gone != MIRRORED:
                status = (f"new key mirrored, but devmode-{a.supersedes} is still in bd ({gone}); "
                          f"retry: bd forget devmode-{a.supersedes}")
    else:
        status = "global (not mirrored)"
    print(f"ok {rec['id']} {a.scope} · {status}")
    return 0


def _live(scope, root):
    return fold(_read(_path(scope, root)))


def cmd_list(a):
    scopes = SCOPES if a.scope == "all" else (a.scope,)
    rows = [r for s in scopes for r in _live(s, a.root)]
    if a.query:
        q = _norm(a.query)
        rows = [r for r in rows if q in _norm(r["text"]) or q in [t.lower() for t in r.get("tags", [])]]
    if a.json:
        print(json.dumps(rows, ensure_ascii=False))
    else:
        for r in rows:
            print(f"{r['id']}  {r.get('scope', '?'):<7} {r.get('kind', '?'):<10} {r['text']}")
    return 0


def cmd_forget(a):
    if _refuse_secrets(a.id, a.reason):
        return 2
    for scope in SCOPES:
        if any(r["id"] == a.id for r in _live(scope, a.root)):
            try:
                _append(_path(scope, a.root), {"v": 1, "op": "forget", "id": a.id, "ts": _now(),
                                               "reason": a.reason or ""})
            except Redirected as e:
                print(f"refused: {e}", file=sys.stderr)
                return 1
            status = _bd(a.root, "forget", f"devmode-{a.id}") if scope == "project" else "global"
            print(f"ok forgot {a.id} · {status}")
            return 0
    print(f"error: no live memory {a.id}", file=sys.stderr)
    return 1


def cmd_prime(a):
    try:
        lines = prime_lines(_live("global", a.root), _live("project", a.root), limit=a.limit,
                            max_chars=a.max_chars)
    except Exception:
        return 0  # a memory hint must never block a session
    if lines:
        print("\n".join(lines))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="memory.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--root", default=os.environ.get("CLAUDE_PROJECT_DIR", "."))

    common(sub.add_parser("init"))
    sp = sub.add_parser("add")
    sp.add_argument("text")
    sp.add_argument("--kind", default="fact", choices=KINDS)
    sp.add_argument("--scope", default="project", choices=SCOPES)
    sp.add_argument("--tags")
    sp.add_argument("--supersedes")
    common(sp)
    sp = sub.add_parser("list")
    sp.add_argument("--scope", default="all", choices=("all",) + SCOPES)
    sp.add_argument("--query")
    sp.add_argument("--json", action="store_true")
    common(sp)
    sp = sub.add_parser("forget")
    sp.add_argument("id")
    sp.add_argument("--reason")
    common(sp)
    sp = sub.add_parser("prime")
    sp.add_argument("--limit", type=int, default=12)
    sp.add_argument("--max-chars", type=int)
    common(sp)
    a = p.parse_args(argv)
    a.root = os.path.abspath(a.root)
    return {"init": cmd_init, "add": cmd_add, "list": cmd_list,
            "forget": cmd_forget, "prime": cmd_prime}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
