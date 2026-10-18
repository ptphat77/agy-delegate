---
name: worker
description: >
  Start the agy-delegate dispatcher so every task on the board is handed to a fresh headless worker, until the user stops it.
  Use when the user types "/worker", "run the board", or "work the tasks".
---
<!-- {{MARK}}: regenerate with `{{BOARD}} init --lead antigravity` -->

# Start the dispatcher

You do **not** do the tasks yourself.

1. Run `{{BOARD}} status`. If it prints `dispatcher: running`, tell the user "Dispatcher is already running." and **stop**.
2. Run `{{BOARD}} dispatch --watch` as a background command (do not wait for it).
3. Tell the user one line: "Dispatcher started. Progress: `{{BOARD}} list`." and **stop**.

Do not read specs, edit code, or touch tasks on the board.
