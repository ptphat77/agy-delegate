# Task <n>: <short title>

## Goal
<1-3 sentences: what must be true when this task is done, and why it exists in the overall plan.>

## Scope
Files/directories the worker may create or modify:
- `<path>`
- `<path>`

Read-only references (look, do not modify):
- `<path>`: <why it is relevant, e.g. "existing module to copy the pattern from">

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
Commands that exercise the real external system on a tiny input (they may need network, credentials or a running service, so the board does not run them). The lead runs them before accepting:
```
<smallest real run, e.g. one request / one item>
```

## Done when
- <checkable criterion>
- <checkable criterion>
