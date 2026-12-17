# devmode × Conductor-Beads integration

**devmode is the base; Conductor is the layer on top; Beads is optional memory.**

```
   Beads        ← optional memory behind Conductor (survives compaction)
 ┌──────────┐
 │Conductor │   ← LAYER: organizes and persists the work (tracks, spec/plan, lifecycle)
 ├──────────┤
 │ devmode  │   ← BASE: how to think, design, and test (the source of truth)
 └──────────┘
```

- **devmode** (base) answers *"how to think and design so the AI produces good code"*.
- **Conductor** (layer) answers *"how to organize the work into tracks/spec/plan"*.
- **Beads** (memory) answers *"how to remember everything between sessions"*.

Remove Conductor and you still have a complete devmode project. Remove devmode
and Conductor becomes just a generic spec-first PM. **When the layer's defaults
conflict with the base, the base wins**, and devmode's skills were **not
modified** (they remain the tool-agnostic core). All the wiring lives here, in
the shell.

## What's here

| File | What for |
|---------|----------|
| `INTEGRATION.md` | The **map**: every devmode skill → Conductor phase → Beads action. Read it first. |
| `agents/devmode-orchestrator.md` | The **orchestrator**: drives the whole process phase by phase, pausing only at the decision gates. |
| `commands/devmode.md` | The **`/devmode`** slash command: the front door to guided mode. Includes **`/devmode c [comment]`** (Mode C-lite): a per-turn discipline trigger for ops/debug (root-cause-before-touching, evidence-before-done) without spinning up the phase machine. |
| `hooks/guardrails.py` (+ test) | **Guardrails (gates-as-code)**: a deterministic PreToolUse hook that blocks dangerous operations. Optional (`--with-guardrails`). |
| `hooks/verify_gate.py` | **Verify-gate (gates-as-code)**: a **Stop** hook that **blocks ending the turn** after a `docker build`, a `docker compose` build/up/restart/down or a `.env` write with no end-to-end verification after it (override: write `VERIFY-OK: <reason>`). A project adds its own risky and verify patterns in `.devmode/verify-gate.json` (`{"risky": [...], "verify": [...]}`), which the installer never writes. Deterministic enforcement of `verification-before-completion`. Like the phase gate, it reads only what the transcript gained since the last stop, keeping its place in `~/.devmode/cache/gates/` (owner-only; any doubt means a full reread). Optional (`--with-guardrails`). |
| `hooks/devmode_phase_gate.py` | **Phase-gate (gates-as-code)**: a **Stop** hook that (1) **auto-refreshes `devmode-dashboard.html`** from `.devmode/scorecard.json` (the dashboard can no longer go stale; it used to depend on remembering to run `dashboard.py`); and (2) **blocks ending a full `/devmode` turn** that **did not delegate** to the `devmode-orchestrator` agent (override: `DEVMODE-OK: <reason>`). Robust to the wrong cwd: it finds the project's `.devmode` through the transcript. Deterministic enforcement of the **ceremony** (delegation + dashboard) that prose alone loses under pressure. Optional (`--with-guardrails`). |
| `hooks/session_resume.py` | **SessionStart** warm resume: the last phase, score and active track, plus the primed memory. Read-only and fail-open; wired by default on Claude (`--no-session-hook` keeps it off). |
| `hooks/codex_hooks.py` | Codex adapter for the same gates: guardrails, verify-gate, phase-gate, and warm resume. It is wired into `.codex/hooks.json` when `--with-guardrails` is used. |
| `install.sh` | Bootstrap: establishes the **devmode base** and mounts the **Conductor layer** in a real project. |
| `update.sh` | Refreshes the devmode-managed files of an installed project to the current base, without touching what the project owns (what `/devmode update` runs). |
| `wiring.py` + `common.sh` | The code `install.sh` and `update.sh` share: `wiring.py` makes the JSON and TOML edits (hook wiring in `.claude/settings.json` and `.codex/hooks.json`, the `.codex/config.toml` merge); `common.sh` holds the shell checks both scripts source. Run from the base, never copied into a project. |
| `templates/CLAUDE.md` | The **project CLAUDE.md**: declares devmode as the base and Conductor as the layer. It is what makes devmode the foundation. |
| `templates/AGENTS.md` + `templates/codex.config.toml` | Project adapters for Codex: durable instructions, the `devmode` launcher in `.agents/skills/`, agents in `.codex/agents/`, and hooks in `.codex/hooks.json`. |
| `templates/workflow.md` | Task-cycle adapter (defers to devmode's skills): TDD + FCIS + gray boxes + testing principles (replaces the ">80% coverage" target). |
| `templates/track/spec.md` | Track spec with `write-prd`'s module/interface rigor. |
| `templates/track/plan.md` | Phased plan (core → shell → critical), annotatable for Beads and parallel execution. |
| `templates/track/decisions.md` | The track's ADR log (a superseding decision references the one it overrides). |
| `templates/track/learnings.md` | The track's learnings journal (the Ralph flywheel); domain deltas flow back into the ubiquitous language. |
| `templates/product.md`, `tech-stack.md`, `tracks.md`, `patterns.md` | Project context, devmode-aware. |
| `templates/UBIQUITOUS_LANGUAGE.md` | Glossary + **module map** (devmode treats the map as part of the language). |
| `templates/beads.json` | Beads config. |
| `templates/STATE.md` | A file-based living memory (<100 lines), the lightweight alternative to Beads. Copied by hand, not by the installer. |

## How to try it on a real project

By default the installer **establishes the devmode base** (CLAUDE.md + AGENTS.md +
skills + agents + references + ubiquitous language) and then **mounts the
Conductor layer**.

### Option A: base + layer + commands + memory (full)
```bash
cd <devmode-repo>/integrations/conductor-beads
./install.sh /path/to/the/project --with-conductor --beads-stealth
```

### Option B: local devmode base + Conductor layer (no Beads)
```bash
./install.sh /path/to/the/project
```

### Option C: global base (skills not copied) + Conductor layer + memory
```bash
./install.sh /path/to/the/project --no-skills --beads-stealth
```

Flags:

| Flag | Effect |
|------|--------|
| *(default)* | Copies the devmode base once into `.claude/skills`, installs only the `devmode` launcher in `.agents/skills` for Codex (lean), creates `.beads/memories.jsonl`, wires the **SessionStart memory hook** (`session_resume.py`, which primes that memory every Claude session), and installs `CLAUDE.md`, `AGENTS.md`, and the agent adapters. |
| `--no-session-hook` | Skips the default memory hook. Recorded in `.devmode/session-hook`, so updates keep it off. |
| `--codex-full` | Also links every skill into `.agents/skills` for Codex. Recorded in `.devmode/codex-skills`, so updates keep it. |
| `--no-skills` | Does **not** copy skills/agents/references (uses a globally installed devmode). The base CLAUDE.md is still written, and future updates preserve this profile. |
| `--with-conductor` | Clones Conductor-Beads and copies its slash commands + the `conductor`/`beads` skills. Skip it if they are already global. |
| `--with-guardrails` | Installs the deterministic gates (gates-as-code) alongside the default memory hook and wires them into `.claude/settings.json` and `.codex/hooks.json`: **PreToolUse** guardrails (blocks dangerous ops) + **Stop** verify-gate (requires an end-to-end verification after a `docker build`, a `docker compose` run, a `.env` write or a project pattern) + **Stop** phase-gate (refreshes the dashboard and requires delegation to the orchestrator on a phase-driving `/devmode` turn) + **SessionStart** warm-resume (injects the last phase, score, and active track; on Claude it is the default anyway, and `--no-session-hook` keeps it off on both hosts). |
| `--beads` / `--beads-stealth` | Runs `bd init` (normal / local-only). |
| `--force` | Replaces files written by this installer. Every existing file, folder or link whose content differs is first moved aside to `.devmode/backups/<UTC timestamp>/` (a leading dot becomes `dot-` and the name gains `.bak`, so `.claude/skills/tdd` is kept as `dot-claude/skills/tdd.bak`) and the backup path is printed: nothing of yours is deleted. No host loads a backup as a live skill, `CLAUDE.md` or `AGENTS.md`. Review them, then delete the folder. |

The script is **idempotent**: it overwrites nothing without `--force`, and with it keeps a backup of what it replaces.
Neither `install.sh` nor `update.sh` writes through a symlink that leads outside the
project (say, a `.claude` linked to your own `~/.claude`): that path is skipped with a
warning, and a `.devmode/` linked outside stops the run before anything is written.
Links that stay inside the project work as usual. If the
project already has a `CLAUDE.md`, the base is written to `CLAUDE.devmode.md` and
the host file only receives the `@CLAUDE.devmode.md` pointer. If it already has
an `AGENTS.md`, the Codex base is written to `AGENTS.devmode.md` and the host
file only receives a textual pointer asking for that adapter to be read. In Codex
Desktop, invoke the repository skill directly as `/devmode <args>`; in CLI/IDE,
use `/skills` and select `devmode`. Both agents see the same files:
`.claude/skills/` holds the single physical copy and `.agents/skills/` holds the
Codex launcher (plus relative links to every skill with `--codex-full`). Claude Code's existing `/devmode`
stays intact.

The installer records in `.devmode/managed-files` only the assets it actually
wrote. `update.sh` consults that manifest before updating, so a custom skill,
agent, reference, or script with the same name is not overwritten.

## Prerequisites and honest costs

- **Beads is optional.** Without it, the whole devmode + Conductor flow works:
  you only lose the persistent graph and survival across compaction.
  (`enabled:false` in `beads.json`, or simply don't run `bd init`.)
- **Beads CLI:** `npm i -g @beads/bd` (or brew/go). bd ≥ 1.0 uses **embedded Dolt**
  by default: `bd init` works on its own, with no server to bring up. (Only the
  optional `--server` mode needs an external `dolt sql-server`.) Verified on bd
  1.0.3: `bd init --stealth` initialized cleanly, with no separate server.
- The `conductor`/`beads`/`conductor-*` skills may **already exist globally** in
  your environment; in that case, don't use `--with-conductor`.

## The easiest way: guided mode

Claude Code:

```bash
/devmode "what you want to build"
```

Codex:

```bash
/devmode "what you want to build"
```

The **`devmode-orchestrator`** agent drives every phase (ALIGN → LANGUAGE →
SPECIFY → ARCHITECT → IMPLEMENT → REVIEW → REFACTOR), does all the mechanical
work, and **pauses only at your decision gates** (as A/B/C choices with a
recommendation). You are *led through the process*, but you keep deciding the
strategy.

## The combined flow (what the orchestrator does under the hood)

1. `/conductor-setup` + `bd init` → context + memory.
2. **`grill-me` BEFORE** creating the track (align the design concept).
3. `/conductor-newtrack` → `spec.md` with module/interface rigor (`write-prd`).
4. `/conductor-implement` → the TDD loop from `workflow.md` (FCIS, gray boxes,
   testing principles, feedback loops).
5. Phase verification → `feedback-loops` + the `complexity-reviewer` agent.
6. `/conductor-handoff` → Beads stores **the design concept + ubiquitous-language
   deltas**, not just the status.
7. `improve-codebase-architecture` at `refresh`/`archive` to contain entropy.

Full details: [`INTEGRATION.md`](INTEGRATION.md).

---

> **Credits:** the layer mounts the upstream toolkit
> [NguyenSiTrung/Conductor-Beads](https://github.com/NguyenSiTrung/Conductor-Beads)
> (Apache-2.0), cloned at install time with `--with-conductor`, never vendored
> here. ADR / review-panel patterns adapted from `rbarcante/claude-conductor`
> (Apache-2.0). Full map: [`ATTRIBUTION.md`](../../ATTRIBUTION.md).
