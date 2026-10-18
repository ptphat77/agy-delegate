# Lead policy for this project
<!-- Read by whichever agent leads, together with the kit's LEAD.md. -->

## Docs to read before planning
- <e.g. `docs/ARCHITECTURE.md` for structure, `docs/RULES.md` for coding rules>

## Keep for the lead (never hand to a worker)
- Shared interfaces / contracts, composition root, migrations.
- <anything touching the project's hard constraints>

## Good worker tasks
- Implementing to an existing pattern with a narrow file scope, tests, fakes, docs, boilerplate.

## Worker choice
- Default worker: see `board.default_worker` in `config.toml`.
- <e.g. "use `claude --model small` for test-writing, `agy` for everything else">

## Final verification (Step 5)
```
<full check commands, e.g. lint + type check + test suite>
```
