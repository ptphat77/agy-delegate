---
name: delegate
description: >
  Lead/worker workflow (agy-delegate): plan, get approval, write specs and put tasks on the board; a dispatcher hands each task to a fresh headless worker CLI (agy, claude, codex, gemini...); review, verify, accept or send back.
  Use when the user types "/delegate <request>", "/delegate review", or asks to delegate / split work with workers.
argument-hint: <request> | review
---
<!-- {{MARK}}: regenerate with `{{BOARD}} init --lead claude`; put project rules in .delegate/lead-policy.md -->

# Delegate to headless workers

Arguments: `$ARGUMENTS`

- A request → start at **Step 1**.
- `review`, or empty while `board list` shows `needs_answer` / `submitted` / `worker_failed` tasks → go to **Step 4**.
- Empty, or "continue" → Step 0 (`board handoff`, then `plan.md`).

Read `{{KIT}}/kit/LEAD.md` (the playbook) and `.delegate/lead-policy.md` (this project's policy), then follow them. `board` = `{{BOARD}}`.

## Claude Code specifics
- Step 1: use plan mode for the plan and wait for approval, unless the user explicitly waived approval (see LEAD.md Step 1).
- Step 2.4: start `board dispatch` with `run_in_background: true`; it exits when the board is empty and the harness notifies you. Do not use `--detach` for this: a detached dispatcher notifies nobody (if you must, also run `board wait` with `run_in_background: true`; being woken is not being done: only its exit 0 means no task is open, 2 is a timeout, 3 means no dispatcher). If a dispatcher is already running (`--watch`), run `board wait` in the background instead.
- Step 3: do not poll; wait for the harness notification.
- Step 3: a PreToolUse hook (`board check-edit`, set by `init` in `.claude/settings.json`) blocks your edits to files in the scope of a running task. Edit elsewhere, or wait for the task; do not work around it with shell commands.
- Run `board` from the project root: the kit path in `board` is relative to it. If a Bash `cd` left the shell in a subfolder, `cd` back first.
