#!/usr/bin/env bash
#
# devmode update: refresh the devmode-MANAGED files in an existing project to the
# current base, WITHOUT touching anything the project owns.
#
# Overwrites (devmode-owned, versioned in the base): .claude/skills/ (and removes
# managed copies of skills v2 fused away), the .agents/skills/ launcher (plus
# every skill link only when .devmode/codex-skills says full), the role agents + the orchestrator, Codex agent
# adapters, the /devmode command, the hooks, the .devmode scripts
# (scorecard/dashboard/goal_brief/beads_doctor/memory), the references, the conductor workflow
# adapter + INTEGRATION.md + per-track templates, and CLAUDE.devmode.md /
# AGENTS.devmode.md (only if present or needed as non-destructive pointers).
# A managed skill or file that differs from what devmode would write is first
# moved to .devmode/backups/<stamp>/ (leading dots as dot-, a .bak suffix, so no
# host loads it); each backup path is printed.
# Merges (never replaces): the devmode-owned keys in .codex/config.toml (your
# own keys, tables and comments in that file are preserved).
#
# NEVER touches (project-owned): CLAUDE.md, UBIQUITOUS_LANGUAGE.md, conductor
# product/tech-stack/tracks/patterns/beads.json, your tracks/specs/code,
# .devmode/scorecard.json + gates.json, .beads/memories.jsonl, devmode-dashboard.html,
# user-added skills.
#
# Usage:  ./update.sh <project-dir>
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEVMODE_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
TPL="$SCRIPT_DIR/templates"
# shellcheck source=common.sh
. "$SCRIPT_DIR/common.sh"

c_blue=$'\033[34m'; c_green=$'\033[32m'; c_yellow=$'\033[33m'; c_red=$'\033[31m'; c_off=$'\033[0m'
ok()   { printf "%s✓%s %s\n" "$c_green" "$c_off" "$*"; }
warn() { printf "%s!%s %s\n" "$c_yellow" "$c_off" "$*"; }
err()  { printf "%s✗%s %s\n" "$c_red" "$c_off" "$*" >&2; }
step() { printf "\n%s== %s ==%s\n" "$c_blue" "$*" "$c_off"; }

# .codex/config.toml has to be able to EVOLVE. Leaving any divergent file frozen
# forever means a template fix never reaches a project. wiring.py codex-config
# merges only the keys the template declares and keeps everything else. When the
# file uses a TOML shape that merge cannot edit safely (inline tables, dotted
# keys), does not parse, or Python has no tomllib (before 3.11), it is left as it
# is, the warning says what to add by hand, and it is not recorded as managed.
# A recorded file whose devmode-managed line is gone was given to the user (the
# line says so): it stays theirs and leaves the manifest. Only an install with
# no manifest at all may have its marker-less template adopted (see wiring.py).
merge_codex_config() {
  local src="$1" dst="$2" summary adopt=""
  write_allowed "$dst" || return 0
  if [ ! -e "$dst" ]; then
    mkdir -p "$(dirname "$dst")"
    cp "$src" "$dst"
    mark_managed "${dst#"$P"/}"
    ok ".codex/config.toml written"
    return 0
  fi
  if cmp -s "$src" "$dst"; then
    mark_managed "${dst#"$P"/}"
    ok ".codex/config.toml already current"
    return 0
  fi
  [ "$LEGACY_OWNERSHIP" -eq 1 ] && adopt="--may-adopt"
  if ! summary="$(python3 "$WIRING" codex-config "$src" "$dst" $adopt)"; then
    err ".codex/config.toml merge FAILED: file left untouched"
    return 1
  fi
  case "$summary" in
    refused:*)    warn ".codex/config.toml left untouched: ${summary#refused: }" ;;
    user-owned:*)
      if is_managed "${dst#"$P"/}"; then
        unmark_managed "${dst#"$P"/}"
        warn ".codex/config.toml is yours now (its devmode-managed line was deleted); devmode will only add keys it is missing"
      fi
      warn ".codex/config.toml: ${summary#user-owned: } (no devmode marker)" ;;
    *)            mark_managed "${dst#"$P"/}"; ok ".codex/config.toml: $summary" ;;
  esac
}

replace_codex_skill_link() {
  local skill_name="$1"
  local source="$P/.claude/skills/$skill_name"
  local destination="$P/.agents/skills/$skill_name"
  local target="../../.claude/skills/$skill_name"
  local rel=".agents/skills/$skill_name"

  write_allowed "$destination" || return 1
  if [ -L "$destination" ] && [ "$(readlink "$destination")" = "$target" ]; then
    mark_managed "$rel"
    return 0
  fi
  # Older Codex ports copied the same skill tree a second time and had no
  # ownership manifest. An exact duplicate is safe to collapse to the shared
  # link; a divergent same-name skill remains project-owned.
  # CODEX_DUPS holds the copies proven equal BEFORE this refresh changed the
  # Claude side, so a v1 twin still collapses after its skill moved on.
  if [ -d "$destination" ] && [ ! -L "$destination" ] && \
     { case "$CODEX_DUPS" in *" $skill_name "*) true ;; *) false ;; esac; }; then
    rm -rf -- "$destination"
  elif [ -d "$destination" ] && [ -d "$source" ] && \
     diff -qr "$source" "$destination" >/dev/null 2>&1; then
    rm -rf -- "$destination"
  elif [ -L "$destination" ] || [ -e "$destination" ]; then
    if ! is_managed "$rel"; then
      warn "kept project-owned $rel"
      return 1
    fi
    if [ -L "$destination" ]; then rm -f -- "$destination"; else back_up "$destination"; fi
  fi
  ln -s "$target" "$destination"
  mark_managed "$rel"
}

# Lean Codex lists only the launcher. Drop only what devmode provably put in
# .agents/skills: a link the manifest records as ours (every Codex link the
# installer ever made was recorded; a link the user added by hand was not), or a copy recorded in
# CODEX_DUPS (an exact twin of a devmode-owned skill, taken BEFORE the refresh,
# so a v1 copy still matches). A project's own skill, linked or copied, stays.
drop_codex_skill_link() {
  local skill_name="$1"
  local destination="$P/.agents/skills/$skill_name"

  if [ -L "$destination" ]; then
    if [ "$(readlink "$destination")" = "../../.claude/skills/$skill_name" ] && \
       is_managed ".agents/skills/$skill_name" && write_allowed "$P/.agents/skills"; then
      rm -f -- "$destination"
    fi
  elif [ -d "$destination" ]; then
    case "$CODEX_DUPS" in *" $skill_name "*) write_allowed "$destination" && rm -rf -- "$destination" ;; esac
  fi
  return 0
}

usage() {
  cat <<'USAGE'
Usage: update.sh <project-dir>

Refresh the devmode-MANAGED files in an existing project to the current base.

  <project-dir>   the project to refresh (must already have devmode installed)
  -h, --help      show this help

Overwrites the devmode-owned set only (skills, role agents + orchestrator, Codex
adapters, the /devmode command, the opted-in hooks, the .devmode scripts, the
references, the conductor adapter + templates). A managed copy that differs is
first kept under .devmode/backups/<stamp>/. Merges .codex/config.toml.
Never touches CLAUDE.md, UBIQUITOUS_LANGUAGE.md, conductor product/tracks/
patterns, .devmode/scorecard.json, devmode-dashboard.html, or your code.
USAGE
}

case "${1:-}" in
  -h|--help) usage; exit 0 ;;
esac

P="${1:-}"
[ -n "$P" ] || { err "usage: update.sh <project-dir>  (see --help)"; exit 1; }
[ -d "$P" ] || { err "no such directory: $P"; exit 1; }
P="$(cd "$P" && pwd)"
set_target "$P"
[ -d "$P/.claude" ] || { err "$P has no .claude/, not a devmode project. Run install.sh first."; exit 1; }
# The ownership manifest decides what update may touch. If .devmode/ (or the
# manifest) is a link that leads outside the project, refuse before any write.
if state_link="$(escaping_link "$P/.devmode/managed-files")"; then
  err "refusing to update: ${state_link#"$P"/} is a symlink to a place outside the project"
  err "  devmode never writes through such a link; replace it with a folder. No files changed"
  exit 1
fi

if [ -e "$P/.codex/config.toml" ] && ! cmp -s "$TPL/codex.config.toml" "$P/.codex/config.toml"; then
  if ! command -v python3 >/dev/null 2>&1 || ! python3 -c 'pass' >/dev/null 2>&1; then
    err "refusing to update: python3 is required to merge .codex/config.toml; no files changed"
    exit 1
  fi
fi

# Validate opted-in hook state before creating the ownership manifest or changing
# any asset. Invalid host JSON must fail atomically, not after a partial update.
CLAUDE_DEVMODE_HOOKS=0
# The gates opt the project in; session_resume.py alone is the default memory
# hook (step 6a), which must not pull the gates in with it.
for hook_name in guardrails verify_gate devmode_phase_gate; do
  [ -f "$P/.claude/hooks/$hook_name.py" ] && CLAUDE_DEVMODE_HOOKS=1
done
if [ -f "$P/.claude/settings.json" ] && \
   grep -Eq 'guardrails\.py|verify_gate\.py|devmode_phase_gate\.py' "$P/.claude/settings.json"; then
  CLAUDE_DEVMODE_HOOKS=1
fi

CODEX_DEVMODE_HOOKS=0
if [ -f "$P/.codex/hooks/codex_hooks.py" ] || \
   { [ -f "$P/.codex/hooks.json" ] && grep -q 'codex_hooks\.py' "$P/.codex/hooks.json"; }; then
  CODEX_DEVMODE_HOOKS=1
fi

if [ "$CLAUDE_DEVMODE_HOOKS" -eq 1 ] && ! validate_json_file "$P/.claude/settings.json"; then
  err "refusing to update Claude hooks: invalid settings JSON was preserved; no files changed"
  exit 1
fi
if { [ "$CLAUDE_DEVMODE_HOOKS" -eq 1 ] || [ "$CODEX_DEVMODE_HOOKS" -eq 1 ]; } && \
   ! validate_json_file "$P/.codex/hooks.json"; then
  err "refusing to update Codex hooks: invalid hooks JSON was preserved; no files changed"
  exit 1
fi

# Do not create or preserve an instruction pointer to an unrelated same-name
# file (adapter_target_is_safe lives in common.sh).
if [ -e "$P/AGENTS.md" ] && \
   ! grep -q '^# AGENTS.md -- Codex compatibility for devmode$' "$P/AGENTS.md" 2>/dev/null && \
   ! adapter_target_is_safe \
     "$P/AGENTS.devmode.md" "$TPL/AGENTS.md" \
     'This file is the Codex adapter for a devmode project.'; then
  err "refusing to update: AGENTS.devmode.md is project-owned and is not a devmode adapter"
  err "  no devmode files were changed"
  exit 1
fi
if [ -f "$P/CLAUDE.md" ] && grep -q '@CLAUDE.devmode.md' "$P/CLAUDE.md" 2>/dev/null && \
   ! adapter_target_is_safe \
     "$P/CLAUDE.devmode.md" "$TPL/CLAUDE.md" \
     'This project uses **devmode as its base**'; then
  err "refusing to update: CLAUDE.md imports a project-owned CLAUDE.devmode.md that is not a devmode adapter"
  err "  no devmode files were changed"
  exit 1
fi

LEGACY_OWNERSHIP=0
[ -f "$P/.devmode/managed-files" ] || LEGACY_OWNERSHIP=1
MANAGED_FILES="$P/.devmode/managed-files"
mkdir -p "$(dirname "$MANAGED_FILES")"
touch "$MANAGED_FILES"
is_managed() { grep -Fqx "$1" "$MANAGED_FILES" 2>/dev/null; }
mark_managed() {
  local rel="$1"
  is_managed "$rel" || printf '%s\n' "$rel" >> "$MANAGED_FILES"
}
unmark_managed() {
  local kept
  kept="$(grep -Fvx "$1" "$MANAGED_FILES" || true)"
  if [ -n "$kept" ]; then printf '%s\n' "$kept" > "$MANAGED_FILES"; else : > "$MANAGED_FILES"; fi
}
# A managed skill or file the user edited (or added files inside) is moved aside
# by back_up (common.sh) before it is replaced; what already matches the source
# is replaced with no backup.
refresh_file() { # refresh_file <source> <destination>
  local src="$1" dst="$2" rel="${2#"$P"/}"
  write_allowed "$dst" || return 1
  if is_managed "$rel" || [ ! -e "$dst" ] || cmp -s "$src" "$dst"; then
    if [ -L "$dst" ] || { [ -e "$dst" ] && ! cmp -s "$src" "$dst"; }; then
      back_up "$dst"
    fi
    mkdir -p "$(dirname "$dst")"
    cp "$src" "$dst"
    mark_managed "$rel"
  else
    warn "kept project-owned $rel (same-name devmode asset not installed here)"
    return 1
  fi
}
refresh_tree() { # refresh_tree <source-dir> <destination-dir>
  local src="$1" dst="$2" rel="${2#"$P"/}/"
  write_allowed "$dst" || return 1
  if is_managed "$rel" || { [ -d "$dst" ] && diff -qr "$src" "$dst" >/dev/null 2>&1; } || \
     { [ ! -e "$dst" ] && [ ! -L "$dst" ]; }; then
    if [ -L "$dst" ] || { [ -e "$dst" ] && ! diff -qr "$src" "$dst" >/dev/null 2>&1; }; then
      back_up "$dst"
    fi
    rm -rf -- "$dst"
    mkdir -p "$(dirname "$dst")"
    cp -R "$src" "$dst"
    mark_managed "$rel"
  else
    warn "kept project-owned ${rel%/}/ (same-name devmode skill not installed here)"
    return 1
  fi
}

step "Updating devmode in $P (project files left untouched)"
if [ "$LEGACY_OWNERSHIP" -eq 1 ]; then
  warn "legacy install had no ownership manifest: exact/absent assets will be claimed; divergent same-name files stay project-owned"
fi

# Before any skill is refreshed, note which physical Codex copies are exact twins
# of a devmode-owned Claude skill. After the refresh a v1 twin no longer matches,
# and a twin of a project-owned skill must never count as ours.
CODEX_DUPS=" "
for codex_copy in "$P"/.agents/skills/*; do
  [ -d "$codex_copy" ] && [ ! -L "$codex_copy" ] || continue
  dup_name="$(basename "$codex_copy")"
  [ "$dup_name" = devmode ] && continue
  claude_copy="$P/.claude/skills/$dup_name"
  [ -d "$claude_copy" ] && [ ! -L "$claude_copy" ] || continue
  diff -qr "$claude_copy" "$codex_copy" >/dev/null 2>&1 || continue
  if is_managed ".claude/skills/$dup_name/" || \
     { [ -d "$DEVMODE_ROOT/skills/$dup_name" ] && diff -qr "$DEVMODE_ROOT/skills/$dup_name" "$claude_copy" >/dev/null 2>&1; }; then
    CODEX_DUPS="$CODEX_DUPS$dup_name "
  fi
done

# 1. skills: refresh only directories installed by devmode. Unrelated and
# same-name project skills are left in place.
make_dirs "$P/.claude/skills"
WITH_SKILLS=1
if [ -f "$P/.devmode/install-profile" ] && grep -Fqx 'skills=0' "$P/.devmode/install-profile"; then
  WITH_SKILLS=0
fi
skills_refreshed=0
if [ "$WITH_SKILLS" -eq 1 ]; then
  for skill_dir in "$DEVMODE_ROOT"/skills/*; do
    [ -d "$skill_dir" ] || continue
    if refresh_tree "$skill_dir" "$P/.claude/skills/$(basename "$skill_dir")"; then
      skills_refreshed=$((skills_refreshed + 1))
    fi
  done
  ok "skills → $skills_refreshed devmode-owned directories refreshed"
else
  ok "skills → global-install profile preserved (--no-skills)"
fi
# v2 fused these skills into others (their rules live on as sibling files). A
# managed copy is removed; a project-owned same-name skill is kept.
for retired in architecture-boundaries divergent-ideation testing-principles confidence-check \
               browser-testing delegate-to-cli ux-design accessibility ci-cd-automation \
               doc-contracts source-of-truth; do
  drop_codex_skill_link "$retired"
  [ -d "$P/.claude/skills/$retired" ] || continue
  if ! write_allowed "$P/.claude/skills/$retired"; then
    continue
  elif is_managed ".claude/skills/$retired/"; then
    back_up "$P/.claude/skills/$retired"
    ok "retired skill removed: $retired (fused into another skill in v2; a copy is in .devmode/backups)"
  else
    warn "kept project-owned .claude/skills/$retired/ (devmode v2 no longer ships it)"
  fi
done
# Codex lists every linked skill description on every turn, so the default is
# lean: only the devmode launcher, which reads each skill by path. A project that
# chose --codex-full keeps every link.
CODEX_FULL=0
grep -qx full "$P/.devmode/codex-skills" 2>/dev/null && CODEX_FULL=1
make_dirs "$P/.agents/skills"
codex_targets=""
if [ "$WITH_SKILLS" -eq 1 ]; then
  for skill_dir in "$DEVMODE_ROOT"/skills/*; do
    [ -d "$skill_dir" ] && codex_targets="$codex_targets $(basename "$skill_dir")"
  done
fi
# The `--with-conductor` skills are cloned from upstream into .claude/skills/,
# not carried in the base's skills/, so the loop over skills/ can never reach them.
for upstream_skill in conductor beads; do
  [ -d "$P/.claude/skills/$upstream_skill" ] && codex_targets="$codex_targets $upstream_skill"
done
for skill_name in $codex_targets; do
  if [ "$CODEX_FULL" -eq 1 ]; then
    replace_codex_skill_link "$skill_name" || true
  else
    drop_codex_skill_link "$skill_name"
  fi
done
make_dirs "$P/.agents/skills/devmode"
refresh_file "$DEVMODE_ROOT/.agents/skills/devmode/SKILL.md" "$P/.agents/skills/devmode/SKILL.md" || true
refresh_file "$DEVMODE_ROOT/.agents/skills/devmode/agents/openai.yaml" \
  "$P/.agents/skills/devmode/agents/openai.yaml" || true
if [ "$CODEX_FULL" -eq 1 ]; then
  ok "Codex skills refreshed as links → .agents/skills/ (single physical copy)"
else
  ok "Codex stays lean: only the devmode launcher is listed (echo full > .devmode/codex-skills for every skill)"
fi

# 2. agents (role agents) + the orchestrator
make_dirs "$P/.claude/agents" "$P/.agents" "$P/.codex/agents"
if [ "$WITH_SKILLS" -eq 1 ]; then
  for agent in "$DEVMODE_ROOT"/.agents/*.md; do
    [ -f "$agent" ] || continue
    refresh_file "$agent" "$P/.claude/agents/$(basename "$agent")" || true
    refresh_file "$agent" "$P/.agents/$(basename "$agent")" || true
  done
fi
refresh_file "$SCRIPT_DIR/agents/devmode-orchestrator.md" "$P/.claude/agents/devmode-orchestrator.md" || true
for adapter in "$DEVMODE_ROOT"/.codex/agents/*.toml; do
  [ -f "$adapter" ] || continue
  name="$(basename "$adapter" .toml)"
  install_adapter=0
  if [ "$name" = "devmode-orchestrator" ]; then
    install_adapter=1
  elif [ "$WITH_SKILLS" -eq 1 ] && [ -f "$P/.agents/$name.md" ] && \
       cmp -s "$DEVMODE_ROOT/.agents/$name.md" "$P/.agents/$name.md"; then
    install_adapter=1
  fi
  if [ "$install_adapter" -eq 1 ]; then
    refresh_file "$adapter" "$P/.codex/agents/$(basename "$adapter")" || true
  else
    warn "kept Codex adapter state for custom role agent: $name"
  fi
done
ok "agents + orchestrator + Codex agent adapters refreshed"

# 2b. Codex project guidance + config. Existing project-owned AGENTS.md stays the
# host; update adds or refreshes only the devmode adapter/pointer.
AGENTS_DST="$P/AGENTS.md"
if [ -e "$AGENTS_DST" ]; then
  if grep -q '^# AGENTS.md -- Codex compatibility for devmode$' "$AGENTS_DST" 2>/dev/null; then
    refresh_file "$TPL/AGENTS.md" "$AGENTS_DST" || true
    if [ -f "$P/AGENTS.devmode.md" ] && cmp -s "$P/AGENTS.devmode.md" "$TPL/AGENTS.md" && \
       write_allowed "$P/AGENTS.devmode.md"; then
      rm -f -- "$P/AGENTS.devmode.md"
    fi
    ok "devmode-owned AGENTS.md refreshed in place"
  else
    refresh_file "$TPL/AGENTS.md" "$P/AGENTS.devmode.md" || true
    if ! write_allowed "$AGENTS_DST"; then
      warn "no Codex pointer added: tell your AGENTS.md to read AGENTS.devmode.md by hand"
    elif append_agents_pointer "$AGENTS_DST"; then
      ok "kept AGENTS.md; appended one Codex pointer -> AGENTS.devmode.md"
    else
      ok "AGENTS.devmode.md refreshed; AGENTS.md pointer already present"
    fi
  fi
else
  refresh_file "$TPL/AGENTS.md" "$AGENTS_DST" && ok "AGENTS.md written for Codex"
fi
merge_codex_config "$TPL/codex.config.toml" "$P/.codex/config.toml"

# 3. the /devmode command
make_dirs "$P/.claude/commands"
refresh_file "$SCRIPT_DIR/commands/devmode.md" "$P/.claude/commands/devmode.md" || true
ok "/devmode command refreshed"

# 4. references
if ls "$DEVMODE_ROOT"/references/*.md >/dev/null 2>&1; then
  make_dirs "$P/.claude/devmode/references"
  for reference in "$DEVMODE_ROOT"/references/*.md; do
    refresh_file "$reference" "$P/.claude/devmode/references/$(basename "$reference")" || true
  done
  ok "references refreshed"
fi

# 5. .devmode scripts, NEVER the data (scorecard.json / gates.json)
make_dirs "$P/.devmode"
for script in scorecard.py dashboard.py goal_brief.py beads_doctor.py memory.py; do
  refresh_file "$DEVMODE_ROOT/scripts/$script" "$P/.devmode/$script" || true
done
ok "scorecard.py + dashboard.py + goal_brief.py + beads_doctor.py + memory.py refreshed (scorecard.json untouched)"
# Memory is project data: created when missing, never rewritten.
if [ -d "$P/conductor" ] && command -v python3 >/dev/null 2>&1 && write_allowed "$P/.beads/memories.jsonl"; then
  python3 "$DEVMODE_ROOT/scripts/memory.py" init --root "$P" >/dev/null && ok "memory → .beads/memories.jsonl present (never rewritten)"
fi

# 6. Hooks are opt-in. The preflight above detected and validated ownership
# before any write; a generic host hooks directory/config is not evidence.
# install --no-session-hook leaves .devmode/session-hook = off: it holds with the
# gates too, so neither the Claude nor the Codex SessionStart is (re)wired.
SESSION_OFF=0
SESSION_FLAG=""
if grep -qx off "$P/.devmode/session-hook" 2>/dev/null; then SESSION_OFF=1; SESSION_FLAG="--no-session"; fi
if [ "$CLAUDE_DEVMODE_HOOKS" -eq 1 ]; then
  CLAUDE_HOOK_FILES="guardrails test_guardrails verify_gate devmode_phase_gate"
  if [ "$SESSION_OFF" -eq 0 ]; then CLAUDE_HOOK_FILES="$CLAUDE_HOOK_FILES session_resume"; fi
  for h in $CLAUDE_HOOK_FILES; do
    refresh_file "$SCRIPT_DIR/hooks/$h.py" "$P/.claude/hooks/$h.py" || true
  done
  if [ "$SESSION_OFF" -eq 1 ]; then ok "hooks refreshed (session_resume off: --no-session-hook)"
  else ok "hooks refreshed (incl. session_resume)"; fi
  # Wire EVERY refreshed gate, not just the newest one. Refreshing a script
  # without wiring it is the worst possible state: the file is present and
  # current, so the gate looks installed, and never runs. A project set up
  # before devmode_phase_gate.py existed used to get the file and no wiring,
  # while the Codex side (below) wired all five of its events.
  if [ -f "$P/.claude/settings.json" ] && write_allowed "$P/.claude/settings.json"; then
    python3 "$WIRING" claude-gates "$P/.claude/settings.json" $SESSION_FLAG && ok "Claude gates wired in settings.json (PreToolUse guardrail, Stop verify+phase, SessionStart resume unless off)" || err "FAILED to wire Claude gates in settings.json: they will NOT run; fix it by hand"
  fi
fi

# 6a. The session memory hook is on by default: a project without the gates still
# gets SessionStart -> session_resume.py, so each session starts with its memory
# primed. Off when .devmode/session-hook says so (install --no-session-hook).
if [ "$CLAUDE_DEVMODE_HOOKS" -eq 0 ] && [ -d "$P/conductor" ] && command -v python3 >/dev/null 2>&1 && \
   ! grep -qx off "$P/.devmode/session-hook" 2>/dev/null; then
  if ! validate_json_file "$P/.claude/settings.json"; then
    warn "memory hook NOT wired: .claude/settings.json is invalid JSON (left as it is)"
  elif ! write_allowed "$P/.claude/settings.json" || ! write_allowed "$P/.claude/hooks/session_resume.py"; then
    warn "memory hook NOT wired: its files would be written outside the project"
  else
    mkdir -p "$P/.claude/hooks"
    if ! refresh_file "$SCRIPT_DIR/hooks/session_resume.py" "$P/.claude/hooks/session_resume.py"; then
      warn "memory hook NOT wired: .claude/hooks/session_resume.py is project-owned"
    else
    python3 "$WIRING" session-hook "$P/.claude/settings.json" && ok "SessionStart memory hook wired in settings.json" || err "FAILED to wire the memory hook in settings.json; fix it by hand"
    fi
  fi
elif [ "$CLAUDE_DEVMODE_HOOKS" -eq 0 ] && [ "$SESSION_OFF" -eq 1 ]; then
  # Off: an entry an older install left behind comes out (with the gates,
  # claude-gates --no-session above already did this).
  unwire_session_hook "$P/.claude/settings.json"
fi

# 6b. Migrate an opted-in Claude gate installation to Codex, or refresh an
# existing devmode Codex hook installation. Unrelated host hooks stay untouched.
if [ "$CLAUDE_DEVMODE_HOOKS" -eq 1 ] || [ "$CODEX_DEVMODE_HOOKS" -eq 1 ]; then
  make_dirs "$P/.codex/hooks"
  for h in codex_hooks test_codex_hooks; do
    refresh_file "$SCRIPT_DIR/hooks/$h.py" "$P/.codex/hooks/$h.py" || true
  done
  if write_allowed "$P/.codex/hooks.json"; then
    python3 "$WIRING" codex-hooks "$P/.codex/hooks.json" $SESSION_FLAG && ok "Codex hooks wired in .codex/hooks.json" || err "FAILED to wire Codex hooks"
  fi
  warn "Codex users must trust this project and review/trust hooks with /hooks before project hooks run."
fi

# 7. conductor adapter (devmode-owned): workflow.md + INTEGRATION.md + per-track templates
if [ -d "$P/conductor" ]; then
  refresh_file "$TPL/workflow.md" "$P/conductor/workflow.md" || true
  refresh_file "$SCRIPT_DIR/INTEGRATION.md" "$P/conductor/INTEGRATION.md" || true
  if [ -d "$P/conductor/.templates/track" ]; then
    for template in "$TPL"/track/*.md; do
      refresh_file "$template" "$P/conductor/.templates/track/$(basename "$template")" || true
    done
  fi
  ok "conductor workflow adapter + INTEGRATION.md + track templates refreshed"
fi

# 8. CLAUDE.devmode.md, ONLY if the project uses the pointer variant. NEVER write CLAUDE.md.
if [ -f "$P/CLAUDE.devmode.md" ]; then
  if refresh_file "$TPL/CLAUDE.md" "$P/CLAUDE.devmode.md"; then
    ok "CLAUDE.devmode.md (base declaration) refreshed: your CLAUDE.md left untouched"
  fi
else
  warn "no CLAUDE.devmode.md (your CLAUDE.md holds devmode inline): left untouched, as it should be"
fi

step "Done: devmode updated; project content untouched"
ok "Review with: git -C \"$P\" status  (only devmode-managed files should appear)"
