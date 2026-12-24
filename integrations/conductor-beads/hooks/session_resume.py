#!/usr/bin/env python3
"""devmode session-resume: a SessionStart hook that injects a *warm* resume
context so a fresh session doesn't start cold (context-engineering: survive
compaction; loop-engineering: maintain external state and resume from it).

It reads the project's own durable state (`.devmode/scorecard.json` + the active
conductor track) and prints a compact pointer to stdout, which Claude Code adds
to the session's starting context. It also prints the memory block from
`.devmode/memory.py prime`: every preference, decision and correction, then the
facts that fit. This runs once per session, never per message. Pure read,
fail-OPEN: any problem → print nothing, exit 0 (a resume hint must never block a
session).
"""
import glob
import json
import os
import subprocess
import sys

MEMORY_LIMIT = 8  # facts are shown only while the block is under this many lines; rules always are
# Claude Code hands over at most 10,000 characters of a hook's stdout; past that the session gets a
# 2,000-character preview and a file path. So the memory gets what the resume hint leaves of this.
MAX_OUTPUT = 9900

CRITERIA = ["correctness", "design", "testing", "safety", "clarity"]


def _overall(entry):
    """Mean of the numeric criterion scores present, or None. A badly shaped
    scores field drops the score, not the whole hint. codex_hooks.py carries a
    copy; test_session_resume.WarmResumeParityTest keeps the two in step."""
    s = entry.get("scores")
    if not isinstance(s, dict):
        return None
    vals = [s[c]["score"] for c in CRITERIA
            if isinstance(s.get(c), dict) and isinstance(s[c].get("score"), (int, float))
            and not isinstance(s[c]["score"], bool)]
    return round(sum(vals) / len(vals), 1) if vals else None


def is_devmode_memory(script):
    """Run only devmode's own memory tool, never a same-named project file."""
    try:
        with open(script, encoding="utf-8", errors="replace") as fh:
            return '"""devmode memory:' in fh.read(400)
    except OSError:
        return False


def memory_block(root, max_chars=MAX_OUTPUT):
    """The `memory.py prime` output within max_chars, or [] when there is no memory or no script."""
    script = os.path.join(root, ".devmode", "memory.py")
    if not is_devmode_memory(script):
        return []
    try:
        p = subprocess.run([sys.executable, script, "prime", "--root", root,
                            "--limit", str(MEMORY_LIMIT), "--max-chars", str(max_chars)],
                           capture_output=True, text=True, timeout=5)
    except Exception:
        return []
    return p.stdout.strip().splitlines() if p.returncode == 0 else []


def resume_block(root):
    try:
        with open(os.path.join(root, ".devmode", "scorecard.json")) as fh:
            hist = json.load(fh)
    except Exception:
        return []  # no devmode state here, nothing to resume
    if not isinstance(hist, list) or not hist or not isinstance(hist[-1], dict):
        return []
    last = hist[-1]
    lines = ["[devmode] Warm resume, pick up where the loop left off:"]
    o = _overall(last)
    lines.append(f"  • Last phase: {last.get('phase', '?')}"
                 + (f" ({o}/10)" if o is not None else "")
                 + (f": {last['summary']}" if last.get("summary") else ""))
    # active track: the most recently touched track dir with a spec
    tracks = [d for d in glob.glob(os.path.join(root, "conductor", "tracks", "*"))
              if os.path.isdir(d) and os.path.exists(os.path.join(d, "spec.md"))]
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
    return lines


def main():
    root = os.environ.get("CLAUDE_PROJECT_DIR", ".")
    lines = []
    for block in (resume_block,  # each fails open on its own
                  lambda r: memory_block(r, max(0, MAX_OUTPUT - len("\n".join(lines)) - 1))):
        try:
            lines += block(root)
        except Exception:
            pass
    if lines:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
