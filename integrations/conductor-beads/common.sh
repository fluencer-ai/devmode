# shellcheck shell=bash
#
# Shared shell helpers for install.sh and update.sh.
#
# Sourced by both, so a check or a marker can never drift between them. The JSON
# and TOML edits live in wiring.py next to this file. The sourcing script sets
# DEVMODE_TARGET (the project root) before calling anything that needs it.

WIRING="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/wiring.py"

AGENTS_POINTER_MARKER='<!-- devmode: Codex base process;'

# validate_json_file <path>: 0 when the file is absent or valid JSON.
validate_json_file() {
  python3 "$WIRING" validate-json "$1"
}

# A pointer is only non-destructive when its target is actually a devmode
# adapter. Exact templates, recognizable devmode adapters, and already-managed
# adapters are safe; an unrelated same-name file is not.
# adapter_target_is_safe <adapter> <template> <marker>
adapter_target_is_safe() {
  local adapter="$1" template="$2" marker="$3" rel="${1#"$DEVMODE_TARGET"/}"
  [ ! -e "$adapter" ] && return 0
  cmp -s "$template" "$adapter" && return 0
  grep -Fq "$marker" "$adapter" 2>/dev/null && return 0
  grep -Fqx "$rel" "$DEVMODE_TARGET/.devmode/managed-files" 2>/dev/null && return 0
  return 1
}

# append_agents_pointer <AGENTS.md>: keep the project's AGENTS.md as the host
# and add one Codex pointer to AGENTS.devmode.md. 0 = appended, 1 = present.
append_agents_pointer() {
  local agents="$1"
  grep -q "$AGENTS_POINTER_MARKER" "$agents" 2>/dev/null && return 1
  printf '\n%s project instructions above take precedence -->\n## devmode for Codex\nBefore non-trivial Codex work, read `AGENTS.devmode.md`; it maps the devmode Claude Code setup to Codex without replacing this file.\n' \
    "$AGENTS_POINTER_MARKER" >> "$agents"
}
