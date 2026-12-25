# devmode

> **A development process for the AI age.**
> *"Code is not cheap. Bad code is the most expensive it has ever been."*

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Skills](https://img.shields.io/badge/skills-32-blue.svg)
![Version](https://img.shields.io/badge/version-2.1.0-blue.svg)
![Agents](https://img.shields.io/badge/agents-8-blue.svg)
![Hosts](https://img.shields.io/badge/hosts-Claude_Code_%2B_Codex-blue.svg)
![Dependencies](https://img.shields.io/badge/runtime_deps-none-lightgrey.svg)

devmode is a complete, **tool-agnostic software development process** packaged as
32 skills, 8 subagents, deterministic guardrail hooks, a self-scoring system, a
durable memory, and a zero-setup visual dashboard: built for working *with* AI
coding agents without letting the codebase rot. It runs on **Claude Code and
Codex** off the same sources: one physical copy of the pack, two discovery
surfaces.

**v2 is lean by default.** Only the `/devmode` router and its orchestrator sit
in the per-turn listing; the 32 skills are hidden and read by path when a phase
needs them. That is about 110 tokens a turn on Claude Code instead of
~6,200, about 105 on Codex and about 50 on Antigravity (measured with `./setup --report`). See [`CHANGELOG.md`](CHANGELOG.md).

📖 **Manual:** the complete usage guide is [`MANUAL.md`](MANUAL.md).
🇧🇷 **Português:** a mesma íntegra em PT-BR está em [`MANUAL-PT-BR.md`](MANUAL-PT-BR.md).

---

## Table of contents

- [Why devmode exists](#why-devmode-exists)
- [What's in the box](#whats-in-the-box)
- [The four layers of AI engineering](#the-four-layers-of-ai-engineering)
- [Quick start](#quick-start)
- [Hosts: Claude Code and Codex](#hosts-claude-code-and-codex)
- [Memory: what the orchestrator learns](#memory-what-the-orchestrator-learns)
- [The workflow (a loop, not a march)](#the-workflow-a-loop-not-a-march)
- [The 32 skills](#the-32-skills)
- [The 8 agents](#the-8-agents)
- [Self-evaluation: scorecard & dashboard](#self-evaluation-scorecard--dashboard)
- [Enforcement: gates that bite](#enforcement-gates-that-bite)
- [The lab: workspaces & the Teamflow case study](#the-lab-workspaces--the-teamflow-case-study)
- [Repository layout](#repository-layout)
- [Foundations & reading list](#foundations--reading-list)
- [Acknowledgments & attribution](#acknowledgments--attribution)
- [Author](#author)
- [License](#license)

---

## Why devmode exists

There's a popular belief that in the AI age **code is cheap**: generate it,
regenerate it, who cares. devmode is built on the opposite thesis: **software
fundamentals matter more now than they ever have.**

AI is an extraordinary *tactical* programmer: a sergeant on the ground who makes
changes faster than any human. But it has no *strategy*. Left alone it optimizes
the change in front of it, ignores the design of the whole, and produces code
that gets worse every iteration (software entropy). The result is the
"specs-to-code" death spiral: run the generator again, get worse code, repeat.

devmode supplies the strategy:

1. **A good codebase is one that is easy to change.** Complexity (Ousterhout) is
   anything that makes a system hard to understand and modify. AI amplifies
   whatever you give it: a clean codebase compounds, a complex one collapses.
2. **No one knows exactly what they want.** The first job is requirements
   gathering: reaching a *shared design concept* (Brooks) before any code exists.
3. **Speak one language.** A ubiquitous language (Evans/DDD) aligns thinking,
   planning, and implementation: verbosity and drift come from a language gap.
4. **The rate of feedback is your speed limit.** Small, deliberate, test-first
   steps beat big bangs. Don't outrun your headlights.
5. **Deep modules over shallow ones.** Lots of functionality behind a simple
   interface. Design the interface yourself; delegate the implementation.
6. **Invest in the design of the system every day** (Beck). Every change is a
   chance to improve the design, not just add a feature.

**You are the strategy. The AI is the tactics. Never let the tactics set the
direction.**

## What's in the box

| Piece | What it is | Where |
|---|---|---|
| **32 skills** | 17 *process* + 12 *domain* + 3 *meta* skills: each a focused practice, hidden from the listing and loaded by path ([index](references/skill-index.md)) | [`skills/`](skills/) |
| **8 agents** | Subagent role definitions, including a parallel 4-lane review panel | [`.agents/`](.agents/) |
| **Scripts** | Global `setup`, memory, skill index, pack auditor, self-scorecard, HTML dashboard, `/goal` budget checker | [`scripts/`](scripts/) |
| **Guardrail hooks** | Deterministic PreToolUse + Stop gates + a SessionStart warm-resume (Python, stdlib only) | [`integrations/conductor-beads/hooks/`](integrations/conductor-beads/hooks/) |
| **Integration layer** | Conductor (tracks/spec/plan lifecycle) + Beads (persistent memory) mounted *on top of* the base | [`integrations/conductor-beads/`](integrations/conductor-beads/) |
| **References** | The principles behind the process + a failure-mode diagnostic table | [`references/`](references/) |
| **Manifest** | The process spine, beliefs, and usage rules (agent-facing) | [`CLAUDE.md`](CLAUDE.md) |
| **Codex adapters** | `AGENTS.md`, repo skills, custom agents, and hook adapters that map the Claude Code setup to Codex without replacing it | [`AGENTS.md`](AGENTS.md), [`.codex/`](.codex/) |
| **Manual** | The complete end-to-end usage guide | [`MANUAL.md`](MANUAL.md) |
| **Manual (PT-BR)** | Guia completo de uso em português | [`MANUAL-PT-BR.md`](MANUAL-PT-BR.md) |

Everything is Markdown + Python-stdlib. **No runtime dependencies, no server, no
registration, no build step.**

## The four layers of AI engineering

Modern AI engineering stacks four layers, each wrapping the one beneath:
*prompt → context → harness → loop*. devmode ships a concrete artifact for each:

| Layer (wraps the one below) | What it is | In devmode |
|---|---|---|
| **Prompt** | the instruction the model acts on | the 32 `skills/*/SKILL.md` (hidden, loaded by path), audited by `scripts/audit_skills.py` |
| **Context** | what the model sees, across turns | `ubiquitous-language` + Conductor/Beads memory + `session_resume.py` + `discovery` |
| **Harness** | the environment around the model | the 8 agents in `.agents/` + deterministic hooks + `feedback-loops` |
| **Loop** | the multi-run cycle that drives it to done | the `devmode-orchestrator` + `self-scorecard` over `scorecard.py`/`dashboard.py` state |

## Quick start

### A. Install globally (lightest)

One command makes `/devmode` available in every project, at the lowest per-turn
cost:

```bash
git clone https://github.com/fluencer-ai/devmode.git ~/Projects/devmode
~/Projects/devmode/setup --host auto
```

`setup` creates `~/.devmode/` (links to the repo, skills, agents, references,
plus your global `memories.jsonl`) and links devmode into each host it finds:

| Mode | Claude Code (`~/.claude/`) | Codex · Antigravity · Cursor |
|---|---|---|
| **lean** (default) | `/devmode` command + `devmode-orchestrator` agent + every leaf skill, hidden | the `devmode` router skill only (Codex also gets the `devmode-orchestrator` agent in `~/.codex/agents/`) |
| **full** (`--full`) | lean + the 8 role agents | every skill linked |

It only ever creates links into the repo, never overwrites a file or a link that
is not its own (it records the links it made and removes only those), and remembers the mode per host. `--host claude,codex` picks hosts explicitly. `--dry-run` shows the plan,
`--check` exits non-zero on drift, `--report` prints what each host lists and
its per-turn cost, and `--uninstall` removes only devmode's links (your memory
file stays). `git pull` updates everything in place; rerun `setup` after a pull
that adds or removes skills.

### B. Install into a real project (recommended)

The easiest path is to let `/devmode adopt` do it for you: clone devmode, open
Claude Code **in the devmode repo**, and point it at your project:

```bash
git clone https://github.com/fluencer-ai/devmode.git && cd devmode
# open Claude Code here, then run:
/devmode adopt /path/to/your/project
```

`adopt` runs the installer for you (`install.sh <folder> --beads-stealth
--with-guardrails`), keeps the existing `CLAUDE.md` content intact and appends
one `@CLAUDE.devmode.md` pointer, then runs **discovery** on the codebase and walks
you into the first alignment gate. See [§C](#c-guided-mode--devmode-the-front-door).

What you get in the project:

- `CLAUDE.md` (or a non-destructive `@CLAUDE.devmode.md` pointer appended to your
  existing one: your project's rules stay the host and take precedence),
- `.claude/skills/` + `.claude/agents/` (the full pack),
- `AGENTS.md` / `AGENTS.devmode.md`, the `.agents/skills/devmode` launcher
  (lean; `--codex-full` links every skill), and `.codex/agents/` for Codex
  compatibility; the skills are not copied twice and the launcher includes
  Codex app metadata,
- `conductor/` (product/tech-stack/workflow/tracks + per-track `spec.md`/`plan.md`
  templates), `UBIQUITOUS_LANGUAGE.md`,
- `.devmode/` (scorecard.py, dashboard.py, goal_brief.py, beads_doctor.py, memory.py) + `devmode-dashboard.html`,
- `.beads/memories.jsonl`, the orchestrator's project memory,
- the deterministic hooks wired into `.claude/settings.json` and, when trusted
  in Codex, `.codex/hooks.json`.

**Under the hood / no-Claude fallback.** `adopt` is a thin wrapper over the
installer; run it directly when scripting (CI) or when not using Claude Code:

```bash
integrations/conductor-beads/install.sh /path/to/your/project --with-guardrails --beads-stealth
```

Flags: `--no-skills` (rely on a global install; updates preserve this profile) · `--codex-full` (link every skill for Codex, kept across updates) · `--with-conductor` (vendor the
upstream Conductor commands) · `--beads` / `--beads-stealth` (persistent task
memory, committed or local) · `--with-guardrails` · `--no-session-hook` (skip the
default SessionStart memory hook, kept off across updates) · `--force`. Idempotent:
existing files are left alone unless you pass `--force`, which moves each one it
replaces aside to `.devmode/backups/<UTC timestamp>/` first (renamed so it never
loads as a live skill or `CLAUDE.md`) and prints the path.

### C. Guided mode: `/devmode` / `devmode` skill (the front door)

The integration installs a `devmode-orchestrator` agent + `/devmode` command that
drives the whole phase machine for you, pausing only at human decision gates:

```text
/devmode start <name> <idea>   # scaffold a fresh workspaces/<name> project and guide it
/devmode adopt <folder>        # deploy devmode into an EXISTING codebase + run discovery
/devmode update <folder>       # refresh devmode in a project to the latest base (project files untouched)
/devmode update wiki <folder>  # refresh a deployed LLM Wiki's schema (knowledge untouched)
/devmode goal <objective>      # (opt-in) emit a ready-to-run /goal or /plan command
/devmode lean <idea>           # run the full flow with the minimal-code (ponytail) discipline
/devmode lean goal <objective> # emit a /goal that bakes in the lean discipline
/devmode do <task>             # route & run ONE bounded task, gated (the single-task sibling)
/devmode wiki start <path>     # scaffold a Karpathy LLM Wiki (opt-in knowledge module)
/devmode wiki adopt <folder>   # add the LLM Wiki to an existing project (non-destructive)
/devmode <idea>                # guide/resume in the current project
/devmode c [comment]           # ad-hoc ops/debug turn with the gates applied (no phase machine)
```

At every gate it shows a self-scorecard and refreshes `devmode-dashboard.html`.
**Run it from the project directory**: the hooks key off the project root.

`/devmode <args>` is **verified working in Codex Desktop**: the app resolves that
slash command to the launcher installed in `.agents/skills/devmode/`. That is the
one Codex surface where the slash form is confirmed. On CLI/IDE surfaces, skills
are reached through the official picker: use `/skills` and select `devmode`; no
Desktop-equivalent slash behavior is promised there until Codex ships official
support. Either way the launcher reads the same `.claude/commands/devmode.md`
source and maps it to Codex custom agents and hooks, and the existing Claude Code
slash command remains unchanged.

The installer records only the paths it actually writes in
`.devmode/managed-files`. Updates use that ownership manifest, so a project skill,
agent, reference, or script that happens to have the same name is preserved.

### D. One task, routed and gated: `/devmode do`

For a single, well-bounded task (not a whole project), `/devmode do <plain-English>`
**routes** it to the right skill(s)+agent and runs a short evidence-gated pipeline
(Understand → Plan → Execute → Verify → Deliver): verified, not asserted:

```text
/devmode do debug this failing quota test   # → systematic-debugging (+ tdd for the regression)
/devmode do add a rate limit to /upload     # → security-hardening (control checklist) + tdd
```

`/devmode do` is the single-task sibling of `/devmode` (full project) and
`/devmode c` (bare per-turn gates): every entry point starts with `/devmode`, and
it reuses the existing skills/agents/gates, no new machinery.

## Hosts: Claude Code and Codex

Both hosts read the **same** process. The skills exist once on disk; Codex sees
them through relative links, and the `.codex/` files are *adapters*, never a
second copy of the method:

| Piece | Claude Code | Codex |
|---|---|---|
| Durable instructions | [`CLAUDE.md`](CLAUDE.md) | [`AGENTS.md`](AGENTS.md) (or an additive `AGENTS.devmode.md` pointer) |
| The 32 skills | `.claude/skills/`: the single physical copy, every leaf hidden from the listing | [`.agents/skills/`](.agents/skills/): the `devmode` launcher only (lean); `--codex-full` adds relative links to that same copy |
| Role agents | `.claude/agents/` | [`.codex/agents/*.toml`](.codex/agents/): the same 8 roles as Codex custom agents |
| Guided front door | the `/devmode` slash command | the repo-shared `devmode` skill + its launcher metadata (`agents/openai.yaml`) |
| Deterministic gates | hooks wired in `.claude/settings.json` | [`.codex/hooks.json`](.codex/hooks.json) → `.codex/hooks/codex_hooks.py` |
| Host config | (host defaults) | [`.codex/config.toml`](.codex/config.toml): enables hooks + multi-agent; **merged** on update, never replaced |

`AGENTS.md` names `CLAUDE.md` and `.claude/commands/devmode.md` as the canonical
sources, so when an adapter and its source disagree the **adapter** is what gets
fixed. Adding Codex support removed nothing from the Claude Code surface.

**Invocation.** `/devmode <args>` is **verified working in Codex Desktop**. On
CLI/IDE surfaces, reach the same skill through the official picker (`/skills` →
`devmode`): no Desktop-equivalent slash behavior is promised there until Codex
ships official support. Codex project hooks only run once the project *and* the
hook definitions are trusted in `/hooks`; see
[Enforcement](#enforcement-gates-that-bite) for the one behavioral difference
(Codex has no interactive *ask*).

## Memory: what the orchestrator learns

The orchestrator records what it learns about you and the project so the next
session does not have to ask again. Both files are append-only JSONL: nothing is
deleted, `forget` writes a tombstone, `--supersedes` replaces an entry.

| Scope | File | Holds |
|---|---|---|
| project | `.beads/memories.jsonl` (created by the installer) | decisions, facts, corrections, preferences for this project; mirrored to `bd remember` when Beads is live |
| global | `~/.devmode/memories.jsonl` | your own preferences, in every project |

Once per session, the SessionStart hook shows every decision, correction and
preference whole, then the facts that fit, and says how many facts it left out.
A host caps what a hook may print (10,000 characters on Claude Code): past that
the newest rules stay and the block says how many are missing and which command
shows them all (`memory.py prime`). On Claude Code
the installer wires that hook **by default** (only the memory hook; the gates
stay behind `--with-guardrails`), and the project `CLAUDE.md` / `AGENTS.md` tell
every session, `/devmode` or not, to prime memory at the start, record
preferences, decisions and corrections as they come up, and leave one `fact`
line on what was agreed before closing. Opt out with `--no-session-hook`
(remembered across updates). Text that looks like a credential is refused. Drive it by hand with
`python3 .devmode/memory.py add|list|forget|prime` (see `--help`).

## The workflow (a loop, not a march)

Move top to bottom; each phase has skills that do the work. Small changes can
skip straight to TDD: the order is the spine, not a bureaucracy.

| Phase | Skills | What it gives you |
|---|---|---|
| **1. Align** | `grill-me` | A shared design concept, reached by relentless interview *before any asset exists* |
| **2. Language** | `ubiquitous-language` | A glossary + module map shared by you, the AI, and the code |
| **3. Specify** | `prior-art` · `write-prd` · `design-critique` (+ `divergent-ideation.md`) | A PRD explicit about which modules/interfaces change: alternatives generated, then pressure-tested through expert lenses |
| **4. Architect** | `functional-core-imperative-shell` (+ `system-boundaries.md`) · `design-interface-delegate-implementation` · `design-patterns` | Pure logic isolated from I/O; interfaces you design, implementations you delegate |
| **5. Implement** | `feedback-loops` · `tdd` (+ `testing-principles.md`) · `subagent-driven-development` (+ `external-cli.md`) · `systematic-debugging` · `verification-before-completion` (+ `confidence-check.md`) · `code-review` | Small test-first steps, tight feedback, root-cause discipline, evidence before "done", independent review |
| **6. Refactor** | `impact-analysis` · `improve-codebase-architecture` | Blast radius mapped before changing; shallow modules consolidated into deep ones |

**The spine is a loop.** When a later phase (review, ops, production) invalidates
an earlier decision, go back to the phase that owns it (usually Specify), and
**supersede the ADR** (new decision referencing the old; history kept), re-run
only the affected delta, and record the re-entry as its own scored phase
(`Re-specify`). The dashboard badges these loop-backs (`↩ re-entry`) so they're
visible in the trend, not hidden.

## The 32 skills

Each skill is a `SKILL.md` with a short description (≤300 chars), a compact
operational body, and sibling files for the cases only some work needs. Every
leaf carries `disable-model-invocation: true`: you can still run it as
`/<name>`, and the orchestrator reads it by path. Rows marked ↳ are skills that
v2 fused into a sibling file of the skill named in brackets; no rule was dropped. The pack is audited by
[`scripts/audit_skills.py`](scripts/audit_skills.py): frontmatter, name↔folder,
line budgets, link integrity, mirror drift, description-overlap (Jaccard), and
trigger lint.

<details>
<summary><b>Process skills (17)</b>: the spine: how to think and build</summary>

| Skill | One line |
|---|---|
| [`grill-me`](skills/grill-me/SKILL.md) | Relentless requirements interview until a shared design concept exists |
| [`ubiquitous-language`](skills/ubiquitous-language/SKILL.md) | Glossary + module map; boundaries are part of the language |
| [`write-prd`](skills/write-prd/SKILL.md) | PRDs explicit about modules, interfaces, tests, and acceptance criteria |
| [`prior-art`](skills/prior-art/SKILL.md) | Does it already exist? buy/adopt/build judged on fit not stars, priced at three horizons |
| ↳ [`divergent-ideation.md`](skills/design-critique/divergent-ideation.md) | (in `design-critique`) Generate a wide candidate set for an open decision before choosing: the generative counterpart to design-critique |
| [`design-critique`](skills/design-critique/SKILL.md) | Pressure-test a design/PRD through several expert lenses before building |
| [`functional-core-imperative-shell`](skills/functional-core-imperative-shell/SKILL.md) | Pure decisions separated from I/O: the foundation of testability |
| ↳ [`system-boundaries.md`](skills/functional-core-imperative-shell/system-boundaries.md) | (in `functional-core-imperative-shell`) Business rules independent of infrastructure, at system scale |
| [`design-interface-delegate-implementation`](skills/design-interface-delegate-implementation/SKILL.md) | Interfaces designed by hand; implementations delegated as verified gray boxes |
| [`design-patterns`](skills/design-patterns/SKILL.md) | GoF patterns chosen by smell/goal, only when they deepen a module |
| ↳ [`confidence-check.md`](skills/verification-before-completion/confidence-check.md) | (in `verification-before-completion`) Pre-flight gate: do I know the goal, interface, constraints, verification? |
| [`feedback-loops`](skills/feedback-loops/SKILL.md) | Types, compiler, fast tests, real runtime: a verification gate ladder |
| [`tdd`](skills/tdd/SKILL.md) | Red → green in small deliberate steps that keep the AI inside its headlights |
| ↳ [`testing-principles.md`](skills/tdd/testing-principles.md) | (in `tdd`) Unit size, what to mock, which behaviors to test, adversarial inputs |
| [`subagent-driven-development`](skills/subagent-driven-development/SKILL.md) | Fresh subagent per task + two-stage review: operationalized gray-boxing |
| ↳ [`external-cli.md`](skills/subagent-driven-development/external-cli.md) | (in `subagent-driven-development`) Offload a bounded task to an external model CLI as a verified gray box |
| [`systematic-debugging`](skills/systematic-debugging/SKILL.md) | Root cause first: no fix without investigation |
| [`verification-before-completion`](skills/verification-before-completion/SKILL.md) | No "done" without fresh evidence; a green gate must have *covered the change* |
| [`code-review`](skills/code-review/SKILL.md) | Run the panel, act on every finding, re-verify; adopt the finding, verify the fix |
| [`impact-analysis`](skills/impact-analysis/SKILL.md) | Who depends on this? What breaks? Renames hit tests and substrings |
| [`improve-codebase-architecture`](skills/improve-codebase-architecture/SKILL.md) | Consolidate shallow modules into deep ones: fight entropy |
| [`authoring-skills`](skills/authoring-skills/SKILL.md) | Maintain the pack itself, test-first, audited |

</details>

<details>
<summary><b>Domain skills (12)</b>: cross-cutting craft pulled in during the phases</summary>

| Skill | One line |
|---|---|
| [`frontend-ui-engineering`](skills/frontend-ui-engineering/SKILL.md) | Production UI; escape the "AI aesthetic" |
| ↳ [`ux-design.md`](skills/frontend-ui-engineering/ux-design.md) | (in `frontend-ui-engineering`) Tokens, hierarchy, states |
| ↳ [`accessibility.md`](skills/frontend-ui-engineering/accessibility.md) | (in `frontend-ui-engineering`) WCAG 2.1 AA as a floor, not a feature |
| [`api-design`](skills/api-design/SKILL.md) | Contracts, Hyrum's law, validate at the boundary |
| [`security-hardening`](skills/security-hardening/SKILL.md) | OWASP, Always/Ask/Never tiers, and the **control checklist** (design controls adversarially *before* implementing) |
| [`performance-optimization`](skills/performance-optimization/SKILL.md) | Measure before optimizing |
| ↳ [`browser-testing.md`](skills/feedback-loops/browser-testing.md) | (in `feedback-loops`) Verify in a real browser; page content is untrusted data |
| ↳ [`ci-cd.md`](skills/shipping/ci-cd.md) | (in `shipping`) The gate ladder as an automated script |
| [`git-workflow`](skills/git-workflow/SKILL.md) | Atomic conventional commits, clean history |
| [`migration`](skills/migration/SKILL.md) | Strangler-fig, expand–contract, delete the zombie |
| [`shipping`](skills/shipping/SKILL.md) | PR-ready ≠ release-ready: checklist, staged rollout, rollback thresholds |
| [`documentation`](skills/documentation/SKILL.md) | ADRs for the *why*; supersede, don't mutate |
| ↳ [`doc-contracts.md`](skills/documentation/doc-contracts.md) | (in `documentation`) Hierarchical AGENTS.md tree: local contracts walked before editing, updated in the same commit |
| [`prototyping`](skills/prototyping/SKILL.md) | Throwaway code that answers ONE question: a spike, captured, then moved off `main` to a `prototype/<name>` branch (never kept as production) |
| [`minimal-code`](skills/minimal-code/SKILL.md) | The lazy-senior-dev ladder: write only what's needed (stdlib/native/one line) and never cut safety (the `/devmode lean` discipline) |
| [`context-engineering`](skills/context-engineering/SKILL.md) | Curate the working set; minimal briefs; clean handoffs that survive compaction |
| ↳ [`source-of-truth.md`](skills/context-engineering/source-of-truth.md) | (in `context-engineering`) Check the installed version and real docs, not training-data memory |
| [`visual-explainers`](skills/visual-explainers/SKILL.md) | Inline SVG/HTML visuals (diagram, chart, mockup) that render in chat: themed, accessible, not clipped |

</details>

<details>
<summary><b>Meta skills (3)</b>: self-evaluation and adoption</summary>

| Skill | One line |
|---|---|
| [`self-scorecard`](skills/self-scorecard/SKILL.md) | The agent judges its own work each phase: 0–10 on Correctness, Design, Testing, Safety, Clarity, with deltas and trend |
| [`discovery`](skills/discovery/SKILL.md) | Reverse-engineer an existing codebase into the starting artifacts (🟢 confirmed / 🟡 inferred / 🔴 gap): the `/devmode adopt` engine |
| [`goal-brief`](skills/goal-brief/SKILL.md) | Turn a spec into a cross-host `/goal`/`/plan` command, budget-checked to ≤3800 chars |

</details>

## The 8 agents

| Agent | Role |
|---|---|
| [`design-architect`](.agents/design-architect.md) | The strategist: interfaces, module boundaries, core/shell split |
| [`requirements-planner`](.agents/requirements-planner.md) | Runs the grill, maintains the language, writes the PRD |
| [`tdd-implementer`](.agents/tdd-implementer.md) | The tactical programmer, failing test first, small steps, evidence-gated handoff |
| [`architecture-refactorer`](.agents/architecture-refactorer.md) | Hunts shallow modules, consolidates into deep ones |
| [`complexity-reviewer`](.agents/complexity-reviewer.md) | The entropy guard: leads the review panel |
| [`code-quality-analyzer`](.agents/code-quality-analyzer.md) | Review lane: readability, duplication, naming |
| [`security-scanner`](.agents/security-scanner.md) | Review lane: vulnerabilities, secret leakage, authz, control bypasses |
| [`test-coverage-analyzer`](.agents/test-coverage-analyzer.md) | Review lane: untested behaviors, edges, adversarial inputs |

The last three run **in parallel as fresh subagents** after implementation:
independent eyes that consistently catch what the author cannot see (see the
case study below).

## Self-evaluation: scorecard & dashboard

- **`scripts/scorecard.py`**: the agent records a 0–10 self-judgment on five
  criteria per phase (with a one-line summary and per-criterion notes); history
  lives in `.devmode/scorecard.json`, rendered with deltas and a trend.
- **`scripts/dashboard.py`**: generates a **single self-contained
  `devmode-dashboard.html`** (no server, no registration, no JS build): a KPI
  strip (overall, band, phases, tracks, tasks, ADRs, gates), a **workflow
  pipeline** of the seven phases (reached / current), a **per-phase timeline**
  with score deltas and **loop-back badges**, a score-trend **sparkline**, a
  **deterministic-gates panel** fed by `.devmode/gates.json` (emit it from your
  CI gate script), per-track progress, and carried-forward next actions.

```bash
python3 scripts/dashboard.py /path/to/project    # writes devmode-dashboard.html, just open it
```

## Enforcement: gates that bite

Prose guidance loses to pressure. devmode's non-negotiables are **deterministic
hooks** (Python stdlib, fail-open, with tests). The three gates are wired by
`--with-guardrails`; `session_resume.py` is wired by default on Claude Code (opt
out with `--no-session-hook`) and joins Codex with the gates:

| Hook | Event | What it does |
|---|---|---|
| [`guardrails.py`](integrations/conductor-beads/hooks/guardrails.py) | PreToolUse | **Blocks** `sudo`, force-push, `--no-verify`, `rm -rf` at root, writes to `.env`/`.git`/secrets; **asks** on `reset --hard`, scoped `rm -rf`, secret reads, running a `build.sh` |
| [`verify_gate.py`](integrations/conductor-beads/hooks/verify_gate.py) | Stop | Blocks ending a turn after a `docker build`, a `docker compose` build/up/restart/down, a `.env` write or a project `risky` pattern from `.devmode/verify-gate.json` **with no fresh end-to-end check after it**: `verification-before-completion`, enforced |
| [`devmode_phase_gate.py`](integrations/conductor-beads/hooks/devmode_phase_gate.py) | Stop | Enforces the ceremony: auto-refreshes the dashboard from the scorecard and blocks a full `/devmode` turn that bypassed the orchestrator |
| [`session_resume.py`](integrations/conductor-beads/hooks/session_resume.py) | SessionStart | Injects a **warm-resume** hint (last phase, score, active track, next action) from `.devmode/scorecard.json`: read-only, fail-open (a fresh session starts where the loop left off) |

Conscious overrides exist (`VERIFY-OK: <reason>` / `DEVMODE-OK: <reason>`): the
gates force the *decision* to skip to be explicit, never silent.

`guardrails.py` asks before a `build.sh` runs. The verify gate is separate: it
checks what was done after a command. It knows only generic risky actions (`docker build`, `docker compose
up|restart|down`, `.env` writes). A project adds its own in
`.devmode/verify-gate.json`, on top of the built-in lists:

```json
{"risky": ["\\./build\\.sh\\b"], "verify": ["\\btestar\\.sh\\b"]}
```

Both hosts read it (Claude Code and Codex). The installer never writes it, so it
survives updates. An unreadable file or an invalid regex is skipped.

Codex uses `.codex/hooks/codex_hooks.py` as an adapter over the same gates.
Project-local Codex hooks run only after the project is trusted and the hook
definitions are trusted in `/hooks`. One behavior differs by necessity: Codex has
no interactive *ask*, so the guardrail's ask-rules become a **deny** that only
you can lift: the agent shows you the action and its short id, and you approve
it by sending a message that contains `DEVMODE-GUARDRAIL-OK <id>`. That
approves that one action once, until your next message (the last 8 denied
actions stay approvable); the agent then re-runs it unchanged. A bare token
with no id, or the token in a command or in the agent's own text, approves
nothing. The approval state lives in a folder the agent's shell can reach, so
a command or file edit that touches it (`devmode-codex-hooks`,
`DEVMODE_CODEX_HOOK_STATE_DIR`) needs you too (R08). It runs as the same user,
so this is a seat belt, not a hard boundary. The deny-only rules (`sudo`,
force-push, `--no-verify`, `rm -rf /`, secret writes) have no override on
either host.

## The lab: workspaces & the Teamflow case study

The base stays clean; experiments live in **`workspaces/`** (gitignored scratch).
Copy the base in, run the experiment, **bring back only the learnings**.

The shipped process was battle-tested on **Teamflow**, a SaaS lab project driven
end-to-end through the full workflow: 6 tracks, 67 tests, every skill and agent
exercised. The independent review panel caught real bugs the implementer missed
**in every track**, including: a quota bypass via caller-supplied limits, a
quota-replay via a corrupt *future-dated* period, a CI glob that silently skipped
the new file (green gate, vacuous pass), a rotated key *born revoked*, and an
unauthorized-rotation DoS. Each finding was fixed, re-verified, and **distilled
back into the base skills**: most visibly the
[control checklist](skills/security-hardening/SKILL.md) (the track designed
against it up front survived review with zero findings) and the loop-back
discipline (a requirement change was absorbed by superseding an ADR, not by a
rewrite).

## Repository layout

```text
devmode/
├── CLAUDE.md                    # the manifest: beliefs, workflow table, usage rules
├── AGENTS.md                    # Codex adapter: loads the same process without replacing Claude
├── README.md                    # you are here
├── MANUAL.md                    # the full usage manual (English)
├── MANUAL-PT-BR.md              # the full usage manual (Portuguese)
├── ATTRIBUTION.md               # per-artifact third-party credits
├── LICENSE                      # MIT
├── CHANGELOG.md                 # what changed, release by release
├── VERSION                      # the pack version
├── setup                        # global install into ~/.devmode and the host folders
├── skills/                      # 32 skills (each: SKILL.md + sibling .md files + optional assets/)
├── .agents/                     # 8 subagent definitions + Codex repo-skill exposure
├── .claude/                     # mirrors (commands/agents) so /devmode works here too
├── .codex/                      # Codex config, custom-agent adapters, and hook adapter
├── scripts/
│   ├── audit_skills.py          # pack auditor (consistency, links, overlap, budgets)
│   ├── build_skill_index.py     # writes references/skill-index.md from the frontmatter
│   ├── devmode_setup.py         # what ./setup runs (install, check, report, uninstall)
│   ├── skill_frontmatter.py     # the one frontmatter and description reader the three above share
│   ├── memory.py                # append-only project + personal memory
│   ├── scorecard.py             # per-phase 5-criteria self-scoring + trend
│   ├── dashboard.py             # self-contained HTML dashboard generator
│   ├── goal_brief.py            # /goal–/plan brief scaffold + ≤3800-char budget check
│   └── beads_doctor.py          # proves the Beads memory layer is live in a project
├── references/
│   ├── foundations.md           # the principles + reading list
│   ├── failure-modes.md         # symptom → skill diagnostic table
│   └── skill-index.md           # generated one-page map the orchestrator routes from
├── docs/                        # audit reports and other dated notes
├── integrations/
│   ├── conductor-beads/         # the layer: installer, hooks, templates, /devmode
│   └── llm-wiki/                # opt-in knowledge module: /devmode wiki (Karpathy LLM Wiki)
└── workspaces/                  # gitignored experiment scratch (never the base)
```

## Foundations & reading list

The process is a synthesis of long-standing fundamentals, applied to AI-assisted
development (full essay: [`references/foundations.md`](references/foundations.md);
diagnostic table: [`references/failure-modes.md`](references/failure-modes.md)):

- *A Philosophy of Software Design*: John Ousterhout (complexity, deep modules)
- *The Pragmatic Programmer*: Hunt & Thomas (entropy, feedback, headlights)
- *The Design of Design*: Frederick P. Brooks (the shared design concept)
- *Domain-Driven Design*: Eric Evans (ubiquitous language)
- Kent Beck (TDD; invest in the design every day)
- Gary Bernhardt: "Boundaries" (functional core, imperative shell)

## Acknowledgments & attribution

devmode's core process is original, but many skills were **adapted** (reframed,
generalized, cross-wired, not copied verbatim) from excellent open-source
projects. Full per-artifact mapping with licenses:
[`ATTRIBUTION.md`](ATTRIBUTION.md). Thank you to all of them:

| Project | What devmode adapted | License |
|---|---|---|
| [obra/superpowers](https://github.com/obra/superpowers) | systematic-debugging, verification-before-completion, subagent-driven-development, code-review, testing anti-patterns, authoring-skills lineage | MIT |
| [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | 12 domain skills (generalized off their web stack) + the a11y checklist | MIT |
| [ryanthedev/code-foundations](https://github.com/ryanthedev/code-foundations) | grill-me's fault taxonomy, design-patterns, system boundaries (`system-boundaries.md`), the prover/verifier reviewer | MIT |
| [rbarcante/claude-conductor](https://github.com/rbarcante/claude-conductor) | the parallel review-panel lanes, ADR capture, structured-choice grilling | Apache-2.0 |
| [Chachamaru127/claude-code-harness](https://github.com/Chachamaru127/claude-code-harness) | evidence-gated handoffs, "not observed ≠ absent", guardrail patterns | MIT |
| [saidwafiq/deepflow](https://github.com/saidwafiq/deepflow) | AC↔test traceability, the verify gate ladder | MIT |
| [softaworks/agent-toolkit](https://github.com/softaworks/agent-toolkit) | external-CLI delegation (`external-cli.md`), skill-judge ideas | MIT |
| [glittercowboy/taches-cc-resources](https://github.com/glittercowboy/taches-cc-resources) | skill-auditing ideas | MIT |
| [gsd-build/get-shit-done](https://github.com/gsd-build/get-shit-done) → [open-gsd/gsd-core](https://github.com/open-gsd/gsd-core) | gate taxonomy + STATE.md memory (original); the edge-coverage probe (`testing-principles`), decision-coverage gate (`feedback-loops`), and package-legitimacy/slopsquat awareness (`security-hardening`) from the maintained gsd-core successor | MIT |
| [khendzel/skills-janitor](https://github.com/khendzel/skills-janitor) | description-overlap detection + trigger lint in the auditor | MIT |
| [sandeco/reversa](https://github.com/sandeco/reversa) | the discovery pipeline (Scout/Soul/Detective/Architect, 🟢🟡🔴) | MIT |
| [agent0ai/dox](https://github.com/agent0ai/dox) | the doc-contracts AGENTS.md tree (pre-edit traversal, post-edit pass) | MIT |
| [mattpocock/skills](https://github.com/mattpocock/skills) | **the sibling project**: same thesis & four failure modes; `prototyping` (spike) + the `context-engineering` handoff details; plus tautological tests (`testing-principles`), conflict resolution (`git-workflow`), leading words + steer-by-the-positive (`authoring-skills`), the red-capable repro loop (`systematic-debugging`), the deletion test (`improve-codebase-architecture`), design-it-twice (`design-interface-delegate-implementation`), terms-in-use dialogue (`ubiquitous-language`), ask-in-rounds/frontier + facts-are-your-job (`grill-me`); v2: ticket slicing (`write-prd/tickets.md`), wayfinding for multi-session efforts (`grill-me/wayfinding.md`), check-before-you-grill (`grill-me`), the human-steps script (`shipping`) | MIT |
| [notque/vexjoy-agent](https://github.com/notque/vexjoy-agent) | the `/do` plain-English task-router (Route→Plan→Execute→Verify→Deliver, evidence over assertions) | MIT |
| [notque/claude-code-starter-kit](https://github.com/notque/claude-code-starter-kit) | the SessionStart warm-resume hook (more lifecycle events; LLM-orchestrates / scripts-execute) | MIT |
| loop-engineering essays: [Osmani](https://addyosmani.com/blog/loop-engineering/), [Autocomplete](https://medium.com/autocomplete-real-world-ai/wtf-is-a-agentic-coding-loop-and-how-to-build-one-58eedb7cbcae), [Greyling](https://cobusgreyling.medium.com/loop-engineering-62926dd6991c) | the maker/checker split, "comprehension debt", worktree isolation reinforcements | (essays) |
| [cobusgreyling/loop-engineering](https://github.com/cobusgreyling/loop-engineering) | `code-review`: the green-by-deletion tripwire (a fix that disables/comments the test it should satisfy is an automatic finding), from its `loop-verifier` gate (concept only; none of its npm CLIs / MCP server / scheduler) | MIT |
| [k-kolomeitsev/data-structure-protocol](https://github.com/k-kolomeitsev/data-structure-protocol) | impact-analysis (reverse edges, why-per-edge) | Apache-2.0 |
| [SuperClaude-Org/SuperClaude_Framework](https://github.com/SuperClaude-Org/SuperClaude_Framework) | confidence-check, design-critique panels, agent boundary sections | MIT |
| [NguyenSiTrung/Conductor-Beads](https://github.com/NguyenSiTrung/Conductor-Beads) | the upstream Conductor+Beads toolkit (cloned at install time with `--with-conductor`, never vendored here) | Apache-2.0 |
| [cowwoc/cat](https://github.com/cowwoc/cat) | subagent-delegation *concepts* only (no files) | source-available |
| [Karpathy's *LLM Wiki* gist](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) | the `integrations/llm-wiki/` module: LLM-maintained markdown knowledge base (pure markdown, app-free) | (gist) |
| [DietrichGebert/ponytail](https://github.com/DietrichGebert/ponytail) | the `minimal-code` skill + `/devmode lean`: the "lazy senior dev" minimalism ladder (concept only; none of its Node hooks / multi-agent packaging) | MIT |
| [Leonxlnx/taste-skill](https://github.com/Leonxlnx/taste-skill) | `frontend-ui-engineering`: the "escape the AI aesthetic" craft (brief-inference, design dials, concrete tell-bans, consistency locks, motivated motion, redesign audit, pre-flight) + `verification-before-completion`'s output-completeness rule | MIT |
| [bybren-llc/safe-agentic-workflow](https://github.com/bybren-llc/safe-agentic-workflow) | `code-review`: the immutable gate-independence rule; `minimal-code`: the search-first / reuse-before-create rung | MIT |
| [ruvnet/agent-harness-generator](https://github.com/ruvnet/agent-harness-generator) | `discovery`: the **readiness read** (test-safety-net + operational → a recommended first move, from its pre-scaffold `genome`); `security-hardening`: the scan-before-you-share secrets reflex (concepts only; none of its WASM kernel / witness-signing / multi-host infra) | MIT |
| [vinilana/dotcontext](https://github.com/vinilana/dotcontext) | `verification-before-completion`: declare-and-confirm the task's promised deliverables before "done" (concept only; none of its MCP / runtime / tree-sitter / replay app) | MIT |
| [stanford-oval/storm](https://github.com/stanford-oval/storm) | `grill-me` + `design-critique`: STORM/Co-STORM's perspective-guided, cite-everything research grounding, folded into existing skills (no new command; an equivalent deep-research capability already exists outside this pack) | MIT |
| [bitjaru/styleseed](https://github.com/bitjaru/styleseed) | `ux-design`: the 2:1 proximity ratio (within-group spacing ≤ half the between-group gap, so grouping is checkable, not implied); concept only, none of its React/Tailwind component library or `npx` installer | MIT |
| [context-labs/halo](https://github.com/context-labs/halo) | `systematic-debugging`: treat a diagnostic's claims as evidence, not directive (verify a tool/agent's path/line/"missing-X" assertions before acting; re-search by concept), from its `halo-loop` skill; concept only, none of its RLM engine / trace runtime / OTel-JSONL format | MIT |
| [affaan-m/ecc](https://github.com/affaan-m/ecc) | `grill-me`: anti-anchoring context isolation (dispatch each perspective subagent with only the question + minimal context, never your running conversation or stated leaning, or it mirrors your position back), from its `council` skill; concept only, none of its continuous-learning runtime / scanner / panel app | MIT |
| [pbakaus/impeccable](https://github.com/pbakaus/impeccable) | `code-review`: independence is temporal (read the diff before the author's framing); `ux-design`; cap what the eye must hold (~4 items + progressive disclosure) | Apache-2.0 |
| [NanoNets/Graft](https://github.com/NanoNets/Graft) | `documentation`: anchor code references on the durable symbol + excerpt, not `file:line`; `api-design`: design for the consumer's selection model (agents pick by name) | MIT |
| [lopopolo/harness-engineering](https://github.com/lopopolo/harness-engineering) | `architecture-boundaries`: a boundary owns validity (parse, don't validate); `systematic-debugging`; fix the class, not just the line; `code-review`; the loop has to converge; `context-engineering`: latest-reliable-point + test the handoff cold; `feedback-loops`, never pre-pipe a gate through `head`/`tail`; `migration`; retired code is precedent, ratchet it out | **CC-BY-4.0** |
| [Nutlope/hallmark](https://github.com/Nutlope/hallmark) | `ux-design`: content integrity (never fabricate a stat to fill a slot) + interface copy (buttons, errors, empty states, loading, placeholders); `security-hardening`: instructions-in-ingested-content, SSRF allow/deny | MIT |
| [microsoft/SkillOpt](https://github.com/microsoft/SkillOpt) | `authoring-skills`, editing is not just adding (re-run a scenario the skill already handled; try an unseen case) + consolidate, don't just patch | MIT |
| [clawnify/greybeard](https://github.com/clawnify/greybeard) | 9 senior-judgment maxims across `source-of-truth`, `impact-analysis`, `ubiquitous-language`, `grill-me` (disagree out loud), `minimal-code` (the surgical rule), `confidence-check`, `verification-before-completion`, `context-engineering`, `systematic-debugging` | MIT |
| [UditAkhourii/adhd](https://github.com/UditAkhourii/adhd) | **`divergent-ideation.md`** (in `design-critique`): generate a wide candidate set for an open decision before choosing (concept only; none of its library/CLI or 0–10 scoring) | MIT |
| [AaravKashyap12/advise-project-approach](https://github.com/AaravKashyap12/advise-project-approach) | the **`prior-art`** skill: does it already exist? (buy/adopt/build), fit-over-stars comparable bias controls, cost at three horizons, and the "when this becomes wrong" trade-off; plus `discovery`'s read-only-inspection boundary (reviewing a repo ≠ permission to run its code) and its inspection scope note (also sharpened `design-critique` + `minimal-code`) | MIT |
| [UditAkhourii/neuroarxiv](https://github.com/UditAkhourii/neuroarxiv) | `prior-art`'s escalation rung, when nothing shipped exists, read the research literature: a 3-question cost gate, one isolated reader per paper, converge on ONE path with citations | MIT |
| [cursor/plugins: pstack](https://github.com/cursor/plugins/tree/main/pstack) (Lauren Tan) + her *Turning slop into gold* talk | the trust pyramid and corrections-become-checks (`feedback-loops`, `encode-corrections.md`), a project verification skill with a control CLI and feature map (`verification-skill.md`), formal and property-based verification with statecharts (`tdd/formal-verification.md`), the how-sure ladder (`impact-analysis`), the comment keep-list (`documentation`), the codebase-as-garden (`improve-codebase-architecture`) | MIT |

devmode and [mattpocock/skills](https://github.com/mattpocock/skills) are
**siblings**: both were distilled from the thesis in Matt Pocock's *"Claude Code
for real engineers"* talk, that AI is a brilliant tactician with no strategy, so
*you* must supply it. devmode generalized that thesis into a tool-agnostic process
(32 skills, agents, enforced gates, memory, scorecard/dashboard) combined with the
reading list above.

## Author

devmode is written and maintained by **Gabriel Sorrentino**
([LinkedIn](https://www.linkedin.com/in/gabriel-sorrentino/)):
[fluencerai.com](https://fluencerai.com) · <gabriel@fluencerai.com>.

## License

[MIT](LICENSE). Adapted skills retain their original attributions in
[`ATTRIBUTION.md`](ATTRIBUTION.md), if you are an author there and want a
correction, please open an issue.
