# shellcheck shell=bash
#
# Shared shell helpers for install.sh and update.sh.
#
# Sourced by both, so a check or a marker can never drift between them. The JSON
# and TOML edits live in wiring.py next to this file. The sourcing script calls
# set_target <project-root> before anything that needs DEVMODE_TARGET, and
# defines warn and err.

WIRING="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/wiring.py"

AGENTS_POINTER_MARKER='<!-- devmode: Codex base process;'

set_target() {
  DEVMODE_TARGET="$1"
  DEVMODE_TARGET_REAL="$(cd -P "$1" && pwd -P)"
  ESCAPE_WARNED=" "
  BACKUP_STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
  BACKUP_COUNT=0
}

# --- symlink containment -----------------------------------------------------
# A target repo can ship symlinks, and one may lead to user-level settings
# outside the project (~/.claude, ~/.codex). devmode never writes, replaces or
# removes anything through such a link. Links that stay inside the project are
# fine.

# link_stays_inside <link>: 0 when the link's real path is inside the project.
link_stays_inside() {
  local real
  if command -v python3 >/dev/null 2>&1; then
    python3 "$WIRING" inside "$DEVMODE_TARGET_REAL" "$1"
    return
  fi
  # Without python3 only a link to an existing folder can be resolved.
  [ -d "$1" ] || return 1
  real="$(cd -P "$1" 2>/dev/null && pwd -P)" || return 1
  case "$real/" in "$DEVMODE_TARGET_REAL"/*) return 0 ;; esac
  return 1
}

# escaping_link <path>: print the first link on the way from the project root
# to <path> (the path itself included) that leads outside the project. 0 when
# there is one, 1 when the path is safe to write.
escaping_link() {
  local rest cur part
  case "$1" in
    "$DEVMODE_TARGET"/*) rest="${1#"$DEVMODE_TARGET"/}" ;;
    *) printf '%s\n' "$1"; return 0 ;;
  esac
  cur="$DEVMODE_TARGET"
  while [ -n "$rest" ]; do
    part="${rest%%/*}"
    if [ "$part" = "$rest" ]; then rest=""; else rest="${rest#*/}"; fi
    [ -n "$part" ] || continue
    cur="$cur/$part"
    if [ -L "$cur" ]; then
      link_stays_inside "$cur" || { printf '%s\n' "$cur"; return 0; }
    elif [ ! -e "$cur" ]; then
      return 1
    fi
  done
  return 1
}

# write_allowed <path>: 0 when devmode may write, replace or remove <path>.
# Otherwise warn once per offending link and return 1: the caller skips.
write_allowed() {
  local link rel
  link="$(escaping_link "$1")" || return 0
  rel="${link#"$DEVMODE_TARGET"/}"
  case "$ESCAPE_WARNED" in *" $rel "*) return 1 ;; esac
  ESCAPE_WARNED="$ESCAPE_WARNED$rel "
  printf '%s!%s skip %s: a symlink to a place outside the project; devmode never writes through it (nothing under it was changed)\n' \
    $'\033[33m' $'\033[0m' "$rel"
  return 1
}

# make_dirs <dir>...: mkdir -p, but never inside a link that leads outside.
make_dirs() {
  local dir
  for dir in "$@"; do
    write_allowed "$dir" && mkdir -p "$dir"
  done
  return 0
}

# --- backups -----------------------------------------------------------------
# Whatever devmode is about to replace and the user changed (install --force,
# or an update over an edited managed skill or file) is moved aside first,
# under one UTC stamp per run, and each backup is printed. Backups live under
# .devmode/backups/<stamp>/, never next to the original. Each leading dot
# becomes `dot-` and the last part gains `.bak`
# (.claude/skills/tdd -> dot-claude/skills/tdd.bak, CLAUDE.md -> CLAUDE.md.bak),
# so no host discovers a backed-up skill, CLAUDE.md or AGENTS.md as live.

# back_up <path>: move <path> aside. When .devmode/backups leads outside the
# project, stop the whole run before anything is replaced.
back_up() {
  local path="$1" rel="${1#"$DEVMODE_TARGET"/}" n=1 name backup parent
  name="$(printf '%s' "$rel" | sed -e 's#^\.#dot-#' -e 's#/\.#/dot-#g').bak"
  backup="$DEVMODE_TARGET/.devmode/backups/$BACKUP_STAMP/$name"
  while [ -e "$backup" ] || [ -L "$backup" ]; do
    backup="$DEVMODE_TARGET/.devmode/backups/$BACKUP_STAMP/$name-$n"; n=$((n + 1))
  done
  parent="$(dirname "$backup")"
  if ! write_allowed "$parent"; then
    err "cannot keep a backup of $rel (.devmode/backups leads outside the project); stopping before replacing it"
    exit 1
  fi
  mkdir -p "$parent"
  mv -- "$path" "$backup"
  BACKUP_COUNT=$((BACKUP_COUNT + 1))
  warn "backed up $rel -> ${backup#"$DEVMODE_TARGET"/}"
}

# validate_json_file <path>: 0 when the file is absent or valid JSON.
validate_json_file() {
  python3 "$WIRING" validate-json "$1"
}

# unwire_session_hook <settings.json>: with the memory hook off, remove devmode's
# own SessionStart entry if an earlier run wired it. Every other hook stays; an
# absent file, invalid JSON or a file behind an outside link is left as it is.
unwire_session_hook() {
  [ -f "$1" ] || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  write_allowed "$1" || return 0
  python3 "$WIRING" session-hook "$1" --no-session ||
    printf '%s!%s the memory hook entry in %s was left as it is (fix the JSON, then re-run)\n' \
      $'\033[33m' $'\033[0m' "${1#"$DEVMODE_TARGET"/}"
  return 0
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
