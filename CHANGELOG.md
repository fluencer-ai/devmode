# Changelog

## Unreleased

- **Guardrails R09:** running a project's `build.sh` now asks first, because it
  may replace an installed app. It counts by any path and however it starts:
  `./build.sh`, `bash build.sh`, `sh ./build.sh`, `source build.sh`,
  `timeout 600 ./build.sh`, `bash -c "cd app && ./build.sh"`. Naming the file
  (`cat build.sh`, `git add build.sh`, `bash -n build.sh`) does not ask, and no
  other script is included. On Codex the ask is a deny that you lift with
  `DEVMODE-GUARDRAIL-OK <id>`. Not seen: `ssh host ./build.sh` with or without
  quotes (`ssh host "cd app && ./build.sh"` is), a heredoc body, and a line that
  follows a trailing `# comment`.

## 2.1.0 (2026-12-23): memory on by default, stricter gates

Every session starts with what the project remembers, install and update stop
overwriting your files, and the guard sees more real risks with fewer false
alarms. Newest change first.

**What you will notice after `update.sh`:**

- The memory hook is on for Claude Code. Keep it off with
  `install.sh --no-session-hook`.
- With the guardrails on, more commands ask or are refused: reading a secret file
  from a script or with `source`, editing the guard's own files, and `sudo` or a
  force push in more spellings (`/usr/bin/sudo`, `git push -uf`).
- On Codex, approving a denied action now takes the short id it shows:
  `DEVMODE-GUARDRAIL-OK <id>`.
- A skill you edited, or one that changed in this release, leaves a copy in
  `.devmode/backups/`.

### Memory and secret reads (2026-12-23)

- **Memory at session start:** every decision, correction and preference is now
  shown whole. Before, a session saw 8 lines (5 entries, clipped at 160
  characters) with no notice of the rest. Facts take the lines the rules leave
  free, and the last line counts the ones left out. Claude Code accepts 10,000
  characters from a hook and Codex about 2,500 tokens, so past that
  the newest rules stay whole and the second line says how many are missing and
  tells the agent to run `memory.py prime`, which has no size limit.
  `memory.py prime` takes `--max-chars`.
- **R06 asks on a read of a secret file, not on a mention.** In Python and
  JavaScript text (a heredoc or `-c`/`-e`) a secret path that is printed, written
  as data, compared or checked for existence no longer asks; passed to any other
  call, or stored next to an indirect read (`open(p)`), it does. Text saved to a
  file (`cat > run.sh <<EOF`) is data. Newly asked: `source .env`, `. ./.env`,
  `python3 -c "open('.env')"`, `node -e`, `ruby -e`, commands fed to a shell by a
  heredoc (`ssh host 'bash -s' <<EOF`), and files named `chave-*` or `token-*`
  (reads only: writing them, by a tool or by the shell, neither asks nor is
  refused).

### Update and gates (2026-12-17)

- **Faster Stop gates:** `verify_gate.py` and `devmode_phase_gate.py` read the
  transcript as a stream and keep how far they got in
  `~/.devmode/cache/gates/` (folder 0700, files 0600, refused if it is a link or
  not private). A later stop reads only the new bytes: on a 210 MB transcript a
  stop went from about 16 s of CPU to 0.2 s. The saved state is checked
  against the gate file, the project patterns, the transcript's identity and
  checksums of its start and end; any doubt means a full reread. Decisions are
  unchanged (0 differences over 400 generated transcripts per gate). The
  first stop on a transcript still reads it whole.
- **Gate state is wiring:** a write to `~/.devmode/cache/gates/` (or
  `$DEVMODE_HOME/cache/gates/` when that is set) asks (R08),
  as a forged state could make a gate skip an action.
- **Session hook off (B9):** re-running `install.sh --no-session-hook` (and
  `update.sh` on a project with the hook off) removes devmode's own
  SessionStart entry from `.claude/settings.json`, and from
  `.codex/hooks.json`; other hooks, even in the same group, stay.
- **Update backups (U1):** `update.sh` keeps a copy of a managed skill or file
  that differs from what devmode would write before replacing it (and of a
  managed skill v2 retired, before removing it), in
  `.devmode/backups/<stamp>/`, the same scheme as `install.sh --force`.
  Without a record of what was installed, a copy that is only one version
  behind also differs, so each release that changes a skill leaves a backup
  of it.
- **Codex config is yours once the marker is gone (U2):** deleting the
  `devmode-managed` line from `.codex/config.toml` gives the file to you for
  good; update drops it from `.devmode/managed-files` and only adds missing
  keys. A marker-less older template is adopted only in a project that had no
  `.devmode/managed-files` yet.

### Guard policy (2026-12-16)

- **Guardrail spellings (S3):** `sudo` is refused by its basename where it
  runs (`/usr/bin/sudo`, `"sudo"`, behind `env`, after a runner such as
  `nice -n 5`, `stdbuf` or `flock`, after `find -exec`); named as an operand (`file /usr/bin/sudo`) it is allowed. A
  force push is refused in any spelling (`-uf`, `-fu`, `--force-with-lease`,
  `+refspec`, extra spaces or tabs, `git -C dir push`). The Codex fallback
  reads the same spellings and judges only the `git push` command, so
  `git push && tar -xzf a.tgz` is not a force push; inside a quoted
  `bash -c "git push -f; ..."` it still is.
- **Deny before ask:** a root delete is denied even when an earlier part of
  the same command only asks (`git reset --hard; rm -rf /` was ask).
- **The guard's own wiring (S9):** a Write or Edit, or a shell write (`>`,
  `>>`, `tee`, `sed -i`, `cp`, `mv`, `ln`, `rm`, `dd of=`), to
  `.claude/settings*.json`, `.claude/hooks/`, `.codex/hooks/`,
  `.codex/config.toml`, `.codex/hooks.json` or a gate script now asks (R08),
  also after a `cd` or through a `$VAR` set in the same command. An unknown
  `cd "$X/.claude"` keeps its visible suffix.
  A redirection or `tee` into a secret path is denied, as a Write is; other
  shell writes onto a secret or into `~/.ssh` ask. Writes from inside an
  interpreter (`python -c`, `perl -i`) are not read.
- **Codex approvals (S7):** the deny shows a short action id, and only
  `DEVMODE-GUARDRAIL-OK <id>` in the user's own message approves: that one
  action, once. The last 8 denied actions stay approvable; a bare token, or
  the token in a command, approves nothing. Touching the approval state
  folder asks too (same user: a seat belt, not a hard boundary).
- **Guardrail parsing:** the `< file` secret scan is linear on long runs of
  `<`; `$'\cX'` is read as bash and as zsh read it, and a NUL ends the word.
  A `$VAR` value past PATH_MAX stays as written, so `a=$a$a` repeated
  cannot stall the hook past its timeout.

### Scripts (2026-12-16)

- **Goal brief:** `goal_brief.py scaffold` refuses an empty or whitespace-only
  spec: it exits 2 with one line on stderr and writes nothing, instead of a
  generic brief.
- **Hidden flag:** the audit and setup read `disable-model-invocation` the
  same way (`true` in any case, quoted or not); setup used to accept only a
  bare lowercase `true`.
- **One frontmatter reader:** `audit_skills.py`, `build_skill_index.py` and
  `devmode_setup.py` read a skill's description through
  `scripts/skill_frontmatter.py`. A quoted value is unwrapped only when it is
  well formed, a `>`/`|` header is dropped with its indicators, `|` inside the
  text stays, and a `---` inside a line no longer ends the frontmatter. An
  empty quoted or empty block description is now reported as missing. The
  skill index is unchanged.

### Install and update (2026-12-16)

- **`install.sh --force`** no longer destroys your files: each file, folder or
  link it replaces is first moved to `.devmode/backups/<UTC timestamp>/`, renamed
  (`dot-claude/skills/tdd.bak`) so no host loads it as live, and
  every backup path is printed. Files that already match are left alone.
- **Codex config:** `update.sh` no longer claims a `.codex/config.toml` that
  holds a key of your own; it adds the missing devmode keys and leaves the file
  yours on this and every later update. Only a file with nothing but devmode's
  keys, all at the template's values (an older template), is adopted.
- **Symlinks:** install and update never write through a link that leads
  outside the project; that path is skipped with a warning. A `.devmode/`
  linked outside stops the run before anything is written.
- **`.codex/config.toml`:** update checks the file with `tomllib` before and
  after the merge. Inline tables, dotted keys, invalid TOML or a Python older
  than 3.11 leave the file untouched with a warning of what to add by hand, and
  the file is not marked managed.
- **Internals:** `install.sh` and `update.sh` share one `wiring.py` and
  `common.sh` instead of repeating inline Python.

### Audit fixes (2026-12-16)

- **Verify gate:** `VERIFY-OK` covers only the risky action before it, and only
  in the agent's own text; a project pattern with an inline flag like `(?i)` no
  longer crashes the gate; blank project patterns are ignored. A test pins the
  Codex adapter's patterns to `verify_gate.py`'s.
- **Phase gate:** the dashboard refresh runs only for a project under the
  session's cwd or `CLAUDE_PROJECT_DIR`, and only when that root is a project
  itself (`.git` or `.devmode`, never `/` or home), never a `dashboard.py` from
  a folder the agent merely read.
- **Stop and SessionStart hooks:** JSON that is not an object, or odd
  transcript lines, never crash them; a bad scorecard no longer hides the
  memory lines.
- **Scorecard and dashboard:** an invalid entry is refused before saving and an
  unreadable history is never overwritten; the overall score averages the
  criteria present; the HTML is written atomically; `dashboard.py` takes
  `-o/--output`.
- **Memory:** a damaged line hides only itself; the secret filter also refuses
  `DB_PASSWORD=`, `*_API_KEY=`, passwords in URLs, Stripe and Google keys and
  JWTs.
- **Setup and audit:** `--uninstall` works through a linked repo path;
  `build_skill_index.py --help` no longer rewrites the index; the audit skips
  scratch by its place in the repo, not by a word in the absolute path.
- **Guardrail:** heredocs are scanned in linear time; a quoted or escaped `#`
  no longer hides the rest of an `rm`; `$'rm'` is read as `rm`.
- **Codex hooks:** the gate state lives in a private per-user folder and never
  follows a symlink; the warm resume prints the same lines as on Claude.
- **Goal brief:** pinned by tests; an unreadable or non-UTF-8 file exits 2.
- **Docs:** the gate wording matches what it watches, and the README, manuals,
  AGENTS.md and the integration README list the files and scripts that exist.

### Codex guardrail fallback (2026-12-15)

- When no `guardrails.py` loads, the Codex adapter's fallback rule R05 now reads
  split and long flags (`rm -r -f`, `rm -f -r`, `rm --recursive --force`), as the
  real rules have done since the 2026-11-23 audit. It also sees `\rm`, a quoted
  `"rm"`, upper case, and a delete inside quotes or a subshell, and it refuses a
  root target in any spelling (`$HOME/`, `~/.`, `"/"`).
- The adapter also loads a `guardrails.py` that sits next to it. Installs keep
  the two apart, so this matters only when the adapter runs from
  `integrations/conductor-beads/hooks/` (its tests).

### Verify gate: project patterns (2026-12-12)

- The verify gate (`verify_gate.py` and the Codex adapter `codex_hooks.py`) reads
  optional **`.devmode/verify-gate.json`** from the project root:
  `{"risky": [regex, ...], "verify": [regex, ...]}`, added to the built-in
  lists. A project's own build or deploy script (say `./build.sh`) can now block
  the end of a turn until a check runs after it. The installer never writes the
  file; an unreadable file or an invalid regex is skipped.
- The built-in lists drop two project-specific commands; a project that needs
  them lists them in its own `verify-gate.json`.

### Memory on by default (2026-11-26)

- The installer wires the **SessionStart memory hook** (`session_resume.py`)
  into `.claude/settings.json` on every install, not only with
  `--with-guardrails`, so each Claude session starts with
  `.beads/memories.jsonl` primed. Only that hook: the guardrail, verify and
  phase gates stay opt-in. `update.sh` backfills it in projects installed
  earlier, keeps any other hook the project has, and never touches an invalid
  or project-owned file (it warns instead).
- New flag **`--no-session-hook`** to opt out, remembered in
  `.devmode/session-hook` across updates. It holds with `--with-guardrails`
  too: install and update then wire the gates but no SessionStart, on Claude
  and on Codex, and the install summary says `memory hook: off`.
- The project `CLAUDE.md` and `AGENTS.md` templates gain a **Memory** section:
  prime at the start, record preferences, decisions and corrections as they
  come up, and before closing a conversation that settled something, record one
  `fact` line on what was agreed and what comes next. The orchestrator and the
  `/devmode` command carry the same end-of-run rule.

### Absorbed: pstack (Lauren Tan)

Ideas from the pstack plugin and the *Turning slop into gold* talk, rewritten
in devmode's words (MIT; credit in `ATTRIBUTION.md`):

- `feedback-loops`: the **trust pyramid** (code and API design, then
  deterministic checks, then verification, prose last) and a fifth loop that
  searches the input space. New siblings: `encode-corrections.md` (a mistake
  seen twice becomes a check at the highest level that works, proven against a
  real past instance, with a rule table and expiring exceptions) and
  `verification-skill.md` (give the project its own verify skill, a small
  control CLI and a feature map; proof artifacts are the review).
- `tdd`: new `formal-verification.md` (pick the target, let the question pick
  the tool: model checker, proof, property tests, fuzzing; make sure the check
  can fail; statecharts in the reader's words, with bug paths replayed against
  the real code). `testing-principles.md` gains the two imagined edits.
- `impact-analysis`: find the one fact the change is safe because of, and the
  five-step "how sure are you" ladder.
- `systematic-debugging`: ask whether the triggering state should exist; propose
  a cheap always-on signal.
- `documentation`: a default of almost no comments, with an explicit keep-list
  (a test's acceptance-criterion tag is on it).
- `improve-codebase-architecture`: the codebase is a garden (delete the old
  way; one supported way), directory boundaries enforced by an import lint.
- `minimal-code` (subtract before you add, inside the code the change
  touches), `subagent-driven-development`
  (build the lever before the fleet), `verification-before-completion` and
  `code-review` (proof artifacts, written once in
  `verification-before-completion`; suspect the observation before the
  system).

### Fixes

- The em dash audit skips files git ignores (a stale local
  `devmode-dashboard.html` failed it in the base checkout) and also catches the
  HTML entity spellings of an em dash.
- The generated dashboard no longer writes an em dash (flat trend, empty
  timeline, gates card).

## 2.0.0 (2026-11-20): lean by default

devmode v2 goes global without taxing every message. The process is unchanged;
what changed is how much of it the model has to carry on every turn.

### Cost per turn (descriptions the host lists every message)

| Host | v1 | v2 lean | How v2 gets there |
|---|---|---|---|
| Claude Code | ~6,200 tokens (43 skills + command + orchestrator) | ~110 tokens | leaves hidden; only `/devmode` and `devmode-orchestrator` listed |
| Codex | ~6,000 tokens (43 skill links + launcher) | ~105 tokens | only the `devmode` launcher and the `devmode-orchestrator` agent listed |
| Antigravity / Cursor | (not supported) | ~50 tokens | only the router skill listed |

Measured with `./setup --report` against a scratch HOME (4 chars ≈ 1 token).

### Added

- **`./setup`** (`scripts/devmode_setup.py`): global install for Claude Code,
  Codex, Antigravity, and Cursor. Creates `~/.devmode/` (links to the repo,
  skills, agents, references), links devmode into each host's user folders,
  and remembers the mode per host. Lean by default; `--full` adds the role
  agents (Claude) or every skill (other hosts). `--dry-run`, `--check`,
  `--report`, `--uninstall`. It only creates links into the repo and never
  overwrites a file or a foreign link.
- **Memory** (`scripts/memory.py`): what the orchestrator learns about the
  person and the project, in append-only JSONL. Project memory in
  `.beads/memories.jsonl` (created by the installer, mirrored to
  `bd remember` when Beads is live); global memory in
  `~/.devmode/memories.jsonl`. `forget` writes a tombstone and `--supersedes`
  replaces an entry, so history is kept. Secret-looking text is refused. The
  SessionStart hook (Claude and Codex) primes at most 8 lines (headers included) once per session, and only runs
  devmode's own `memory.py`.
- **Skill index** (`references/skill-index.md`, built by
  `scripts/build_skill_index.py`): the one-page map the orchestrator consults
  before reading a skill by path. The audit fails when it is stale.
- Installer flag **`--codex-full`**: link every skill into `.agents/skills`
  for Codex (kept across updates in `.devmode/codex-skills`).
- Orchestrator rules for **token economy**: brief subagents with pointers and a
  done-criterion, ask for conclusions only, use a cheaper model for read-only
  lanes, keep gates short, never inject text into every message.

### Changed

- **43 → 32 skills, no rule dropped.** Eleven overlapping skills were fused
  into sibling files of the skill that owns the case:

  | v1 skill | now |
  |---|---|
  | `architecture-boundaries` | `functional-core-imperative-shell/system-boundaries.md` |
  | `divergent-ideation` | `design-critique/divergent-ideation.md` |
  | `testing-principles` | `tdd/testing-principles.md` |
  | `confidence-check` | `verification-before-completion/confidence-check.md` |
  | `browser-testing` | `feedback-loops/browser-testing.md` |
  | `delegate-to-cli` | `subagent-driven-development/external-cli.md` |
  | `ux-design` | `frontend-ui-engineering/ux-design.md` |
  | `accessibility` | `frontend-ui-engineering/accessibility.md` |
  | `ci-cd-automation` | `shipping/ci-cd.md` |
  | `doc-contracts` | `documentation/doc-contracts.md` |
  | `source-of-truth` | `context-engineering/source-of-truth.md` |

- Every leaf skill has `disable-model-invocation: true` and a description of
  at most 300 characters (both enforced by the audit). You can still run any
  skill as `/<name>`.
- Skills absorbed newer upstream material (grilling, domain modeling, deep
  modules and design-it-twice, diagnosis loop, review smells, handoff and
  phase boundaries, writing for agents, retro, PR craft). New in v2:
  `write-prd/tickets.md` (slice an approved PRD into blocking-ordered
  tracer-bullet tickets, wide refactors as expand–contract),
  `grill-me/wayfinding.md` (chart an effort bigger than one session as a map
  of decision tickets), a check-before-you-grill rule in `grill-me` (already
  built? ruled out before? reproduce the bug first), and a guided script for
  launch steps only a human can do in `shipping`. Credits in `ATTRIBUTION.md`.
- `prototyping`: a finished spike moves off `main` to a `prototype/<name>`
  branch linked from its issue or ADR, instead of being deleted, so the
  evidence behind the decision stays one checkout away.
- Codex global install also links the `devmode-orchestrator` agent into
  `~/.codex/agents`. `./setup` records the links it made and removes only
  those (or links carrying devmode's own names); an unreadable state file
  stops it rather than being overwritten.
- The orchestrator loads skills per phase, by path, in this order:
  `.claude/skills/`, the base `skills/`, then `~/.devmode/skills/`. Role agents
  fall back to a general-purpose agent that reads the role file.
- Codex projects get only the `devmode` launcher in `.agents/skills` by default.
- The `/devmode` command and the orchestrator have one-line descriptions.

### Fixed (2026-11-21 audit)

- The installer's closing summary no longer claims "base skill links" for
  Codex on a default (lean) install; it reports leaf links only with
  `--codex-full`.
- Role agents now say how to open a `skills/<name>` reference (the leaves are
  hidden from the listing): by path, from the project, the base, or the global
  install. The project `AGENTS.md` / `CLAUDE.md` templates say the same instead
  of "Codex discovers them through `.agents/skills/`".
- `/devmode start`, `adopt`, `update` and `wiki` share one guard: work from the
  devmode base (the current directory, else `~/.devmode/repo`), so they run
  from any folder after a global install. The memory fallback follows it.
- The Codex launcher names where `skill-index.md` lives in each install.
- `argument-hint` lists `plan <objective>`; README credits name the sibling
  files that replaced the fused skills.

### Style (2026-11-22)

- No em dashes in the pack: docs, skills, agents, templates, scripts and their
  messages use a colon, comma, semicolon or parentheses instead.
  `scripts/audit_skills.py` now fails on any em dash, so it can't creep back.
  Installer checks still recognize project files written by older versions.

### Fixed (2026-11-23 audit)

- **Guardrails R05** reads the `rm` flags instead of one spelling: `rm -r -f`,
  `rm -R -f` and `rm --recursive --force` used to pass silently. It scans the
  raw text, so a delete inside a heredoc fed to a shell, after `xargs -0`,
  `timeout 5` or `bash -c`, or next to a word with `#` is still seen. It denies
  root targets (`/`, `///`, `/./`, `~`, `~/./*`, `$HOME`, wildcards over them) and
  asks on a path inside home, as the docs say (before, every `~/...` path was
  denied). It also reads the parsed command, so a quoted operand with `(` or a
  space stays whole. `--` only ends the flags: the operands after it follow the
  same root, temp and ask rules. A call whose targets come from input
  (`xargs rm -rf`) asks.
- **Guardrails R07** uses the same secret-file rule as R06, plus `.git/` and
  `~/.ssh/`: writing an example dotenv file, `docs/secrets-policy.md` or
  `src/credentials_form.tsx` is no longer blocked. The rule now also covers
  dotenv variants (`.envrc.local`, `.env-prod`), copies of private keys
  (`id_rsa.backup`), backup copies of any secret (`.bak`, `.old`, `~`),
  prefixed names (`client_secret.json`) and per-environment secret files
  (`secrets-production.yaml`, `credentials.prod.json`), for reads (including a
  path quoted inside a code heredoc) and writes.
- `guardrails.py` comments are in English and carry no local path.

### Migration from v1

- **Projects:** run `/devmode update <folder>` (or
  `integrations/conductor-beads/update.sh <folder>`). It refreshes the managed
  skills, removes devmode's own copies of the 11 retired skills (a same-name
  skill you own is kept, with a warning), prunes devmode's own Codex leaf links
  unless the project chose `--codex-full`, and creates `.beads/memories.jsonl`
  when `conductor/` exists. Your memory file is never touched.
- **Global:** run `./setup --host auto` from the repo. A v1 `~/.devmode` that was
  a single symlink to the repo is converted into the v2 folder.
- References to a retired skill name now point to its sibling file; open the
  table above to find it.
