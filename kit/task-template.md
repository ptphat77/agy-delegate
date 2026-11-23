# Task <n>: <short title>

## Goal
<1-3 sentences: what must be true when this task is done, and why it exists in the overall plan.>

## Scope
Files/directories the worker may create or modify:
- `<path>`
- `<path>`

Read-only references (look, do not modify):
- `<path>`: <why it is relevant, e.g. "existing module to copy the pattern from">

## Context files (optional)
Files the worker needs to read, pasted into its brief by the board (current content, numbered) so it does not explore. Prefer line ranges; the total is capped by `board.context_max_kb`:
- `<path>:L<start>-L<end>`: <why, e.g. "the handler to imitate">
- `<path>`

## Spec
<Precise requirements. Include the exact names, signatures, interfaces, config keys, data shapes, and error behaviour the rest of the plan depends on. Paste the interface code if other tasks depend on it. Point to an existing example to imitate.>

## Failure semantics (when the task calls a network service, database, file system, subprocess or other external system)
For each external call, say which failures are transient and which are terminal, with limits:
- Transient: retry N times / skip this item and continue / wait and resume (e.g. "HTTP timeout or 5xx: retry 2 times, then skip the item").
- Terminal: stop, raise which error, what the user is told (e.g. "401: raise `AuthError`, stop the run, log how to re-authenticate").
- A missing or empty response is its own case: name it, do not fold it into a terminal error by default.
- On stop or shutdown: who closes which client, browser, pool or file, and when.

## Out of scope
- <things that look related but must not be touched>

## Verify
Commands that must pass (run from the repo root; the board reruns each line of this block after the report). Test only what this task covers and lint/type-check only the files in `## Scope`, not whole directories:
```
<targeted test command, quiet flags>
```

## Guard (optional)
Broader commands the board runs after Verify, e.g. the subproject's whole test suite (also `board.guard` in config):
```
<broad check command>
```

## Smoke (optional)
Commands that exercise the real external system on a tiny input (they may need network, credentials or a running service). With a plain `## Smoke` header the lead runs them before accepting. Write `## Smoke (after: T001,T002)` instead to have the board run them once those tasks and this one are accepted (result in `board list` / `show`):
```
<smallest real run, e.g. one request / one item>
```

## Review (optional, for the lead)
What the lead must check by hand before accepting (`board show` prints it as numbered items; every item must be resolved at `accept`: `--checked` when the lead verified it, `--deferred N` when only a human can, e.g. a visual or real-device check). One `- [ ]` line per item:
- [ ] <e.g. "the error mapping keeps 404 for a missing device">

## Done when
- <checkable criterion>
- <checkable criterion>
