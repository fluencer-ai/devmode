#!/usr/bin/env bash
#
# devmode × Conductor-Beads bootstrapper.
#
# Architecture: devmode is the BASE; Conductor is a LAYER on top; Beads is
# optional memory behind Conductor. The installer establishes the base first,
# then mounts the layer.
#
# What it sets up in a real project:
#   BASE (devmode):  CLAUDE.md (base declaration), AGENTS.md (Codex adapter),
#                    .claude/skills + agents, .agents/skills, .codex/agents,
#                    references, UBIQUITOUS_LANGUAGE.md
#   LAYER (conductor): conductor/ context + per-track templates + workflow adapter
#   MEMORY (beads):  optional `bd init`; .beads/memories.jsonl is always created
#                    (the orchestrator's durable memory, see .devmode/memory.py)
#
# Idempotent: existing files are left alone unless you pass --force, and even
# then nothing of yours is deleted: it is moved aside first (see --force).
#
# Usage:
#   ./install.sh <project-dir> [options]
#
# Options:
#   --no-skills          Don't copy devmode skills/agents/references (rely on a
#                        global devmode install). The base CLAUDE.md is still written.
#   --codex-full         Also link every devmode skill into .agents/skills/ for
#                        Codex. Default is lean: Codex lists only the devmode
#                        launcher, which reads each skill by path when a phase
#                        needs it (Codex lists every linked description per turn).
#   --with-conductor     Clone upstream Conductor-Beads and copy its slash commands
#                        + conductor/beads skills (skip if installed globally).
#   --with-guardrails    Install the deterministic gates (guardrails.py on
#                        PreToolUse, verify_gate.py + devmode_phase_gate.py on
#                        Stop) and wire them into .claude/settings.json and
#                        .codex/hooks.json (gates-as-code).
#   --no-session-hook    Don't wire the SessionStart memory hook. By default it is
#                        wired (Claude), so each session starts with the memory
#                        primed. Remembered across updates in .devmode/session-hook.
#   --beads              Run `bd init` (commits .beads/ to the repo).
#   --beads-stealth      Run `bd init --stealth` (.beads/ stays local/gitignored).
#   --force              Replace existing files written by this installer. Each
#                        file, folder or link whose content differs is first
#                        moved aside to .devmode/backups/<UTC timestamp>/ (renamed
#                        dot-<name>, <name>.bak so it never loads), and every
#                        backup path is printed. Review, then delete them.
#   -h, --help           Show this help.
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATES_DIR="$SCRIPT_DIR/templates"
DEVMODE_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
# shellcheck source=common.sh
. "$SCRIPT_DIR/common.sh"
CONDUCTOR_BEADS_REPO="${CONDUCTOR_BEADS_REPO:-https://github.com/NguyenSiTrung/Conductor-Beads.git}"

# --- pretty output -----------------------------------------------------------
c_blue=$'\033[34m'; c_green=$'\033[32m'; c_yellow=$'\033[33m'; c_red=$'\033[31m'; c_dim=$'\033[2m'; c_off=$'\033[0m'
info()  { printf "%s•%s %s\n" "$c_blue" "$c_off" "$*"; }
ok()    { printf "%s✓%s %s\n" "$c_green" "$c_off" "$*"; }
warn()  { printf "%s!%s %s\n" "$c_yellow" "$c_off" "$*"; }
err()   { printf "%s✗%s %s\n" "$c_red" "$c_off" "$*" >&2; }
step()  { printf "\n%s== %s ==%s\n" "$c_blue" "$*" "$c_off"; }

# Print the whole header block (everything above `set -euo pipefail`) rather than
# a fixed line range, so a newly documented option can never fall out of --help.
usage() { awk 'NR>1 && /^set -euo pipefail$/{exit} NR>1{sub(/^# ?/, ""); print}' "$0"; exit "${1:-0}"; }

# --- parse args --------------------------------------------------------------
PROJECT_DIR=""
WITH_SKILLS=1; CODEX_FULL=0; WITH_CONDUCTOR=0; BEADS=0; BEADS_STEALTH=0; FORCE=0; GUARDRAILS=0; NO_SESSION_HOOK=0
while [ $# -gt 0 ]; do
  case "$1" in
    --no-skills)      WITH_SKILLS=0 ;;
    --with-conductor) WITH_CONDUCTOR=1 ;;
    --codex-full)     CODEX_FULL=1 ;;
    --with-guardrails) GUARDRAILS=1 ;;
    --no-session-hook) NO_SESSION_HOOK=1 ;;
    --beads)        BEADS=1 ;;
    --beads-stealth)  BEADS_STEALTH=1 ;;
    --force)          FORCE=1 ;;
    -h|--help)        usage 0 ;;
    -*)               err "unknown option: $1"; usage 1 ;;
    *)                if [ -z "$PROJECT_DIR" ]; then PROJECT_DIR="$1"; else err "unexpected arg: $1"; usage 1; fi ;;
  esac
  shift
done

[ -n "$PROJECT_DIR" ] || { err "missing <project-dir>"; usage 1; }
mkdir -p "$PROJECT_DIR"
PROJECT_DIR="$(cd "$PROJECT_DIR" && pwd)"
set_target "$PROJECT_DIR"

info "devmode base:   $DEVMODE_ROOT"
info "project target: $PROJECT_DIR"
[ -d "$PROJECT_DIR/.git" ] || warn "target is not a git repo: Conductor commits locally; consider 'git init'."

# Preflight: every enforcing part of devmode is Python (all five hooks, the
# scorecard, the dashboard, the doctors). Without python3 they install but can
# never run, and the gates would be inert while the output claimed otherwise.
# Say it once, loudly, up front rather than emitting a warning nobody reads.
HAVE_PY3=0
if command -v python3 >/dev/null 2>&1; then
  HAVE_PY3=1
else
  err "python3 NOT FOUND: devmode's enforcement layer cannot run."
  err "  the hooks (guardrails / verify-gate / phase-gate / session-resume),"
  err "  the scorecard, the dashboard and the doctors are all Python."
  err "  Install python3, then re-run this installer (it is idempotent)."
  warn "Continuing: the markdown base (skills, agents, references) still works;"
  warn "the deterministic gates will NOT be wired."
fi

# --force never destroys user content silently: whatever it would replace is
# moved aside first, under one UTC stamp per run, and each backup is printed.
BACKUP_STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_COUNT=0
# Backups live under .devmode/backups/<stamp>/, never next to the original.
# Each leading dot becomes `dot-` and the last part gains `.bak`
# (.claude/skills/tdd -> dot-claude/skills/tdd.bak, CLAUDE.md -> CLAUDE.md.bak),
# so no host discovers a backed-up skill, CLAUDE.md or AGENTS.md as live.
back_up() {
  local path="$1" rel="${1#"$PROJECT_DIR"/}" n=1 name backup parent
  name="$(printf '%s' "$rel" | sed -e 's#^\.#dot-#' -e 's#/\.#/dot-#g').bak"
  backup="$PROJECT_DIR/.devmode/backups/$BACKUP_STAMP/$name"
  while [ -e "$backup" ] || [ -L "$backup" ]; do
    backup="$PROJECT_DIR/.devmode/backups/$BACKUP_STAMP/$name-$n"; n=$((n + 1))
  done
  parent="$(dirname "$backup")"
  if ! write_allowed "$parent"; then
    err "cannot keep a backup of $rel (.devmode/backups leads outside the project); stopping before replacing it"
    exit 1
  fi
  mkdir -p "$parent"
  mv -- "$path" "$backup"
  BACKUP_COUNT=$((BACKUP_COUNT + 1))
  warn "backed up ${path#"$PROJECT_DIR"/} -> ${backup#"$PROJECT_DIR"/}"
}

# helper: copy a file only if absent (or --force, after backing up what differs)
copy_template() {
  local src="$1" dst="$2"
  write_allowed "$dst" || return 0
  if [ -e "$dst" ] && [ "$FORCE" -eq 0 ]; then
    cmp -s "$src" "$dst" && mark_managed "${dst#"$PROJECT_DIR"/}"
    warn "skip (exists): ${dst#"$PROJECT_DIR"/}  ${c_dim}(use --force to replace; a backup is kept)${c_off}"
  else
    if [ "$FORCE" -eq 1 ] && { [ -L "$dst" ] || { [ -e "$dst" ] && ! cmp -s "$src" "$dst"; }; }; then
      back_up "$dst"
    fi
    mkdir -p "$(dirname "$dst")"
    cp "$src" "$dst"
    mark_managed "${dst#"$PROJECT_DIR"/}"
    ok "wrote ${dst#"$PROJECT_DIR"/}"
  fi
}

# Copy a directory as one owned unit while preserving a host directory unless
# --force was explicitly requested. Identical reruns stay quiet.
copy_tree() {
  local src="$1" dst="$2"
  write_allowed "$dst" || return 0
  if [ -e "$dst" ] || [ -L "$dst" ]; then
    if [ "$FORCE" -eq 0 ]; then
      if [ -d "$dst" ] && diff -qr "$src" "$dst" >/dev/null 2>&1; then
        mark_managed "${dst#"$PROJECT_DIR"/}/"
        return 0
      fi
      warn "skip (exists): ${dst#"$PROJECT_DIR"/}  ${c_dim}(use --force to replace; a backup is kept)${c_off}"
      return 0
    fi
    if [ -d "$dst" ] && [ ! -L "$dst" ] && diff -qr "$src" "$dst" >/dev/null 2>&1; then
      rm -rf -- "$dst"
    else
      back_up "$dst"
    fi
  fi
  mkdir -p "$(dirname "$dst")"
  cp -R "$src" "$dst"
  mark_managed "${dst#"$PROJECT_DIR"/}/"
}

# Claude Code and Codex discover repo skills from different roots. Keep one
# physical copy under .claude/skills and expose it to Codex with relative links.
link_codex_skill() {
  local skill_name="$1"
  local source="$PROJECT_DIR/.claude/skills/$skill_name"
  local destination="$PROJECT_DIR/.agents/skills/$skill_name"
  local target="../../.claude/skills/$skill_name"

  [ -d "$source" ] || return 0
  write_allowed "$destination" || return 0
  if [ -L "$destination" ]; then
    if [ "$(readlink "$destination")" = "$target" ]; then
      mark_managed "${destination#"$PROJECT_DIR"/}"
      return 0
    fi
    if [ "$FORCE" -eq 0 ]; then
      warn "skip (custom Codex skill link): ${destination#"$PROJECT_DIR"/}"
      return 0
    fi
    back_up "$destination"
  elif [ -e "$destination" ]; then
    if diff -qr "$source" "$destination" >/dev/null 2>&1; then
      rm -rf -- "$destination"
    elif [ "$FORCE" -eq 1 ]; then
      back_up "$destination"
    else
      warn "skip (custom Codex skill): ${destination#"$PROJECT_DIR"/}"
      return 0
    fi
  fi
  ln -s "$target" "$destination"
  mark_managed "${destination#"$PROJECT_DIR"/}"
}

# devmode keeps its ownership manifest and install state in .devmode/. If that
# folder (or the manifest) is a link that leads outside the project, refuse
# before anything is written rather than record state somewhere else.
if state_link="$(escaping_link "$PROJECT_DIR/.devmode/managed-files")"; then
  err "refusing to install: ${state_link#"$PROJECT_DIR"/} is a symlink to a place outside the project"
  err "  devmode never writes through such a link; replace it with a folder. No devmode files were written"
  exit 1
fi

# Invalid hook JSON must fail before the installer writes any project asset.
if [ "$GUARDRAILS" -eq 1 ] && [ "$HAVE_PY3" -eq 1 ]; then
  if ! validate_json_file "$PROJECT_DIR/.claude/settings.json" || \
     ! validate_json_file "$PROJECT_DIR/.codex/hooks.json"; then
    err "refusing to install: fix the invalid hook JSON above; no devmode files were written"
    exit 1
  fi
fi

if [ "$FORCE" -eq 0 ]; then
  if [ -e "$PROJECT_DIR/CLAUDE.md" ] && \
     ! grep -Eq '^# <Project>(:| [^ ]+) built on devmode$' "$PROJECT_DIR/CLAUDE.md" 2>/dev/null && \
     ! adapter_target_is_safe \
       "$PROJECT_DIR/CLAUDE.devmode.md" "$TEMPLATES_DIR/CLAUDE.md" \
       'This project uses **devmode as its base**'; then
    err "refusing to install: CLAUDE.devmode.md is project-owned and is not a devmode adapter"
    err "  move/rename that file or re-run with --force to replace it (a backup is kept); no devmode files were written"
    exit 1
  fi
  if [ -e "$PROJECT_DIR/AGENTS.md" ] && \
     ! grep -q '^# AGENTS.md -- Codex compatibility for devmode$' "$PROJECT_DIR/AGENTS.md" 2>/dev/null && \
     ! adapter_target_is_safe \
       "$PROJECT_DIR/AGENTS.devmode.md" "$TEMPLATES_DIR/AGENTS.md" \
       'This file is the Codex adapter for a devmode project.'; then
    err "refusing to install: AGENTS.devmode.md is project-owned and is not a devmode adapter"
    err "  move/rename that file or re-run with --force to replace it (a backup is kept); no devmode files were written"
    exit 1
  fi
fi

# Record exactly which paths this installer owns. This lets update.sh refresh
# devmode assets without guessing when a project already had a same-named skill,
# agent, script, or reference.
MANAGED_FILES="$PROJECT_DIR/.devmode/managed-files"
mkdir -p "$(dirname "$MANAGED_FILES")"
touch "$MANAGED_FILES"
mark_managed() {
  local rel="$1"
  grep -Fqx "$rel" "$MANAGED_FILES" 2>/dev/null || printf '%s\n' "$rel" >> "$MANAGED_FILES"
}
if write_allowed "$PROJECT_DIR/.devmode/install-profile"; then
  printf 'skills=%s\n' "$WITH_SKILLS" > "$PROJECT_DIR/.devmode/install-profile"
  mark_managed ".devmode/install-profile"
fi

# =============================================================================
# 1. BASE: devmode (the foundation: how we think, design, and test)
# =============================================================================
step "Establishing the devmode base"

# 1a. Project CLAUDE.md: declares devmode-as-base, Conductor-as-layer.
CLAUDE_DST="$PROJECT_DIR/CLAUDE.md"
if [ -e "$CLAUDE_DST" ] && [ "$FORCE" -eq 0 ]; then
  if grep -Eq '^# <Project>(:| [^ ]+) built on devmode$' "$CLAUDE_DST" 2>/dev/null; then
    ok "devmode-owned CLAUDE.md already installed"
  else
    copy_template "$TEMPLATES_DIR/CLAUDE.md" "$PROJECT_DIR/CLAUDE.devmode.md"
    # Non-destructive: leave the project's CLAUDE.md untouched except for one idempotent
    # pointer import. Composition over rewriting: your instructions stay the host.
    if grep -q "@CLAUDE.devmode.md" "$CLAUDE_DST" 2>/dev/null; then
      ok "project CLAUDE.md already imports @CLAUDE.devmode.md (left untouched)"
    elif ! write_allowed "$CLAUDE_DST"; then
      warn "no @CLAUDE.devmode.md pointer added: add it to your CLAUDE.md by hand"
    else
      printf '\n<!-- devmode: base process; project instructions above take precedence -->\n@CLAUDE.devmode.md\n' >> "$CLAUDE_DST"
      ok "kept your CLAUDE.md; appended one pointer line → @CLAUDE.devmode.md (non-destructive)"
    fi
  fi
else
  copy_template "$TEMPLATES_DIR/CLAUDE.md" "$CLAUDE_DST"
fi

# 1a2. Project AGENTS.md: Codex reads this natively. Keep any existing project
# AGENTS.md as the host and add only a small pointer to AGENTS.devmode.md.
AGENTS_DST="$PROJECT_DIR/AGENTS.md"
if [ -e "$AGENTS_DST" ] && [ "$FORCE" -eq 0 ]; then
  if grep -q '^# AGENTS.md -- Codex compatibility for devmode$' "$AGENTS_DST" 2>/dev/null; then
    ok "devmode-owned AGENTS.md already installed"
  else
    copy_template "$TEMPLATES_DIR/AGENTS.md" "$PROJECT_DIR/AGENTS.devmode.md"
    if ! write_allowed "$AGENTS_DST"; then
      warn "no Codex pointer added: tell your AGENTS.md to read AGENTS.devmode.md by hand"
    elif append_agents_pointer "$AGENTS_DST"; then
      ok "kept your AGENTS.md; appended one Codex pointer -> AGENTS.devmode.md (non-destructive)"
    else
      ok "project AGENTS.md already points at AGENTS.devmode.md (left untouched)"
    fi
  fi
else
  copy_template "$TEMPLATES_DIR/AGENTS.md" "$AGENTS_DST"
fi

# 1a3. Project-local Codex config. This intentionally avoids personal settings
# like model/provider/sandbox; existing user config is left alone unless --force
# (which moves it aside first).
copy_template "$TEMPLATES_DIR/codex.config.toml" "$PROJECT_DIR/.codex/config.toml"

# 1b. Ubiquitous language (a devmode artifact) lives at the repo root.
copy_template "$TEMPLATES_DIR/UBIQUITOUS_LANGUAGE.md" "$PROJECT_DIR/UBIQUITOUS_LANGUAGE.md"

# 1b2. devmode tooling the project runs itself: scorecard + dashboard (→ .devmode/)
mkdir -p "$PROJECT_DIR/.devmode"
for script in scorecard.py dashboard.py goal_brief.py beads_doctor.py memory.py; do
  copy_template "$DEVMODE_ROOT/scripts/$script" "$PROJECT_DIR/.devmode/$script"
done
ok "installed devmode tooling → .devmode/"
# The orchestrator's durable memory: append-only, always present with the layer.
# Created by the base's own script (never a same-named file the project already
# had), or by the shell when python3 is missing, owner-only either way.
if ! write_allowed "$PROJECT_DIR/.beads/memories.jsonl"; then
  warn "memory NOT created: .beads/memories.jsonl would be written outside the project"
elif [ "$HAVE_PY3" -eq 1 ]; then
  python3 "$DEVMODE_ROOT/scripts/memory.py" init --root "$PROJECT_DIR" >/dev/null
  ok "memory ready → .beads/memories.jsonl (global: ~/.devmode/memories.jsonl)"
else
  mkdir -p "$PROJECT_DIR/.beads"
  (umask 077; : >> "$PROJECT_DIR/.beads/memories.jsonl")
  ok "memory ready → .beads/memories.jsonl (global: ~/.devmode/memories.jsonl)"
fi
# Codex skill mode survives updates: lean unless --codex-full was ever chosen.
if [ "$CODEX_FULL" -eq 1 ]; then
  write_allowed "$PROJECT_DIR/.devmode/codex-skills" && printf 'full\n' > "$PROJECT_DIR/.devmode/codex-skills"
elif grep -qx full "$PROJECT_DIR/.devmode/codex-skills" 2>/dev/null; then
  CODEX_FULL=1
fi

# 1c. devmode skills + agents + references (the base process itself).
if [ "$WITH_SKILLS" -eq 1 ]; then
  make_dirs "$PROJECT_DIR/.claude/skills" "$PROJECT_DIR/.claude/agents" \
            "$PROJECT_DIR/.claude/devmode/references" "$PROJECT_DIR/.agents/skills" \
            "$PROJECT_DIR/.codex/agents"
  for skill_dir in "$DEVMODE_ROOT"/skills/*; do
    [ -d "$skill_dir" ] || continue
    copy_tree "$skill_dir" "$PROJECT_DIR/.claude/skills/$(basename "$skill_dir")"
    if [ "$CODEX_FULL" -eq 1 ]; then link_codex_skill "$(basename "$skill_dir")"; fi
  done
  ok "installed $(find "$DEVMODE_ROOT/skills" -name SKILL.md | wc -l | tr -d ' ') devmode skills → .claude/skills/"
  if [ "$CODEX_FULL" -eq 1 ]; then
    ok "linked base skills into .agents/skills/ (single physical copy)"
  else
    ok "Codex stays lean: only the devmode launcher is listed (pass --codex-full to link every skill)"
  fi
  # The agents are load-bearing (review panel + orchestrator). A silent copy
  # failure would leave a project that looks installed but can delegate nothing.
  for agent in "$DEVMODE_ROOT"/.agents/*.md; do
    [ -f "$agent" ] || continue
    copy_template "$agent" "$PROJECT_DIR/.claude/agents/$(basename "$agent")"
    copy_template "$agent" "$PROJECT_DIR/.agents/$(basename "$agent")"
  done
  ok "installed role agents without replacing host definitions"
  for adapter in "$DEVMODE_ROOT"/.codex/agents/*.toml; do
    [ -f "$adapter" ] || continue
    agent_name="$(basename "$adapter" .toml)"
    [ "$agent_name" = "devmode-orchestrator" ] && continue
    installed_source="$PROJECT_DIR/.agents/$agent_name.md"
    canonical_source="$DEVMODE_ROOT/.agents/$agent_name.md"
    if [ -f "$installed_source" ] && cmp -s "$canonical_source" "$installed_source"; then
      copy_template "$adapter" "$PROJECT_DIR/.codex/agents/$(basename "$adapter")"
    else
      warn "skip Codex adapter for custom role agent: .agents/$agent_name.md"
    fi
  done
  ok "installed Codex agent adapters → .codex/agents/"
  for reference in "$DEVMODE_ROOT"/references/*.md; do
    [ -f "$reference" ] || continue
    copy_template "$reference" "$PROJECT_DIR/.claude/devmode/references/$(basename "$reference")"
  done
  ok "installed references → .claude/devmode/references/"
else
  info "skipping base skill/role-agent copy (--no-skills): relying on a global devmode install"
fi

# =============================================================================
# 2. LAYER: Conductor (organizes & persists the devmode flow)
# =============================================================================
step "Mounting the Conductor layer"
make_dirs "$PROJECT_DIR/conductor/tracks" "$PROJECT_DIR/conductor/archive"
copy_template "$TEMPLATES_DIR/product.md"    "$PROJECT_DIR/conductor/product.md"
copy_template "$TEMPLATES_DIR/tech-stack.md" "$PROJECT_DIR/conductor/tech-stack.md"
copy_template "$TEMPLATES_DIR/workflow.md"   "$PROJECT_DIR/conductor/workflow.md"
copy_template "$TEMPLATES_DIR/tracks.md"     "$PROJECT_DIR/conductor/tracks.md"
copy_template "$TEMPLATES_DIR/patterns.md"   "$PROJECT_DIR/conductor/patterns.md"
copy_template "$TEMPLATES_DIR/beads.json"    "$PROJECT_DIR/conductor/beads.json"
# Per-track templates the agent copies on /conductor-newtrack
copy_template "$TEMPLATES_DIR/track/spec.md"      "$PROJECT_DIR/conductor/.templates/track/spec.md"
copy_template "$TEMPLATES_DIR/track/plan.md"      "$PROJECT_DIR/conductor/.templates/track/plan.md"
copy_template "$TEMPLATES_DIR/track/learnings.md" "$PROJECT_DIR/conductor/.templates/track/learnings.md"
copy_template "$TEMPLATES_DIR/track/decisions.md" "$PROJECT_DIR/conductor/.templates/track/decisions.md"
# The integration map, so the in-project agent knows how base + layer fit
copy_template "$SCRIPT_DIR/INTEGRATION.md"   "$PROJECT_DIR/conductor/INTEGRATION.md"

# The guided front door: /devmode command (incl. its `do` task-router mode) + the orchestrator agent
make_dirs "$PROJECT_DIR/.claude/agents" "$PROJECT_DIR/.claude/commands"
copy_template "$SCRIPT_DIR/agents/devmode-orchestrator.md" "$PROJECT_DIR/.claude/agents/devmode-orchestrator.md"
copy_template "$SCRIPT_DIR/commands/devmode.md"            "$PROJECT_DIR/.claude/commands/devmode.md"
copy_template "$DEVMODE_ROOT/.agents/skills/devmode/SKILL.md" \
              "$PROJECT_DIR/.agents/skills/devmode/SKILL.md"
copy_template "$DEVMODE_ROOT/.agents/skills/devmode/agents/openai.yaml" \
              "$PROJECT_DIR/.agents/skills/devmode/agents/openai.yaml"
copy_template "$DEVMODE_ROOT/.codex/agents/devmode-orchestrator.toml" \
              "$PROJECT_DIR/.codex/agents/devmode-orchestrator.toml"
ok "installed the shared /devmode launcher and Codex orchestrator adapter"

# 2b. Conductor-Beads commands/skills (optional: skip if global)
if [ "$WITH_CONDUCTOR" -eq 1 ]; then
  step "Fetching Conductor-Beads commands + skills"
  tmp="$(mktemp -d)"
  if git clone --depth 1 "$CONDUCTOR_BEADS_REPO" "$tmp/cb" >/dev/null 2>&1; then
    make_dirs "$PROJECT_DIR/.claude/commands" "$PROJECT_DIR/.claude/skills"
    for command in "$tmp/cb"/.claude/commands/*; do
      [ -f "$command" ] || continue
      [ "$(basename "$command")" = "devmode.md" ] && continue
      copy_template "$command" "$PROJECT_DIR/.claude/commands/$(basename "$command")"
    done
    for skill_name in conductor beads; do
      [ -d "$tmp/cb/.claude/skills/$skill_name" ] || continue
      copy_tree "$tmp/cb/.claude/skills/$skill_name" "$PROJECT_DIR/.claude/skills/$skill_name"
    done
    if [ "$CODEX_FULL" -eq 1 ]; then
      link_codex_skill "conductor"
      link_codex_skill "beads"
    fi
    ok "installed Conductor commands + conductor/beads skills without replacing host assets"
    warn "keep OUR conductor/workflow.md (the devmode-base adapter), not upstream's."
  else
    err "clone failed (offline?). Install Conductor-Beads manually, or use global skills."
  fi
  rm -rf "$tmp"
else
  info "skipping Conductor-Beads copy (use --with-conductor, or rely on global install)"
fi

# The session memory hook is on by default (step 2d). --no-session-hook is
# remembered in .devmode/session-hook so updates keep it off, and it holds on the
# --with-guardrails path too: the gates are opt-in, the opt-out is the person's.
SESSION_HOOK_STATUS=""
if [ "$NO_SESSION_HOOK" -eq 1 ] && write_allowed "$PROJECT_DIR/.devmode/session-hook"; then
  printf 'off\n' > "$PROJECT_DIR/.devmode/session-hook"
fi
SESSION_OFF=0
if grep -qx off "$PROJECT_DIR/.devmode/session-hook" 2>/dev/null; then SESSION_OFF=1; fi

# 2c. Guardrails: deterministic PreToolUse enforcement hook (optional)
if [ "$GUARDRAILS" -eq 1 ] && [ "$HAVE_PY3" -eq 0 ]; then
  step "Installing guardrails (gates-as-code)"
  err "--with-guardrails requested but python3 is missing: the hooks would be"
  err "  wired to an interpreter that isn't there, so every gate would be inert."
  err "  NOT wiring them. Install python3 and re-run to get the gates."
elif [ "$GUARDRAILS" -eq 1 ]; then
  step "Installing guardrails (gates-as-code)"
  if ! validate_json_file "$PROJECT_DIR/.claude/settings.json" || \
     ! validate_json_file "$PROJECT_DIR/.codex/hooks.json"; then
    err "refusing to wire hooks: fix the invalid JSON above; existing files were preserved"
    exit 1
  fi
  make_dirs "$PROJECT_DIR/.claude/hooks" "$PROJECT_DIR/.codex/hooks"
  copy_template "$SCRIPT_DIR/hooks/guardrails.py"      "$PROJECT_DIR/.claude/hooks/guardrails.py"
  copy_template "$SCRIPT_DIR/hooks/test_guardrails.py" "$PROJECT_DIR/.claude/hooks/test_guardrails.py"
  copy_template "$SCRIPT_DIR/hooks/verify_gate.py"     "$PROJECT_DIR/.claude/hooks/verify_gate.py"
  copy_template "$SCRIPT_DIR/hooks/devmode_phase_gate.py" "$PROJECT_DIR/.claude/hooks/devmode_phase_gate.py"
  if [ "$SESSION_OFF" -eq 0 ]; then
    copy_template "$SCRIPT_DIR/hooks/session_resume.py"  "$PROJECT_DIR/.claude/hooks/session_resume.py"
  fi
  copy_template "$SCRIPT_DIR/hooks/codex_hooks.py"     "$PROJECT_DIR/.codex/hooks/codex_hooks.py"
  # Ship the Codex gate's test too: a Claude user can self-verify their gate via
  # test_guardrails.py, and a Codex-only user must be able to do the same.
  copy_template "$SCRIPT_DIR/hooks/test_codex_hooks.py" "$PROJECT_DIR/.codex/hooks/test_codex_hooks.py"
  # Idempotently merge the PreToolUse guardrail + Stop verify/phase gates + the SessionStart warm-resume
  # (unless the memory hook is off) into settings.json
  WIRED=0
  SESSION_FLAG=""
  if [ "$SESSION_OFF" -eq 1 ]; then SESSION_FLAG="--no-session"; fi
  if write_allowed "$PROJECT_DIR/.claude/settings.json"; then
    python3 "$WIRING" claude-gates "$PROJECT_DIR/.claude/settings.json" $SESSION_FLAG && WIRED=1 || WIRED=0
  fi
  # Prove the wiring landed instead of announcing gates that may not exist.
  if [ "$WIRED" -eq 1 ] && python3 "$WIRING" check-claude-gates "$PROJECT_DIR/.claude/settings.json" $SESSION_FLAG
  then
    if [ "$SESSION_OFF" -eq 1 ]; then
      ok "wired + verified in .claude/settings.json: PreToolUse guardrail, Stop verify/phase gates (SessionStart memory hook off: --no-session-hook)"
      SESSION_HOOK_STATUS=" · memory hook: off"
    else
      ok "wired + verified in .claude/settings.json: PreToolUse guardrail, Stop verify/phase gates, SessionStart resume"
      SESSION_HOOK_STATUS=" · memory hook: on"
    fi
    warn "guardrails block: sudo, force-push, --no-verify, rm -rf /, writes to .env/.git/secrets; ask: reset --hard, scoped rm -rf, reading secrets."
    warn "verify-gate (Stop): blocks ending a turn after docker build, docker compose build/up/restart/down, a .env write or a .devmode/verify-gate.json pattern, without a fresh end-to-end check (override: write 'VERIFY-OK: <reason>')."
    warn "phase-gate (Stop): auto-refreshes devmode-dashboard.html from .devmode/scorecard.json, and blocks ending a full /devmode turn that did NOT delegate to the devmode-orchestrator agent (override: write 'DEVMODE-OK: <reason>')."
    if [ "$SESSION_OFF" -eq 0 ]; then
      warn "session-resume (SessionStart): injects a warm-resume hint (last phase, score, active track, next action) from .devmode/scorecard.json; read-only, fail-open."
    fi
  else
    SESSION_HOOK_STATUS=" · memory hook: NOT wired"
    err "settings.json wiring FAILED or is incomplete: the gates are NOT active."
    err "  Fix it by hand (.claude/settings.json) or re-run; do not assume the gates bite."
  fi

  CODEX_WIRED=0
  if write_allowed "$PROJECT_DIR/.codex/hooks.json"; then
    python3 "$WIRING" codex-hooks "$PROJECT_DIR/.codex/hooks.json" $SESSION_FLAG && CODEX_WIRED=1 || CODEX_WIRED=0
  fi
  if [ "$CODEX_WIRED" -eq 1 ]; then
    if [ "$SESSION_OFF" -eq 1 ]; then
      ok "wired Codex hooks in .codex/hooks.json: guardrails, verify/phase gates (SessionStart resume off)"
    else
      ok "wired Codex hooks in .codex/hooks.json: guardrails, verify/phase gates, SessionStart resume"
    fi
    warn "Codex users must trust this project and review/trust hooks with /hooks before project hooks run."
  else
    err "Codex hooks wiring FAILED: .codex/hooks.json is not active."
  fi
else
  info "skipping guardrails (use --with-guardrails to enable deterministic enforcement)"
fi

# 2d. Session memory hook: on by default, so every Claude session starts with the
# memory primed, /devmode or not. Read-only and fail-open; the gates stay opt-in.
# (The --no-session-hook marker was written before step 2c.)
if [ "$GUARDRAILS" -eq 0 ]; then
  step "Wiring the session memory hook"
  if grep -qx off "$PROJECT_DIR/.devmode/session-hook" 2>/dev/null; then
    # A re-run with --no-session-hook takes out the entry an earlier run wired
    # (only devmode's own, matched by its exact command).
    unwire_session_hook "$PROJECT_DIR/.claude/settings.json"
    info "session memory hook off (--no-session-hook); run: python3 .devmode/memory.py prime"
    SESSION_HOOK_STATUS=" · memory hook: off"
  elif [ "$HAVE_PY3" -eq 0 ]; then
    warn "memory hook NOT wired: python3 is missing"
    SESSION_HOOK_STATUS=" · memory hook: NOT wired"
  elif ! validate_json_file "$PROJECT_DIR/.claude/settings.json"; then
    warn "memory hook NOT wired: fix the invalid JSON above (the file was left as it is)"
    SESSION_HOOK_STATUS=" · memory hook: NOT wired"
  elif ! write_allowed "$PROJECT_DIR/.claude/settings.json" || \
       ! write_allowed "$PROJECT_DIR/.claude/hooks/session_resume.py"; then
    warn "memory hook NOT wired: its files would be written outside the project"
    SESSION_HOOK_STATUS=" · memory hook: NOT wired"
  else
    mkdir -p "$PROJECT_DIR/.claude/hooks"
    copy_template "$SCRIPT_DIR/hooks/session_resume.py" "$PROJECT_DIR/.claude/hooks/session_resume.py"
    if ! grep -q '^"""devmode session-resume:' "$PROJECT_DIR/.claude/hooks/session_resume.py"; then
      warn "memory hook NOT wired: .claude/hooks/session_resume.py is not devmode's (left as it is)"
      SESSION_HOOK_STATUS=" · memory hook: NOT wired"
    elif python3 "$WIRING" session-hook "$PROJECT_DIR/.claude/settings.json"; then
      ok "wired SessionStart memory hook in .claude/settings.json (primes .beads/memories.jsonl each session)"
      SESSION_HOOK_STATUS=" · memory hook: on"
    else
      err "memory hook NOT wired: settings.json merge failed; fix it by hand"
      SESSION_HOOK_STATUS=" · memory hook: NOT wired"
    fi
  fi
fi

# =============================================================================
# 3. MEMORY: Beads (optional)
# =============================================================================
if [ "$BEADS" -eq 1 ] || [ "$BEADS_STEALTH" -eq 1 ]; then
  step "Initializing Beads (memory layer)"
  if command -v bd >/dev/null 2>&1; then
    ( cd "$PROJECT_DIR"
      if [ "$BEADS_STEALTH" -eq 1 ]; then bd init --stealth; else bd init; fi
    ) && ok "Beads initialized" || warn "bd init returned non-zero: check Dolt server (bd dolt start) on v0.56+"
  else
    err "'bd' not found on PATH: the memory layer will NOT work."
    err "Install:  brew install beads   (or: npm i -g @beads/bd), then: bd init --stealth"
  fi

  # Prove it, don't assume it. A silent Beads failure is the expensive one: the
  # install still "succeeds", beads.json keeps claiming enabled:true, and the
  # session falls back to the agent's own context: discovered only much later,
  # when a handoff that was supposed to be durable turns out never to exist.
  if command -v python3 >/dev/null 2>&1 && [ -f "$PROJECT_DIR/.devmode/beads_doctor.py" ]; then
    if python3 "$PROJECT_DIR/.devmode/beads_doctor.py" "$PROJECT_DIR"; then
      BEADS_LIVE=1
    else
      BEADS_LIVE=0
      # Make the state on disk honest, so nothing downstream trusts a dead layer.
      if write_allowed "$PROJECT_DIR/conductor/beads.json"; then
        python3 "$WIRING" beads-off "$PROJECT_DIR/conductor/beads.json" || true
      fi
      warn "Continuing WITHOUT durable memory. Re-run the doctor after installing bd:"
      warn "  python3 .devmode/beads_doctor.py ."
    fi
  fi
else
  info "skipping bd init (use --beads or --beads-stealth; or run it later)"
  info "memory check on demand:  python3 .devmode/beads_doctor.py ."
fi

# =============================================================================
# 4. VISUALIZATION: native dashboard (no server, no registration)
# =============================================================================
step "Generating the dashboard"
if command -v python3 >/dev/null 2>&1 && write_allowed "$PROJECT_DIR/devmode-dashboard.html"; then
  ( cd "$PROJECT_DIR" && python3 .devmode/dashboard.py . >/dev/null 2>&1 ) \
    && ok "wrote devmode-dashboard.html (open it; no server/registration needed)" \
    || info "dashboard will generate on first scorecard run"
fi

# --- done --------------------------------------------------------------------
# Report reality, not intent: these strings come from what the run actually did.
BEADS_STATUS=" · memory: not requested"
if [ "${BEADS:-0}" -eq 1 ] || [ "${BEADS_STEALTH:-0}" -eq 1 ]; then
  if [ "${BEADS_LIVE:-0}" -eq 1 ]; then BEADS_STATUS=" · memory: LIVE (bd)"
  else BEADS_STATUS=" · memory: NOT LIVE (see the doctor above)"; fi
fi
GATES_STATUS="· gates: not requested"
if [ "$GUARDRAILS" -eq 1 ]; then
  if [ "${WIRED:-0}" -eq 1 ]; then GATES_STATUS="· gates: wired + verified"
  else GATES_STATUS="· gates: NOT ACTIVE (wiring failed)"; fi
fi

# The Codex surface list must describe THIS run, not the full feature set: with
# --no-skills there are no skill links or role-agent adapters, and without
# --with-guardrails there is no .codex/hooks.json.
CODEX_SUMMARY="  - AGENTS.md / AGENTS.devmode.md for project guidance
  - .agents/skills/devmode/ for the guided /devmode entrypoint
  - .codex/agents/devmode-orchestrator.toml for guided delegation"
if grep -q '^hooks = true' "$PROJECT_DIR/.codex/config.toml" 2>/dev/null && \
   grep -q '^multi_agent = true' "$PROJECT_DIR/.codex/config.toml" 2>/dev/null; then
  CODEX_SUMMARY="$CODEX_SUMMARY
  - .codex/config.toml enabling hooks + custom agents for this project"
elif [ -f "$PROJECT_DIR/.codex/config.toml" ]; then
  CODEX_SUMMARY="$CODEX_SUMMARY
  - .codex/config.toml was left as-is (check features.hooks + features.multi_agent)"
fi
if [ "$WITH_SKILLS" -eq 1 ] && [ "$CODEX_FULL" -eq 1 ]; then
  CODEX_SUMMARY="$CODEX_SUMMARY
  - every base skill linked in .agents/skills/ (--codex-full) + role-agent adapters in .codex/agents/"
elif [ "$WITH_SKILLS" -eq 1 ]; then
  CODEX_SUMMARY="$CODEX_SUMMARY
  - role-agent adapters in .codex/agents/ (skills stay unlisted: the launcher reads .claude/skills/ by path)"
else
  CODEX_SUMMARY="$CODEX_SUMMARY
  - skill links and role-agent adapters skipped (--no-skills: global install expected)"
fi
if [ "$GUARDRAILS" -eq 0 ]; then
  CODEX_SUMMARY="$CODEX_SUMMARY
  - .codex/hooks.json NOT wired (re-run with --with-guardrails to enable)"
elif [ "${CODEX_WIRED:-0}" -eq 1 ]; then
  CODEX_SUMMARY="$CODEX_SUMMARY
  - .codex/hooks.json wired (trust the project + /hooks before it runs)"
else
  CODEX_SUMMARY="$CODEX_SUMMARY
  - .codex/hooks.json NOT wired (the wiring FAILED above: fix it by hand)"
fi

step "Done: next steps"
if [ "$BACKUP_COUNT" -gt 0 ]; then
  warn "--force moved $BACKUP_COUNT of your file(s) aside to .devmode/backups/$BACKUP_STAMP/ (listed above)."
  warn "  Review them, then delete that folder when you no longer need it."
fi
cat <<EOF
BASE established (devmode) · LAYER mounted (Conductor)${BEADS_STATUS}${SESSION_HOOK_STATUS} ${GATES_STATUS}

Codex compatibility (what THIS run installed):
${CODEX_SUMMARY}

${c_green}Easiest path, guided mode:${c_off}
  Claude Code:  ${c_green}/devmode "<what you want to build>"${c_off}
  Codex Desktop:${c_green} /devmode "<what you want to build>"${c_off}  (verified surface)
  Codex CLI/IDE: /skills → select devmode
  The orchestrator drives every phase and pauses only at your decision gates.

Manual path (if you prefer to drive):
1. Fill in:  conductor/product.md, conductor/tech-stack.md, UBIQUITOUS_LANGUAGE.md
2. Align:    run the ${c_green}grill-me${c_off} skill to reach a shared design concept
3. Plan:     /conductor-newtrack "<feature>"  → spec.md (write-prd rigor) + plan.md
4. Build:    /conductor-implement             → TDD loop per conductor/workflow.md
5. Review:   code-review panel → verification-before-completion before "done"

CLAUDE.md declares the base↔layer hierarchy. conductor/INTEGRATION.md has the map.
EOF
