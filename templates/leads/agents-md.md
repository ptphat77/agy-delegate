## Delegating work to headless workers (agy-delegate)
<!-- {{MARK}}: regenerate with `{{BOARD}} init --lead codex` -->

When the user asks to delegate, split work with workers, or review delegated work ("/delegate ...", "delegate review", "continue the delegated work"):
read `{{KIT}}/kit/LEAD.md` (the playbook) and `.delegate/lead-policy.md` (this project's policy), then follow them as the lead.
`board` = `{{BOARD}}`.

- Step 1: present the plan and stop until the user approves it, unless the user explicitly waived approval (see LEAD.md Step 1).
- Step 2.4: if your shell can run commands in the background, start `board dispatch` that way; otherwise ask the user to run `board dispatch --watch` in a separate terminal.
- Step 3: to wait, run `board wait --timeout 540` and repeat while it exits 2 (timeout). Exit 0: all tasks done → Step 4. Exit 3: no dispatcher running.

If you were started **as a worker** by the board (the environment has `BOARD_WORKER=1`), ignore this section: do your task and write the report.
