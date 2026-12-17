# agy-delegate

**English** | [Tiếng Việt](README.vi.md)

[![CI](https://github.com/ptphat77/agy-delegate/actions/workflows/test.yml/badge.svg)](https://github.com/ptphat77/agy-delegate/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](board.py)

**An agent-agnostic lead/worker task board with deterministic guardrails — mix Claude Code, Antigravity, Codex, Gemini CLI, or any CLI agent on one working tree.**

```
lead (any agent) ── write spec ─▶ board add ─▶ board dispatch (plain Python script, not an LLM)
        ▲                                           │ 1 task = 1 fresh headless worker process
        └── board show / accept / reject ◀── report + scoped diff + Verify/Guard ┘
```

Instead of locking you into one vendor's subagents, burning tokens on an LLM orchestrator, or duplicating `node_modules` / `.venv` across `git worktree` checkouts, `agy-delegate` separates **who plans** (the **lead** you already use in your IDE or terminal) from **who executes** (fresh, headless worker CLI processes managed by a deterministic Python script).

---

## Why `agy-delegate`?

Most multi-agent setups fall into one of three buckets — each with a real bottleneck in day-to-day coding:

| Approach | Common Bottleneck | How `agy-delegate` Solves It |
|---|---|---|
| **Built-in subagents / swarms** (Claude Agent Teams, Cursor, Antigravity `/swarm`) | Locked to one vendor; state lives inside chat history; hard to switch agents mid-feature | **Lead/worker decoupling + quota arbitrage.** Let Claude Code (or any agent) act as Architect/Lead, and dispatch implementation/test tasks to `agy` (Google AI Pro quota), `codex`, `gemini`, `claude -p`, or any custom CLI — with automatic per-model `quota_fallback`. |
| **Multi-agent LLM frameworks** (CrewAI, LangGraph, AutoGen) | Heavy setup, API-key centric, and extra LLM calls just to route tasks | **Zero-LLM dispatcher.** `board dispatch` is a plain Python script (`uv run --script board.py`). Every worker starts in a fresh process with clean context and zero orchestrator token tax. |
| **`git worktree` parallel runners** | Every worktree clones/reinstalls `.venv`, `node_modules`, and build caches (especially painful on Windows) | **Shared-tree parallelism with scope locks.** Tasks run concurrently on the **same working tree** when their `## Scope` paths are disjoint, guarded by temporary git-index snapshots, cross-task damage detection, and `restore`/`adopt` recovery. |

What makes it practical in production is the guardrail layer — built from real failure modes (workers reverting another task's files, deleting failing tests so Guard stays green, hanging on child processes, or wasting 50k+ tokens exploring files):

- **Deterministic verification pipeline:** `## Verify` (per-task) → `Guard` (broader suite, with optional `guard_baseline` to isolate pre-existing failures) → `Final Guard` (whole tree after board empties) → `## Smoke (after: ...)` → numbered `## Review` checklists (`--checked` / `--deferred`).
- **Cross-task damage & test-deletion protection:** Detects `damaged` scopes, identifies suspect concurrent tasks (`culprit_files`), blocks `accept` until resolved via `board restore` / `board adopt` (or `auto_restore_victims`), and flags deleted test files (`test_globs`) or drops in test counts (`test_count_regex`).
- **Hang & crash resilience:** Tracks child processes per tool call so hung commands are killed without killing the worker, renews task leases so `orphaned` tasks survive lead session drops (`--detach` + `board handoff`), and protects Windows file locks with PID-scoped temp files and retries.

---

## Requirements

| Tool | Install (Windows PowerShell) | Check |
|---|---|---|
| `git` | https://git-scm.com/download/win | `git --version` |
| [`uv`](https://docs.astral.sh/uv/) (auto-manages Python ≥ 3.11 and `psutil`) | `irm https://astral.sh/uv/install.ps1 \| iex` | `uv --version` |
| At least one worker CLI (default: Antigravity `agy`) | `irm https://antigravity.google/cli/install.ps1 \| iex` | `agy models` |

- **`agy` (default worker):** Runs Gemini models using your Google account quota (e.g., Google AI Pro). Run `agy` once interactively to sign in before delegating, since workers run headless. Model slugs for aliases in `config.toml` come from `agy models`.
- **Other workers (`claude`, `codex`, `gemini`, or `generic`):** Install whichever CLI you want to use; `agy` is optional if you configure another default worker.
- **Lead:** Any agent you already run (Claude Code, Antigravity IDE, Codex, Gemini CLI, etc.) — nothing extra to install.

Verify your environment at any time with:

```powershell
uv run -q --script board.py doctor
```

---

## Install Into a Project

`init` supports two layouts for the lead entry point (`/delegate`):

| Layout | When to use | Auto-detected by | Result |
|---|---|---|---|
| `native` | Project has no shared `.agents/` router | Absence of `.agents/rules/router.md` | Full lead playbook per `--lead` agent |
| `shared` | Project uses a unified `.agents/` directory for multiple agents | Presence of `.agents/rules/router.md` | One canonical skill at `.agents/skills/delegate/SKILL.md` + thin wrappers for `claude`/`antigravity` + one row added to `router.md` |

Force either layout with `--layout native` or `--layout shared` (`shared` applies to `claude` and `antigravity`; `codex` and `gemini` always use their native files).

### Option A: `native` layout

```powershell
# vendor (default): copies the kit into <project>/.delegate/kit (commit with your repo)
uv run -q --script <path-to-agy-delegate>/board.py init <path-to-project> --lead claude --worker agy

# link: points directly to your local checkout (update once, apply across projects)
uv run -q --script <path-to-agy-delegate>/board.py init <path-to-project> --lead antigravity --mode link
```

### Option B: `shared` layout (projects with `.agents/rules/router.md`)

```powershell
uv run -q --script <path-to-agy-delegate>/board.py init <path-to-project> --lead claude --lead antigravity --worker agy
```

### Generated files (`--lead` is repeatable)

| Path | Ownership | Purpose |
|---|---|---|
| `.delegate/config.toml` | Project | Workers, model aliases, timeouts, `guard`, `parallel`, token limits (created once) |
| `.delegate/worker-rules.md` | Project | Project-specific rules prepended to every worker brief |
| `.delegate/lead-policy.md` | Project | Docs to read, work the lead keeps vs. delegates, final verification |
| `.delegate/kit/` | Generated | Vendored copy of this repo (in `vendor` mode) |
| Lead entry point(s) | Generated | Skill/workflow/command files per layout (never overwrites hand-written files unless `--force`) |
| `.gitignore` | Updated | Appends `/.plan/` if not already ignored |
| `.claude/settings.json` | Project | Added/merged when `--lead claude`: adds `PreToolUse` `board check-edit` scope lock hook |

After `init`: fill in `.delegate/worker-rules.md`, `.delegate/lead-policy.md`, set `board.guard` in `.delegate/config.toml`, and run `board doctor`. In multi-folder VS Code windows with Claude Code, run `Developer: Reload Window` so `/delegate` appears in the slash menu.

---

## Supported Leads & Workers

### Leads (`--lead`)

| `--lead` | Generated Entry Point (`native` layout) | How to Invoke |
|---|---|---|
| `claude` | `.claude/skills/delegate/SKILL.md` | `/delegate <request>` |
| `antigravity` | `.agents/workflows/delegate.md`, `worker.md` | `/delegate <request>`, `/worker` |
| `codex` | Marker-delimited block in `AGENTS.md` | `"delegate …"` |
| `gemini` | `.gemini/commands/delegate.toml` | `/delegate <request>` |
| Any other agent | None required | Prompt: *"Read `.delegate/kit/kit/LEAD.md` and `.delegate/lead-policy.md`, act as lead."* |

All entry points are thin wrappers around the shared neutral playbook [`kit/LEAD.md`](kit/LEAD.md).

### Worker Drivers

| Driver | Headless Invocation | Active Tool Tracking (kill hung commands) | Maturity |
|---|---|---|---|
| `agy` | `agy --output-format stream-json --dangerously-skip-permissions` | Yes | Battle-tested live |
| `claude` | `claude -p --output-format stream-json --verbose --dangerously-skip-permissions` | Yes (+ `PreToolUse` destructive command hook) | Stream-tested with simulated events |
| `codex` | `codex exec --json --dangerously-bypass-approvals-and-sandbox -` | Yes | Experimental (written to published JSONL format; check `out.log` on first live run) |
| `gemini` | `gemini --output-format stream-json --yolo` | Yes | Experimental (written to published JSONL format; check `out.log` on first live run) |
| `generic` | Custom `command` in `config.toml` (stdin or `{brief_file}`) | No (kills whole worker on idle timeout) | Supported |

You can define multiple logical workers backed by the same driver (e.g., `claude-fast` and `claude-deep`), assign `--worker` and `--model` per task, and configure `quota_fallback = ["heavy", "small"]` so the dispatcher automatically switches models when one hits a quota limit. Adding a new driver only requires subclassing `Driver` in [`agent_board/drivers.py`](agent_board/drivers.py).

---

## Core Guardrails & Architecture

1. **Scope-based snapshots & clean diffs:**
   - The first bullet list under `## Scope` (backticked paths) defines a task's scope.
   - `board` captures a temporary git-index tree snapshot at task claim and completion. `board show <id>` diffs only the task's scope and lists external edits separately; `board revert <id>` reverts only the task's scope (`--all` reverts everything).
2. **Parallel execution without worktrees:**
   - `board dispatch --parallel N` (or `board.parallel`) runs up to `N` tasks simultaneously on the same working tree **only when their scopes do not overlap**. Tasks without a scope run alone.
   - Use `--after <id>` (wait until no longer open) or `--after-accepted <id>` (wait until accepted) for explicit ordering. If an upstream task is rejected or reverted, dependents are flagged `upstream`.
3. **Cross-task damage & test-deletion protection:**
   - Core worker rules forbid `git checkout/restore/reset/stash/clean/rm/switch` and touching files outside scope. `claude` workers get a real `PreToolUse` hook (`board check-command`) that blocks destructive shell commands before execution; other drivers are scanned post-run via `.commands.log`.
   - After each task finishes and before every `accept`, the board compares every submitted/accepted/needs_answer task's scope files against its saved state. Unexpected mutations trigger `damaged` (`DANGER:damaged` if deleted), identify concurrent suspects (`culprit_files`), and block `accept`.
   - Recover via `board restore <id>` (`--overwrite` to force), `board adopt <id> [paths...]` when the lead intentionally edited those files, or enable `auto_restore_victims = true` in `config.toml`.
   - Deleted test files (`board.test_globs`) raise `tests` (`DANGER` outside scope), and `board.test_count_regex` with `guard_baseline = true` flags `test_count` if fewer tests ran than baseline.
4. **Deterministic verification & review gates:**
   - **Verify:** Runs commands in the spec's `## Verify` block from the repo root automatically on report submission (`board.verify_serial = true` if Verify shares ports/DBs).
   - **Guard:** Runs `board.guard` + `## Guard` under a mutual-exclusion lock. Enable `guard_baseline = true` so `list` distinguishes `guard FAIL (pre-existing)` from new regressions (`accept_requires_green_guard = true` by default).
   - **Final Guard:** Runs once on the whole tree when the board empties (`board final-guard`).
   - **Smoke & Review:** `## Smoke (after: T001,T002)` runs automatically upon accepting the final listed task; `## Review` checklists require `--checked`, `--checked-items`, or `--deferred` at `accept` time.
5. **Session independence, leases & hang recovery:**
   - Running tasks hold a dispatcher lease renewed every 30s. If the dispatcher dies, `status` / `list` / `wait` / `handoff` mark tasks `orphaned`, kill leftover worker processes (matching PID + start time), keep scope locks & original snapshots, and allow the next `dispatch` to resume cleanly.
   - `board dispatch --detach` survives lead sessions (`dispatch.log`); `board handoff` summarizes active features, `plan.md` open rows, task flags, and exact next commands so a different agent/session can pick up seamlessly.
   - During a tool call that goes silent for `idle_timeout`, the board kills only the spawned child processes so the worker sees the failed command and can recover.
6. **Token efficiency & safety checks:**
   - Put `path` or `path:L10-L40` entries in `## Context files` to inline line-numbered snippets directly into the worker brief (capped by `board.context_max_kb`, default 64 KB), eliminating worker file-discovery turns.
   - Structured report parsing (`Files`, `Verify`, `Behaviour changes`, `Notes`) cross-checks changed files and changed function/class signatures against the report (`report ok` / `report ?`).
   - `BOARD_WORKER=1` prevents recursive board mutations from inside workers, and `VIRTUAL_ENV` from `uv run --script` is stripped from worker/Verify/Guard environments so project `.venv` commands behave normally.

---

## Key Commands

Run `uv run -q --script board.py --help` (or your project's `.delegate/kit/board.py`) for full usage:

- **Setup & health:** `init`, `doctor`, `handoff`
- **Queueing & execution:** `add [--worker W] [--model M] [--after T001] [--after-accepted T001]`, `dispatch [--watch] [--detach] [--parallel N]`, `wait`, `status`, `inspect`, `kill-cmd [<id>]`
- **Review & recovery:** `list`, `show <id>`, `accept <id> [--checked | --checked-items ...] [--deferred ...] [--force]`, `reject <id> <feedback.md>`, `answer <id> <answer.md>`, `restore <id> [--overwrite]`, `adopt <id> [paths...]`, `revert <id> [--all]`, `requeue <id> [--worker W] [--model M]`
- **Checks & lifecycle:** `final-guard`, `smoke <id>`, `locked [<path>]`, `archive <name>`

Per-run logs live in `.plan/board/<id>-r<round>-a<attempt>.{brief.md,out.log,err.log,commands.log}`.

---

## Development

```powershell
uv run -q --with pytest --with psutil pytest tests -q
```

## License

[MIT](LICENSE)
