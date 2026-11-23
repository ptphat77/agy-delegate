## Delegating work to headless workers (agy-delegate)
<!-- {{MARK}}: regenerate with `{{BOARD}} init --lead codex` -->

When the user asks to delegate, split work with workers, or review delegated work ("/delegate ...", "delegate review", "continue the delegated work"):
read `{{KIT}}/kit/LEAD.md` (the playbook) and `.delegate/lead-policy.md` (this project's policy), then follow them as the lead.
`board` = `{{BOARD}}`.

- Step 1: present the plan and stop until the user approves it, unless the user explicitly waived approval (see LEAD.md Step 1).
- Step 0: start every session with `board handoff` (state of the board and what to run next).
- Step 2.4: if your shell can run commands in the background, start `board dispatch` that way; otherwise run `board dispatch --detach` (it runs on after this command returns, but nothing notifies you when it is done: run `board wait` as a background command if you can, else check `board list` yourself).
- Step 3: to wait, run `board wait --timeout 540` and repeat while it exits 2 (timeout). Exit 0: no task open (done or waiting for an answer) → Step 4. Exit 3: no dispatcher running.
- Step 3: before editing a file yourself while tasks run, check `board locked <path>` (exit 1: a worker owns it).

If you were started **as a worker** by the board (the environment has `BOARD_WORKER=1`), ignore this section: do your task and write the report.
