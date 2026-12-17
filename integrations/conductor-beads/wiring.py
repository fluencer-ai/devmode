#!/usr/bin/env python3
"""devmode wiring: the JSON and TOML edits install.sh and update.sh share.

Both scripts used to carry their own inline copies of this code, and copies
drift. Each command is one small, idempotent edit of one project file:

  validate-json PATH                    exit 1 if PATH exists and is not JSON
  claude-gates PATH [--no-session]      wire the Claude gates (+ SessionStart)
  check-claude-gates PATH [--no-session]  exit 0 only if every gate is wired
  session-hook PATH [--no-session]      wire only the SessionStart memory hook
  codex-hooks PATH [--no-session]       wire the Codex adapter's events
  codex-config TEMPLATE PATH [--may-adopt]  merge the devmode keys into config.toml
  beads-off PATH                        set conductor/beads.json enabled:false
  inside ROOT PATH                      exit 0 if PATH's real path is in ROOT

--no-session (install --no-session-hook) also takes devmode's own SessionStart
entry out again, matched by its exact command; every other hook stays.
Invalid JSON is never rewritten: the command prints the error and exits 1.
"""
import copy
import json
import os
import re
import sys

CLAUDE_HOOK = 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/%s"'
GUARDRAIL = CLAUDE_HOOK % "guardrails.py"
STOP_GATES = (CLAUDE_HOOK % "verify_gate.py", CLAUDE_HOOK % "devmode_phase_gate.py")
SESSION = CLAUDE_HOOK % "session_resume.py"
GUARDRAIL_MATCHER = "Bash|Write|Edit|MultiEdit|NotebookEdit"
CODEX = 'python3 "$(git rev-parse --show-toplevel 2>/dev/null || pwd)/.codex/hooks/codex_hooks.py"'


class InvalidJSON(Exception):
    pass


def load_json(path):
    """The file's object, {} when it is absent; InvalidJSON when unreadable."""
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except Exception as error:
        raise InvalidJSON(f"invalid JSON in {path}: {error}")


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)


def wired(hooks, event, command):
    return any(h.get("command") == command for g in hooks.get(event, []) for h in g.get("hooks", []))


def unwire(path, hooks, event, command):
    """Drop the handlers whose command is exactly devmode's, then any group or
    event left empty by that. A user hook, even one in the same group or with a
    similar command, is never touched. -> True when something was removed."""
    groups = hooks.get(event)
    if not isinstance(groups, list):
        return False
    removed = False
    kept_groups = []
    for group in groups:
        handlers = group.get("hooks", []) if isinstance(group, dict) else []
        kept = [h for h in handlers if not (isinstance(h, dict) and h.get("command") == command)]
        if len(kept) == len(handlers):
            kept_groups.append(group)
            continue
        removed = True
        if kept:
            group["hooks"] = kept
            kept_groups.append(group)
    if not removed:
        return False
    if kept_groups:
        hooks[event] = kept_groups
    else:
        del hooks[event]
    shown = os.path.join(os.path.basename(os.path.dirname(path)), os.path.basename(path))
    print("  removed devmode's %s hook from %s (--no-session-hook)" % (event, shown))
    return True


def claude_gates(path, session=True):
    data = load_json(path)
    hooks = data.setdefault("hooks", {})
    pre = hooks.setdefault("PreToolUse", [])
    if not wired(hooks, "PreToolUse", GUARDRAIL):
        pre.append({"matcher": GUARDRAIL_MATCHER, "hooks": [{"type": "command", "command": GUARDRAIL}]})
    stop = hooks.setdefault("Stop", [])
    for command in STOP_GATES:
        if not wired(hooks, "Stop", command):
            stop.append({"hooks": [{"type": "command", "command": command}]})
    if session:
        start = hooks.setdefault("SessionStart", [])
        if not wired(hooks, "SessionStart", SESSION):
            start.append({"hooks": [{"type": "command", "command": SESSION}]})
    else:
        unwire(path, hooks, "SessionStart", SESSION)
    save_json(path, data)


def check_claude_gates(path, session=True):
    """Prove the wiring landed instead of announcing gates that may not exist."""
    try:
        data = load_json(path)
    except InvalidJSON:
        return 1
    found = {
        c.get("command", "")
        for event in data.get("hooks", {}).values()
        for g in event
        for c in g.get("hooks", [])
    }
    need = ["guardrails.py", "verify_gate.py", "devmode_phase_gate.py"]
    if session:
        need.append("session_resume.py")
    return 0 if all(any(n in f for f in found) for n in need) else 1


def session_hook(path, session=True):
    data = load_json(path)
    if not session:
        # Off: only ever remove, and leave the file byte for byte when there is
        # nothing of devmode's in it (or no file at all).
        # The same call serves .claude/settings.json and .codex/hooks.json.
        hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
        removed = [unwire(path, hooks, "SessionStart", command) for command in (SESSION, CODEX)]
        if any(removed):
            save_json(path, data)
        return
    start = data.setdefault("hooks", {}).setdefault("SessionStart", [])
    if not wired(data["hooks"], "SessionStart", SESSION):
        start.append({"hooks": [{"type": "command", "command": SESSION}]})
    save_json(path, data)


def codex_hooks(path, session=True):
    data = load_json(path)
    data.setdefault("description", "devmode Codex compatibility hooks.")
    hooks = data.setdefault("hooks", {})

    def ensure(event, matcher=None, **handler):
        groups = hooks.setdefault(event, [])
        for group in groups:
            for hook in group.get("hooks", []):
                if hook.get("command") == CODEX:
                    if matcher is not None:
                        group["matcher"] = matcher
                    hook.update(handler)
                    return
        group = {"hooks": [{"type": "command", "command": CODEX, **handler}]}
        if matcher is not None:
            group["matcher"] = matcher
        groups.append(group)

    if session:
        ensure("SessionStart", "startup|resume|clear|compact",
               statusMessage="Loading devmode resume context", additionalContextLimit=5000)
    else:
        unwire(path, hooks, "SessionStart", CODEX)
    ensure("UserPromptSubmit")
    ensure("PreToolUse", "Bash|apply_patch|Edit|Write|MultiEdit|NotebookEdit",
           statusMessage="Checking devmode guardrails")
    ensure("PostToolUse", "Bash|apply_patch|Edit|Write|MultiEdit|NotebookEdit|Agent|spawn_agent")
    ensure("Stop", None, timeout=30)
    save_json(path, data)


def beads_off(path):
    """Make the state on disk honest, so nothing downstream trusts a dead layer."""
    try:
        data = load_json(path)
    except InvalidJSON:
        return
    if data.get("enabled") is True:
        data["enabled"] = False
        data.setdefault("_devmode", {})["disabled_reason"] = (
            "beads_doctor found the memory layer not live at install time; set back "
            "to true once `python3 .devmode/beads_doctor.py .` passes.")
        save_json(path, data)
        print("  ! conductor/beads.json set enabled:false so it matches reality")


def inside(root, path):
    """True when PATH, every link on it followed, stays within ROOT."""
    root = os.path.realpath(root)
    real = os.path.realpath(path)
    return real == root or real.startswith(root.rstrip(os.sep) + os.sep)


# --- .codex/config.toml -------------------------------------------------------
# devmode owns exactly the keys the template declares (marked in-file by the
# `devmode-managed` line) and preserves everything else: user keys, user tables,
# comments, ordering. Without that marker the file is user-authored: devmode may
# add a key it is missing, never rewrite a value, and does not claim ownership.
#
# The marker line says "delete this line to own the file", so a missing marker
# is never taken back on its own. The one exception is --may-adopt, which
# update.sh passes only for a project with no ownership manifest
# (.devmode/managed-files): an install that old may hold a devmode template
# written before the marker existed. Every devmode that keeps the manifest
# wrote the marker and recorded the file, so there a missing marker means the
# user deleted it (or wrote the file), and the file stays theirs for good.

MARKER = re.compile(r"^#\s*devmode-managed:\s*codex-config\s+v\d+")
# Deliberately strict: a table header or key at column 0, so an indented line
# inside a user's multi-line array can never be mistaken for either.
TABLE = re.compile(r"^\[([^\[\]]+)\]\s*(?:#.*)?$")
ARRAY_TABLE = re.compile(r"^\[\[([^\[\]]+)\]\]\s*(?:#.*)?$")
KEY = re.compile(r"^([A-Za-z0-9_.\"'-]+)\s*=")


def table_header(line, index):
    array = ARRAY_TABLE.match(line)
    if array:
        # Each array element is its own opaque scope. Template-owned keys never
        # live here, but recognizing the boundary prevents keys from leaking
        # into the preceding/root table during the merge.
        return "@array:%s:%s" % (index, array.group(1))
    header = TABLE.match(line)
    return header.group(1) if header else None


def scan(lines):
    """-> {(table, key): (index, line)}; first definition wins, as TOML does."""
    table, found = "", {}
    for index, line in enumerate(lines):
        header = table_header(line, index)
        if header is not None:
            table = header
            continue
        key = KEY.match(line)
        if key:
            found.setdefault((table, key.group(1)), (index, line.rstrip()))
    return found


def insert_missing(lines, missing):
    """Append each block at the end of its own table, creating the table if new."""
    result, table = [], ""

    def flush(name, before_header):
        block = missing.pop(name, None)
        if not block:
            return
        while result and not result[-1].strip():
            result.pop()
        result.extend(block)
        if before_header:
            result.append("")

    for index, line in enumerate(lines):
        header = table_header(line, index)
        if header is not None:
            flush(table, True)
            table = header
        result.append(line)
    flush(table, False)
    for name in list(missing):
        block = missing.pop(name)
        while result and not result[-1].strip():
            result.pop()
        result.append("")
        if name:
            result.append("[%s]" % name)
        result.extend(block)
    return result


def template_setting(table, line):
    return "%s.%s" % (table, line.strip()) if table else line.strip()


def lookup(data, table, key):
    """-> (found, value) for a template key in parsed TOML."""
    scope = data.get(table) if table else data
    if not isinstance(scope, dict) or key not in scope:
        return False, None
    return True, scope[key]


def refuse(reason, settings, known=True):
    """Leave the file as it is and say what to set by hand. known=False means
    the file could not be read as TOML, so every devmode setting is listed."""
    if not known:
        hint = "check by hand that it sets: %s" % ", ".join(settings)
    elif settings:
        hint = "add by hand: %s" % ", ".join(settings)
    else:
        hint = "nothing to add by hand: your values already match"
    print("refused: %s; %s" % (reason, hint))


def unsafe_shape(lines, data, tables):
    """Why the line merge cannot edit a template table, or None. TOML lets a
    table be written as dotted keys or an inline table with no [table] header;
    the merge only understands the header form."""
    headers = {table_header(line, index) for index, line in enumerate(lines)}
    root_keys = [key for (table, key) in scan(lines) if table == ""]
    for table in tables:
        if table not in data or table in headers:
            continue
        if table in root_keys:
            return "it sets [%s] as an inline table (%s = { ... })" % (table, table)
        if any(key.startswith(table + ".") for key in root_keys):
            return "it sets [%s] with dotted keys (%s.<key> = ...)" % (table, table)
    return None


def codex_config(template_path, path, may_adopt=False):
    """Merge; print a one-line summary. A leading 'user-owned: ' means the file
    has no devmode marker, and 'refused: ' that the file was left untouched
    because the merge cannot edit it safely: in both cases the caller must not
    record it as managed. may_adopt: see the note above MARKER."""
    with open(template_path, encoding="utf-8") as handle:
        template_text = handle.read()
    template = template_text.splitlines()
    with open(path, encoding="utf-8") as handle:
        original = handle.read()
    out = original.splitlines()

    owned = any(MARKER.match(line) for line in out)
    wanted, present = scan(template), scan(out)
    every_setting = [template_setting(table, line) for (table, _), (_, line) in wanted.items()]

    # The merge edits lines; only a real TOML parser can tell whether those
    # lines mean what the merge assumes. tomllib ships with Python 3.11+.
    try:
        import tomllib
    except ImportError:
        refuse("checking it safely needs Python 3.11 or later (tomllib)", every_setting, known=False)
        return
    try:
        data = tomllib.loads(original)
    except tomllib.TOMLDecodeError as error:
        refuse("it does not parse as TOML (%s)" % error, every_setting, known=False)
        return
    template_data = tomllib.loads(template_text)

    # What the file must hold after the merge: template values where the key is
    # missing (or the file is devmode's), the user's values everywhere else.
    expected, by_hand = copy.deepcopy(data), []
    for (table, key), (_, line) in wanted.items():
        value = lookup(template_data, table, key)[1]
        found, current = lookup(data, table, key)
        if found and (not owned or current == value):
            continue
        by_hand.append(template_setting(table, line))
        if table and not isinstance(expected.get(table), dict):
            expected[table] = {}
        (expected[table] if table else expected)[key] = value

    shape = unsafe_shape(out, data, {table for (table, _) in wanted if table})
    if shape:
        refuse(shape, by_hand)
        return
    refreshed, added, kept, missing = [], [], [], {}
    matched = 0

    for (table, key), (_, template_line) in wanted.items():
        label = "%s.%s" % (table, key) if table else key
        if (table, key) not in present:
            missing.setdefault(table, []).append(template_line)
            added.append(label)
            continue
        index, current = present[(table, key)]
        if current.strip() == template_line.strip():
            matched += 1
            continue
        if owned:
            out[index] = template_line
            refreshed.append(label)
        else:
            kept.append(label)

    out = insert_missing(out, missing)

    marker = next((line for line in template if MARKER.match(line)), None)
    if marker and owned:
        out = [marker if MARKER.match(line) else line for line in out]
    elif may_adopt and marker and not kept and matched and set(present) <= set(wanted):
        # Only template keys, some there and none diverged: an unmodified
        # older template, so adopt it. A key of the user's own (even next to
        # devmode keys an earlier update added) keeps the file theirs.
        out.insert(0, marker)
        owned = True

    text = "\n".join(out).rstrip("\n") + "\n"
    try:
        equivalent = tomllib.loads(text) == expected
    except tomllib.TOMLDecodeError:
        equivalent = False
    if not equivalent:
        refuse("the line merge would not keep it valid, equivalent TOML", by_hand)
        return
    if text != original:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    parts = []
    if refreshed:
        parts.append("refreshed %s" % ", ".join(refreshed))
    if added:
        parts.append("added %s" % ", ".join(added))
    if kept:
        parts.append("kept your value for %s" % ", ".join(kept))
    print(("" if owned else "user-owned: ") + ("; ".join(parts) or "already current"))


USAGE = __doc__.split("\n\n")[2]


def main(argv):
    if len(argv) < 2:
        sys.stderr.write("usage:\n" + USAGE + "\n")
        return 2
    command, args = argv[0], argv[1:]
    session = "--no-session" not in args
    may_adopt = "--may-adopt" in args
    args = [a for a in args if a not in ("--no-session", "--may-adopt")]
    try:
        if command == "validate-json" and len(args) == 1:
            load_json(args[0])
        elif command == "claude-gates" and len(args) == 1:
            claude_gates(args[0], session)
        elif command == "check-claude-gates" and len(args) == 1:
            return check_claude_gates(args[0], session)
        elif command == "session-hook" and len(args) == 1:
            session_hook(args[0], session)
        elif command == "codex-hooks" and len(args) == 1:
            codex_hooks(args[0], session)
        elif command == "codex-config" and len(args) == 2:
            codex_config(args[0], args[1], may_adopt)
        elif command == "beads-off" and len(args) == 1:
            beads_off(args[0])
        elif command == "inside" and len(args) == 2:
            return 0 if inside(args[0], args[1]) else 1
        else:
            sys.stderr.write("usage:\n" + USAGE + "\n")
            return 2
    except InvalidJSON as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
