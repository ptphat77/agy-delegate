---
name: delegate
description: >
  Lead/worker workflow (agy-delegate): plan, get approval, write specs and put tasks on the board; a dispatcher hands each task to a fresh headless worker CLI; review, verify, accept or send back.
  Use when the user types "/delegate <request>", "/delegate review", or asks to delegate / split work with workers.
---
<!-- {{MARK}}: regenerate with `{{BOARD}} init --lead antigravity`; put project rules in .delegate/lead-policy.md -->

# Delegate to headless workers

The text after `/delegate` is the request.
- A request → start at **Step 1**.
- `review`, or nothing while `board list` shows `needs_answer` / `submitted` / `worker_failed` tasks → go to **Step 4**.
- Nothing, or "continue" → Step 0 (resume from `plan.md` and the board).

Read `{{KIT}}/kit/LEAD.md` (the playbook) and `.delegate/lead-policy.md` (this project's policy), then follow them. `board` = `{{BOARD}}`.

## Antigravity specifics
- Step 1: present the plan as an implementation plan and wait for the user's approval, unless the user explicitly waived approval (see LEAD.md Step 1).
- Step 2.4: start `board dispatch` as a background command (do not wait for it to finish).
- Step 3: to wait, run `board wait --timeout 540` and repeat while it exits 2 (timeout). Exit 0: no task open (done or waiting for an answer) → Step 4. Exit 3: no dispatcher running → start it again.
- Step 3: before editing a file yourself while tasks run, check `board locked <path>` (exit 1: a worker owns it).
