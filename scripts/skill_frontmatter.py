#!/usr/bin/env python3
"""Read the frontmatter of a skill, agent or command file: the one reader that
audit_skills.py, build_skill_index.py and devmode_setup.py share.

YAML-ish, no dependency. The block runs from a leading `---` to the next line
that starts with `---`; with no closing line there is no frontmatter. A key is
a `name:` line at column 0; any other non-blank line continues the value above.

  parse(text)        flat key -> value dict (continuations joined by a space),
                     or None when there is no frontmatter
  description(text)  the description as one line: a `>`/`|` block header is
                     dropped, a quoted value is unwrapped, lines are joined by
                     a space; "" when absent
"""
from __future__ import annotations

import re

_KEY = re.compile(r"^([A-Za-z_][\w-]*):\s*(.*)$")
# `>` or `|`, an optional chomping (+/-) and indentation (1-9) indicator in
# either order, then nothing but an optional comment.
_BLOCK_HEADER = re.compile(r"^[>|](?:[1-9][+-]?|[+-][1-9]?)?(?:\s+#.*)?$")
_DOUBLE = re.compile(r'^"((?:[^"\\]|\\.)*)"$', re.S)
_SINGLE = re.compile(r"^'((?:[^']|'')*)'$", re.S)


def _fields(text: str) -> dict[str, tuple[str, list[str]]] | None:
    """Each key's first-line value and its continuation lines, all stripped."""
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    fields: dict[str, tuple[str, list[str]]] = {}
    key = None
    for line in text[3:end].splitlines():
        m = _KEY.match(line)
        if m:
            key = m.group(1)
            fields[key] = (m.group(2).strip(), [])
        elif key and line.strip():  # a continued value (plain or a `>-` block)
            fields[key][1].append(line.strip())
    return fields


def parse(text: str) -> dict[str, str] | None:
    """The frontmatter as a flat key -> value dict, or None if there is none."""
    fields = _fields(text)
    if fields is None:
        return None
    return {k: " ".join([first, *rest]).strip() for k, (first, rest) in fields.items()}


def _unquote(value: str) -> str:
    """Unwrap one well-formed quoted scalar; leave anything else as it is."""
    m = _DOUBLE.match(value)
    if m:
        return re.sub(r"\\(.)", lambda e: {"n": " ", "t": " "}.get(e.group(1), e.group(1)),
                      m.group(1))
    m = _SINGLE.match(value)
    if m:
        return m.group(1).replace("''", "'")
    return value


def hidden(fm: dict[str, str] | None) -> bool:
    """True when `disable-model-invocation` is a YAML true (any case, quoted or not)."""
    if not fm:
        return False
    return _unquote(fm.get("disable-model-invocation", "").strip()).lower() == "true"


def description(text: str) -> str:
    """The `description` value as one line, or "" when there is none."""
    fields = _fields(text) or {}
    if "description" not in fields:
        return ""
    first, rest = fields["description"]
    if _BLOCK_HEADER.match(first):
        return " ".join(rest)
    return _unquote(" ".join([first, *rest]).strip()).strip()
