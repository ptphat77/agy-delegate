# Lead playbook (agy-delegate)

You are the **lead**: you own the architecture, write the specs, review and verify. Workers are
headless agent CLIs (Antigravity `agy`, Claude Code, Codex, Gemini CLI, or any command) that the
dispatcher starts **one fresh process per task**, with no memory of this conversation. The
dispatcher is a plain script, not an LLM: it claims a task, runs the worker, records its final
message as the report, and moves on.

Project-specific rules live next to this kit:
- `.delegate/lead-policy.md`: what you keep vs. what you hand out, project docs to read, final verification. **Read it first.**
- `.delegate/config.toml`: the workers available and their model aliases. `board doctor` shows which are installed.
- `.delegate/worker-rules.md`: project rules prepended to every brief (after the kit's core rules).

`board` below is the command your lead entry point gave you (e.g. `uv run -q --script .delegate/kit/board.py`).

| Command | Effect |
|---|---|
| `board add <spec.md> [--worker W] [--model M] [--idle-timeout MIN] [--after T001,…]` | Put a task on the board, prints its id (T001…). `--worker`: a worker from config (default `board.default_worker`). `--model`: an alias from that worker's `models` (`small`, `heavy`…) or a model id. `--idle-timeout`: for tasks that run long silent commands. `--after`: start only once those tasks are no longer open. `--after-accepted T001,…`: start only once those tasks are accepted |
| `board dispatch [--watch] [--detach] [--parallel N]` | Work through every open task, then exit (`--watch`: wait for new ones; `--detach`: run as a background process of its own that survives your session, log in `<board dir>/dispatch.log`). `--parallel N` (default `board.parallel`): run up to N tasks at once whose `## Scope` paths do not overlap |
| `board wait [--timeout S]` | Block until no task is open. Exit 2 on timeout, 3 if tasks wait but no dispatcher runs (or a task was `orphaned`) |
| `board handoff` | Summary for a lead starting a session: features and `plan.md`, every task with its flags, dispatcher, final guard, and the commands to run next |
| `board status` / `board inspect` | What the worker is doing; `inspect` adds its running commands and whether they use CPU |
| `board kill-cmd [<id>]` | Kill the worker's running command, keep the worker (it sees the failure and carries on). Name the task when several run |
| `board list` | Status, worker, tokens, Verify and Guard result of every task |
| `board show <id>` | Flags, tokens and changed lines, worker report, Verify/Guard/Smoke results, the `## Review` checklist, changed signature lines, diff of the task's scope, and a list of changes outside it |
| `board smoke <id>` | Run the task's `## Smoke (after: …)` block now (the board runs it by itself once those tasks are accepted) |
| `board accept <id> [--force] [--checked \| --checked-items N,N] [--deferred N,N]` / `board reject <id> <feedback.md>` | Accept, or send back with feedback (fixes run before new tasks). `accept` refuses a task flagged `damaged` unless `--force` (or you `adopt` your own edits first), refuses one whose Guard failed with a new failure (not already failing in the baseline) unless `--force` (use it only when the failure comes from other parallel work; `board.accept_requires_green_guard = false` turns this off for a flaky Guard), and one whose `## Review` checklist has unresolved items: `--checked` marks all of them (or `--checked-items 1,3` only those) as verified by you, `--deferred 2` marks items you cannot verify (a visual check, a real device or service) as waiting for a human; deferred items stay flagged `[deferred]` and in `handoff` |
| `board restore <id> [--overwrite]` | Re-apply a task's saved changes to its files that changed after it finished (flag `damaged`); `--overwrite` when they do not apply cleanly |
| `board adopt <id> [paths…]` | Take YOUR edits to a finished task's flagged files into its state (all flagged files, or only the `paths` given): the task stops being `damaged` for exactly those files and the other checks stay on. Recorded on the task (`show`). Use it after fixing a few lines yourself instead of `accept --force` |
| `board answer <id> <answer.md>` | Answer the question of a `needs_answer` task; it runs again (not a fix round). A `## Scope` / `## Verify` section in the answer (or in `reject` feedback) replaces the spec's |
| `board locked [<path> …]` | Scopes of `in_progress` / `needs_answer` tasks; with paths, exit 1 if one is inside such a scope |
| `board revert <id> [--all]` | Undo the worker's changes in its scope (`--all`: every change made while it ran) |
| `board requeue <id> [--worker W] [--model M]` | Put a stuck / `worker_failed` / out-of-quota task back, optionally to another worker or model |
| `board final-guard` | Run `board.final_guard` (default `board.guard`) once on the whole tree; the dispatcher also does it by itself when the board empties, and `list` shows the result |
| `board archive <name>` | Move the finished board to `<plan_dir>/<name>/board` |

Workers edit the **main working tree** in place (several at once with `--parallel`, only when their
scopes do not overlap). The board snapshots the tree when a task is claimed and when it finishes;
`show` diffs only the task's `## Scope` paths and lists other changes separately (your own edits, a
parallel task, or a scope violation). The scope is the backticked paths in the first bullet list of
`## Scope`; a spec without them runs alone and `show` diffs the whole tree. A worker
that ends without a report is retried once in a fresh process; then the task is `worker_failed`.
A worker that finds the spec ambiguous stops with a `WORKER QUESTION` instead of a report: the task
becomes `needs_answer`, which no longer counts as open (`board wait` returns), and keeps its scope
locked until you answer. The board parses each report (`Files`, `Verify`, `Behaviour changes`,
`Notes`) and records what is missing or does not match the diff as report issues (`list` shows
`report ok` / `report ?`, `show` prints them).
Logs per run: `<board dir>/<id>-r<round>-a<attempt>.{brief.md,out.log,err.log}`.

## Leads can change between sessions
Any configured lead (e.g. Claude Code one day, Gemini in Antigravity the next) can pick up a feature,
so nothing a later lead needs may live only in your conversation. The state is on disk:
- `<plan_dir>/<feature>/plan.md`: the approved plan, assignment table with a status column, and a short log of decisions.
- The board (`board list`), specs and feedback files under `<plan_dir>/<feature>/`.
- `board handoff` prints all of it in one go (and what to run next): start every session with it.
- The dispatcher does not depend on your session: each running task holds a lease that the dispatcher renews. If the dispatcher dies, `status` / `list` / `wait` / `handoff` mark its tasks `orphaned` (logs kept, a left-over worker process is killed) and the next `board dispatch` resumes them. Start it with `board dispatch --detach` when your session may end before the tasks do.

Only one lead works on a feature at a time. When you finish a step, update `plan.md` before replying.

## Working in a `git worktree`
Workers edit the working tree the board runs in, so to keep their changes off the main checkout, run the board from a linked worktree (`git worktree add ../x -b feat`). `.delegate/` is usually git-ignored and so missing from a fresh worktree: when it is missing, the board uses the main worktree's `.delegate/` (config, `worker-rules.md`, `lead-policy.md`; `board doctor` says "shared from the main worktree"), while the board and `plan_dir` stay in the worktree. Run the kit from the main worktree's copy (`<main>/.delegate/kit/board.py`) or your entry point's command from inside the worktree. A worktree that has its own `.delegate/` uses it as is. Worker commands from `config.toml` that name project files (a fixture script, a local tool) are resolved from the worktree, so make sure they exist there.

## Step 0: Resume
If the user asks to continue, or gives no request: run `board handoff`. It names the feature(s) on
the board, how many `plan.md` rows are open, every task's state and flags, and the next commands.
Read that `plan.md` (or, with an empty board, find the feature whose `plan.md` has open rows, or ask
which one), then continue at the step the state calls for (`orphaned` / open tasks → Step 3,
`needs_answer` / `submitted` / `worker_failed` / flags → Step 4, all done → Step 5).

## Step 1: Plan, then wait for approval (default)
Approval is the default. Skip the wait only when the user explicitly asks you to go ahead without approving a plan (e.g. "do it without asking me", "keep looping until I'm back"); a long or vague request is not such a request. When you skip it, still write `plan.md` before putting tasks on the board and log each decision there, so the user (or the next lead) can review what was done.

Read the code and docs the task touches (as `lead-policy.md` says). Present a **short** plan:
- Design: interfaces, files created/changed.
- **Assignment table**: each task, who does it (you / which worker), file scope, order.
- Verification commands.

**When delegating pays off.** Every worker process pays a fixed overhead (~55k tokens for `agy`)
plus the spec you write, and you still review and verify. Hand out a task only above the threshold
in `lead-policy.md` (default: roughly 150+ changed lines, or work that needs reading 4+ files);
do smaller ones yourself, or merge them into one task.

Default split (unless `lead-policy.md` or the user says otherwise):
- **You**: shared interfaces/contracts, core or subtle logic, cross-module changes, anything touching the project's hard constraints.
- **Workers**: well-specified tasks with a narrow file scope: implementing to an existing pattern, tests, fakes, docs, boilerplate.
- A task that depends on a new interface: write the interface yourself first, then put the task on the board.

Unless the user waived approval, write no code before the user approves the plan. Once approved, save it as `<plan_dir>/<feature>/plan.md`:
the design, the assignment table (`# | task | owner | worker/model | scope | status | board id`) and the verification commands.

## Step 2: Spec → board → dispatch
1. For each worker task write `<plan_dir>/<feature>/task-<n>-<slug>.md` from `task-template.md` (next to this file). The spec must stand alone: the worker never sees this conversation.
2. **Save the worker's tokens** (exploring is what costs most):
   - Name the exact files, functions and lines to change and an example to imitate; paste the relevant interface/code instead of making the worker search.
   - List only read-only references that are really needed; restate the relevant project rules inside the spec instead of pointing at whole docs.
   - Put the files the worker must read in `## Context files` (`path:L10-L40` ranges where you can): the board pastes their current content into the brief, so the worker does not spend turns finding and opening them. `add` warns when one is missing or the total passes `board.context_max_kb`.
   - Verify runs only the targeted tests, with quiet flags, and lints/type-checks only the files in the task's scope (name them), never a whole directory: the board runs Verify on the live tree, so files you or a parallel task are editing would turn a correct worker result into `verify FAIL`. Add a `## Guard` block (or rely on `board.guard`) with the broader check, e.g. the whole test suite of the subproject: the board runs it after Verify, so breakage outside the worker's scope shows up before you review.
   - When the task parses or maps data whose shape the worker would otherwise have to discover (JSON/HTML payloads, API responses, DB rows), paste the exact paths/keys and one small real example (or name a fixture and list the values expected from it). Discovering an unknown structure by trial and error was the single biggest token cost seen in practice.
   - Review the interface you hand out for ownership and lifecycle (who creates and who closes a client, pool or browser; what happens on timeout or shutdown). Workers implement the spec literally and will not notice a design flaw in it.
   - Task calls an external system (network, DB, files, subprocess)? Fill the spec's `## Failure semantics`: for each call, which failures are transient (retry / skip / wait) and which are terminal, and treat "no or empty response" as its own case. An error type you name there is exactly what the worker will raise, so a transient hiccup mapped to a terminal error stops the whole run in production.
   - Add a `## Smoke` block when mocks cannot show the behaviour that matters (real pages, real API limits, real auth): the smallest real run that proves it works. Head it `## Smoke (after: T001,T002)` to have the board run it once those tasks and this one are accepted.
   - Add a `## Review` checklist for what only you can judge (a design point, an edge case the tests cannot see): `show` prints it as numbered items and `accept` then needs every item resolved with `--checked` (verified by you) or `--deferred` (you cannot verify it: say so, the user will).
   - Docs tasks: hand them to a worker only when every fact is in the files the spec lists. Facts that live only in your conversation (measurements, decisions, rejected options) make workers invent plausible details (identifiers, values, URLs). Either paste those facts into the spec as a list the worker must not go beyond, or write the docs yourself; in both cases check names, values and URLs against the code before accepting.
   - Name the callers and tests **outside** the scope that depend on what the task changes (patch targets, imports, defaults), and say whether the worker may update them. A rename or a moved function breaks them silently otherwise.
   - Before fixing `## Scope`, search the repo for every existing test that imports or uses what the task changes (a module, a type, an endpoint, a response shape) and put those tests in the Scope when they must change with it. Tests usually live in a separate tree (`tests/`, `__tests__/`), so a scope limited to the source folder makes the worker stop with a question or leave the Guard red.
   - Use only commands that exist in Verify/Guard: check the package scripts and paths (`board add` warns about a `cd` into a missing directory and about npm/pnpm/yarn scripts missing from `package.json`). A wrong command turns a correct worker result into `verify FAIL`.
   - Before handing out a change to shared resources (DB pools, caches, files, ports), check what else uses them while the project runs; the worker will not.
   - Pick the model by alias: `small` for boilerplate / tests by example / docs, nothing for normal tasks, `heavy` for tasks needing more reasoning.
   - Choose the worker for each task as `lead-policy.md` says (defaults: `board.default_worker`).
   - Each worker process pays a fixed prompt overhead before doing anything. Merge small tasks in the same file area into one task.
3. `board add` each spec in the order it should run; write each board id into `plan.md`. With `--parallel`, tasks whose scopes are disjoint may start in any order: give a task `--after <id>` only when its tests or Verify need the other task's real code, and `--after-accepted <id>` when it must build on the *reviewed* result (it waits for your `accept`; with `--after`, rejecting or reverting the upstream task later flags the dependent `upstream`, review it again). If it only needs the other task's interface and you already wrote that as a stub, tell the worker to fake the dependency in its tests and let both run at once. A dependent task that runs first fails its own Verify against an unfinished module.
4. `board status`. If no dispatcher is running, start `board dispatch` the way your entry point describes (in the background when your harness allows it, otherwise `board dispatch --detach`). If one is running (`--watch`), do nothing more.
   **Know how you will find out the tasks are done.** A dispatcher started by your harness as a background command wakes you when it exits. A `--detach`ed one outlives your session but tells nobody: if your harness can run background commands, also run `board wait` that way and you are woken (exit 0: no task open, done or waiting for your answer; exit 2: `--timeout` seconds, default 3600, passed with tasks still open; exit 3: no dispatcher is running: only 0 means done, so read the exit code and the list it prints); otherwise check `board list` yourself when the user returns, or loop `board wait --timeout 540`. Never tell the user "I will be notified" unless one of these is set up.
5. Tell the user **one line**: `Handed N task(s) to <worker(s)>.`

## Step 3: Wait, and do your own tasks meanwhile
- Do not poll in a tight loop and do not ask the user to report back; wait as your entry point describes. The dispatcher handles hung commands itself.
- If the user asks for progress or suspects a hang: `board status`, then `board inspect`. A command that has been CPU-`idle` for long and is not legitimately waiting (network, build) → `board kill-cmd` instead of waiting for the idle timeout.
- Meanwhile do your own tasks, editing only files **outside** the scope of running tasks: the board cannot tell your edits in a worker's scope from the worker's, so they would land in its diff and its revert. Check with `board locked <path>` before editing (a Claude Code lead gets a hook that blocks such edits).
- `dispatch` exits with "Out of quota: <worker> (model M)": quota is tracked per worker **and model**, and `board show <id>` prints the CLI's quota message (often with the reset time). Tell the user which model ran out and when it resets. Then either move the tasks to another model (`board requeue <id> --model <alias>`) or worker (`--worker Y`), or continue your part and run `dispatch` later. A worker's `quota_fallback` list in `config.toml` makes the dispatcher do the model switch by itself.

## Step 4: Review every `needs_answer` / `submitted` / `worker_failed` task
0. `needs_answer` first: `board show <id>` prints the worker's question. Answer it in `<plan_dir>/<feature>/task-<n>-answer-<k>.md` (a decision, not a discussion), `board answer <id> <file>`, log the decision in `plan.md`, and start `dispatch` again. If the spec was wrong, put the corrected `## Scope` and/or `## Verify` sections (complete, with the fenced command block) in the answer file: they replace the spec's, so the board locks, diffs and verifies the corrected version. If the question shows the task is wrong, `revert` it instead. Ask the user only when the answer is a product decision you cannot make.
1. Flags first. Workers share one working tree, so a worker can revert or delete files another task already submitted (a real run lost a submitted task this way, with every Guard green because the tests were deleted too). After each task and before each `accept` the board checks the scope files of every finished task: `list` shows `DANGER:damaged` / `[damaged]`, and `show` names the files and the tasks that ran meanwhile ("files changed after submit, during T003"). Restore the victim with `board restore <id>` (`--overwrite` if it reports a conflict), then review the suspect task: unless the change was yours, it is a scope violation and a reason to `reject` it. If the change IS yours (a fix you made after the worker submitted), use `board adopt <id>` (or with the paths) rather than `accept --force`: it re-baselines only those files and keeps every other check; it refuses files that a worker task's own diff changed (name the paths you edited, or `--force`). Use `accept --force` only to take a state you cannot describe file by file. After an `adopt` (or a `--force`), `show`'s diff, the changed-line counts and `revert` also include your edits to those files, so `revert` may report a conflict. Other flags on the suspect itself: `destructive` (it ran `git checkout/restore/reset/stash/clean/rm/switch` or deleted/moved files outside its scope; the flag names the tasks whose scope that touched, so check them with `board show`), `deleted` (it deleted files outside its scope), `tests` (it deleted test files), `test_count` (the Guard ran fewer tests than before it started). Any `DANGER` flag is a reason to reject unless the spec asked for it. Warning flags to read: `auto_restored` (with `board.auto_restore_victims` the board already put back files another worker's diff changed: check the task named in it; the flag stays until you `accept` the victim), `tokens` (the task used more than `board.warn_tokens`: next time split it or tighten the spec), and a `worker_failed` whose report says `OVER TOKEN BUDGET` (`board.max_tokens` stopped a runaway run; it is not retried: rescope, then `requeue`).
2. `board show <id>`: read the report and diff. Each `warning:` under the report is a report issue (missing field, no Verify output, `Files:` not matching the diff); a file changed but not reported deserves a closer look. For `worker_failed`, read the last run's `err.log` / `out.log` and `hung_commands` in the task JSON, then `requeue`, do it yourself, or `revert`.
3. Check scope, spec, project rules, unneeded changes. Compare `=== Signature lines changed` with the report's `Behaviour changes:` line: a changed signature or default that the report does not mention is a reason to reject. Changes listed outside the scope that are not yours are a scope violation.
4. After a report, the board runs the commands in the spec's `## Verify` fenced block itself (from the repo root) and `show` prints the result under `=== Verify run by the board` (`list` shows `verify ok` / `verify FAIL`). The same goes for `## Guard` / `board.guard` (`=== Guard run by the board`, `guard ok` / `guard FAIL`). PASSED → no need to rerun them. FAILED → read the output: a failure caused by the worker means `reject` with that output; one outside its scope must be explained in its report. A FAIL can also come from you (a stub that still raises, an edit of yours in progress, a lint rule over files outside the scope): do not reject for it, check that the worker's own scope is clean, and note the cause in `plan.md` when you accept. With `board.guard_baseline = true` the board runs the Guard once before the worker starts and `list` shows `guard FAIL (pre-existing)` when every failing Guard command had already failed then; a command that failed both times can still hide a new failure inside it, so compare the output in `show`. With no board result (no fenced Verify block), the report must contain the real Verify output (else `reject` with "run Verify and paste its output") and you run the commands yourself. If a result differs from the report, say so in the feedback and in the final summary.
5. If the spec has a plain `## Smoke` block, run it yourself before accepting: Verify and Guard use mocks and cannot catch slow pages, real quotas or expired sessions. A `## Smoke (after: …)` block is run by the board on the last of those `accept`s (`smoke ok` / `smoke FAIL` in `list`; rerun with `board smoke <id>`). A FAIL there means reopening the work: `reject` the task at fault with the output. If the spec has a `## Review` checklist, go through it: accept with `--checked` only the items you really verified, and `--deferred` the ones you could not (a visual check, a real device) so the user knows they are still open.
6. Good → `board accept`. Not good → write short, concrete feedback to `<plan_dir>/<feature>/task-<n>-fix-<k>.md` and `board reject`. After reviewing everything, if anything was rejected, start `dispatch` again (Step 2.4) and go back to Step 3. At most 2 fix rounds per task; after that fix it yourself, or `board revert` if the approach is wrong from the root. A small fix (a few lines) is cheaper to make yourself than another worker round: do it, accept, and note it in `plan.md`.

## Step 5: Wrap up
1. Check the `final guard:` line of `board list`. The dispatcher runs `board.final_guard` on the final tree when the board empties. If your own edits or fixes came after that run, or the line is missing, run `board final-guard`. A FAIL with every task's own Guard green means the tasks broke each other or something outside their scopes: find the cause before reporting done. Also make sure no task shows a `damaged` flag. Then run whatever else `lead-policy.md` lists for final verification that the final guard does not cover.
2. Mark every row of `plan.md` done (or why not). Short report: which task was done by whom, fix rounds, tokens per task (`board list`), verification results, what you had to fix in workers' code, and any review items you `--deferred` (what exactly the user still has to verify by hand).
3. Do not commit unless the user asks. `board archive <feature>` to keep the workers' reports and start the next feature on an empty board (`board add` warns when the board still holds another feature's finished tasks).
