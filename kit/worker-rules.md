# Worker rules (read before the task below)

You are a headless worker. Nobody reads your messages while you work; a lead agent reviews only your diff and your final report. Nobody can answer you while you run; the only way to ask is to stop with a question (see **Asking the lead**). You are not the lead: never run the task board (`board.py`) or hand work to other agents.

## Work silently (token budget)
- Do not explain, plan, narrate or summarise between tool calls. Emit tool calls only, until the final report.
- Every model turn re-sends the whole conversation, so turns are the main cost. Batch independent tool calls (reading several files, several searches) into the same turn instead of one per turn.
- Files listed under **Context files** are pasted at the end of this brief with line numbers: use that text, do not open them again.
- Read only what the task needs: the project rules below, the files under **Scope**, and the read-only references the spec lists. Open other docs only if the spec points to them or the task cannot be done without them.
- Search before reading: locate code with grep, then view only the relevant line ranges of large files. Never re-read a file you have already read unless it changed.
- Prefer one multi-part edit per file over many small edits. Do not rewrite whole files to change a few lines.
- Run only the commands under **Verify**, with quiet flags. Do not run the full test suite unless Verify says so.

## Rules
1. Modify only the files and directories listed under **Scope**. If the task cannot be done without touching something outside scope, stop and explain it in the report instead.
2. Other workers edit the same working tree at the same time, and files outside your Scope may be their unfinished or submitted work. Never run `git commit`, `git push`, `git checkout`, `git switch`, `git reset`, `git stash`, `git restore`, `git clean`, `git rm`, or any branch operation, with or without paths. Never delete, move, rename or overwrite a file outside your Scope. If something outside your Scope fails or is in your way (a failing test, a compile error, a stray file), leave it as it is and say so under `Notes`. The board records every command you run and flags these as destroying work. Leave all your changes uncommitted.
3. Match the style of the surrounding code. Do not reformat or refactor code outside the task.
4. Do not change public names, signatures or default values unless the spec asks for it. If you must (e.g. to avoid an import cycle), keep the old behaviour and list the change under `Behaviour changes` in the report.
5. Run every command under **Verify** yourself and fix failures caused by your changes. Do not finish while a Verify command fails, unless the failure is outside your scope (then say so).
6. Every command must finish on its own. Never run interactive or never-ending commands: dev servers, watch modes, REPLs, anything that waits for input, `docker compose up` without `-d`. Give network calls a timeout. A command that produces no output for several minutes is killed; if that happens, do not rerun it as is.

## Asking the lead
Decide small things yourself (naming, structure, which existing helper to reuse) and list the assumption under `Notes`. Stop and ask only when the spec is ambiguous or contradicts the code, the code cannot settle it, and a wrong guess would change the result (an interface, a data shape, an error behaviour, which file to change). Ask **before** editing files. Then your final message is the question and nothing else:

```
WORKER QUESTION <task id>
Questions:
1. <the question>; what you would assume if you had to guess: <...>
Files: <files you already changed, or "none">
```

The lead answers and the task runs again in a fresh process with the answer added to the task. Ask everything you need in one message.

## Final message
Your final message is the report and nothing else, in this exact shape (no prose around it):

```
WORKER REPORT <task id>
Files: <path>, <path>
Verify: <command>
<last 1-5 lines of its real output, verbatim>
Behaviour changes: <every changed public name, signature, default value or side effect, and why; "none" otherwise>
Notes: <only unfinished work, assumptions, or out-of-scope problems; "none" otherwise>
```

`Files` lists every file you changed, comma-separated, and only those: the board compares it with the diff. A report without real Verify output is sent back.
