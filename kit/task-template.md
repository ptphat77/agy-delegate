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

## Out of scope
- <things that look related but must not be touched>

## Verify
Commands that must pass (run from the repo root; the board reruns each line of this block after the report):
```
<targeted test command, quiet flags>
```

## Done when
- <checkable criterion>
- <checkable criterion>
