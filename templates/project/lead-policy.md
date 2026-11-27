# Lead policy for this project
<!-- Read by whichever agent leads, together with the kit's LEAD.md. -->

## Docs to read before planning
- <e.g. `docs/ARCHITECTURE.md` for structure, `docs/RULES.md` for coding rules>

## Keep for the lead (never hand to a worker)
- Shared interfaces / contracts, composition root, migrations.
- <anything touching the project's hard constraints>

## Good worker tasks
- Implementing to an existing pattern with a narrow file scope, tests, fakes, docs, boilerplate.

## Delegation threshold
- Hand a task to a worker only when it is roughly 150+ changed lines or needs reading 4+ files; do smaller work yourself.
- <project-specific exceptions>

## Worker choice
- Default worker: see `board.default_worker` in `config.toml`.
- <e.g. "use `agy --model small` for test-writing/boilerplate, `agy --model default` for complex tasks">

## Guard per subproject
- <e.g. a spec touching `backend/` gets `## Guard` with `cd backend; uv run pytest -q`>

## Final verification (Step 5)
<!-- Put the commands the board can run in `board.final_guard` (config.toml): the dispatcher runs them
     when the board empties and `board list` shows the result. List here only what it cannot run. -->
```
<full check commands, e.g. lint + type check + test suite>
```
