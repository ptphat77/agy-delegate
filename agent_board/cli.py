"""Command line of the board. See README.md for the workflow."""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import drivers, install
from .dispatch import (Dispatcher, commands, dispatcher_state, failed_commands, final_guard_state, fmt, kill_procs,
                       preexisting_failures, reap_orphans, requeue_orphans, run_commands, run_final_guard, slots, verify_commands)
from .project import KIT_DIR, Project, load
from .store import (ACCEPTED, CHANGES_REQUESTED, CLAIMABLE, DAMAGE_CHECKED, LOCKING, NEEDS_ANSWER, OPEN, ORPHANED, PENDING,
                    REVERTED, SUBMITTED, WORKER_FAILED, Store, context_files, render_context, review_checklist,
                    smoke_after, check_damage, destructive_commands, flag, now, parse_indexes, replace_sections,
                    review_items, scope_pathspec, scope_paths, scopes_overlap, section_commands, set_flags)

# A line declaring a function or class (Python, JS/TS): changing one changes a public API
SIGNATURE = re.compile(r"^\s*((async\s+)?def |class |(export\s+)?(default\s+)?(async\s+)?function |export\s+(const|class) )")

USAGE = """\
lead:
  board add <spec.md> [--worker W] [--model M] [--title T] [--idle-timeout MIN] [--after T001,T002]
            [--after-accepted T001]
  board dispatch [--watch] [--detach] [--parallel N] [--task-timeout MIN] [--idle-timeout MIN]
  board handoff                     summary for the next lead: features, tasks, flags, what to run next
  board wait [--timeout S]          block until no task is open (or no dispatcher is running)
  board list | show <id> | accept <id> [--force] [--checked | --checked-items N,N] [--deferred N,N]
  board reject <id> <feedback.md> | revert <id> [--all]
  board restore <id> [--overwrite]  re-apply a task's changes to its files that another task changed/deleted
  board adopt <id> [paths ...]      take YOUR edits to a finished task's flagged files into its state (then accept)
  board requeue <id> [--worker W] [--model M]
  board answer <id> <answer.md>     answer a worker's question (needs_answer); the task runs again
                                    (a `## Scope` / `## Verify` section in answer or feedback replaces the spec's)
  board locked [<path> ...]         scopes of running tasks; exit 1 if a path is in one
  board final-guard                 run board.final_guard (default board.guard) on the whole tree now
  board smoke <id>                  run the task's `## Smoke (after: ...)` block now
  board status | inspect | kill-cmd [<id>]
  board archive <name>              move the board to <plan_dir>/<name>/board when a feature is done
setup:
  board init [project] [--lead claude|antigravity|codex|gemini ...] [--worker W] [--mode vendor|link]
  board doctor                      config, workers found, board dir ignored?
  board check-edit                  PreToolUse hook for a Claude Code lead: blocks edits in locked scopes
  board check-command               PreToolUse hook for a Claude Code worker: blocks destructive commands
"""


def lead_only(command: str) -> None:
    if os.environ.get("BOARD_WORKER"):
        raise SystemExit(f"`board {command}` is for the lead. You are a worker: finish your task and report.")


# ---------------------------------------------------------------- lead commands

def cmd_add(project: Project, store: Store, args: argparse.Namespace) -> None:
    spec_file = Path(args.spec)
    spec = spec_file.read_text(encoding="utf-8-sig")
    worker = args.worker or project.board["default_worker"]
    driver = drivers.make(worker, project.worker_conf(worker))
    if not driver.executable():
        print(f"warning: worker '{worker}' not found on this machine ({driver.install_hint})", file=sys.stderr)
    title = args.title or spec.splitlines()[0].lstrip("# ").strip()
    missing = [name for name in ("Scope", "Out of scope", "Verify")
               if not re.search(rf"^##\s+{name}\s*$", spec, re.M | re.I)]
    if missing:
        print(f"warning: spec has no {', '.join('## ' + m for m in missing)} section (see kit/task-template.md)",
              file=sys.stderr)
    elif not verify_commands(spec):
        print("warning: ## Verify has no fenced command block, so the board cannot run it", file=sys.stderr)
    if not scope_paths(spec):
        print("warning: ## Scope names no `path` in its first bullet list, so this task never runs in parallel "
              "and `show` diffs the whole tree", file=sys.stderr)
    for problem in command_problems(project.root, [*verify_commands(spec), *section_commands(spec, "Guard")]):
        print(f"warning: {problem}", file=sys.stderr)
    if items := context_files(spec):
        for problem in render_context(project.root, items, project.board.get("context_max_kb", 64))[1]:
            print(f"warning: {problem}", file=sys.stderr)
    tasks = store.all()
    if stale := stale_board_hint(tasks, spec_file):
        print(f"warning: {stale}", file=sys.stderr)
    known = {t["id"] for t in tasks}
    ids = lambda text: [a.strip().upper() for a in (text or "").split(",") if a.strip()]
    after, after_accepted = ids(args.after), ids(args.after_accepted)
    for option, deps in (("--after", after), ("--after-accepted", after_accepted)):
        if unknown := [a for a in deps if a not in known]:
            raise SystemExit(f"{option}: no task {', '.join(unknown)}")
    existing = [int(t.lstrip("T")) for t in known]
    task_id = f"T{max(existing, default=0) + 1:03d}"
    if (smoke := smoke_after(spec)) is not None:
        if unknown := [a for a in smoke if a not in known and a != task_id]:
            print(f"warning: ## Smoke (after: ...) names unknown task(s) {', '.join(unknown)}", file=sys.stderr)
        if not section_commands(spec, "Smoke"):
            print("warning: ## Smoke (after: ...) has no fenced command block, so the board cannot run it",
                  file=sys.stderr)
    store.save({
        "id": task_id, "title": title, "spec_file": str(spec_file.resolve()), "spec": spec, "worker": worker,
        "model": args.model, "idle_timeout": args.idle_timeout, "after": after, "status": PENDING,
        **({"after_accepted": after_accepted} if after_accepted else {}),
        "created": now(), "feedback": [], "reports": [],
    })
    print(task_id)


def command_problems(root: Path, lines: list[str]) -> list[str]:
    """Static checks of Verify/Guard lines that would fail for reasons unrelated to the worker:
    a `cd` into a directory that does not exist, or a package-manager script (`npm run x`,
    `npm test`, `pnpm x`, `yarn x`) missing from that directory's package.json."""
    problems: list[str] = []
    for line in lines:
        cwd = root
        for part in re.split(r"\s*(?:;|&&)\s*", line):
            words = part.split()
            if not words:
                continue
            if words[0] == "cd" and len(words) > 1:
                target = (cwd / words[1].strip("'\"")).resolve()
                if not target.is_dir():
                    problems.append(f"`{line}`: directory {words[1]} does not exist")
                    break
                cwd = target
                continue
            script = None
            if words[0] in ("npm", "pnpm", "yarn") and len(words) > 2 and words[1] in ("run", "run-script"):
                script = words[2]
            elif words[0] == "npm" and len(words) > 1 and words[1] in ("test", "start"):
                script = words[1]
            elif (words[0] in ("pnpm", "yarn") and len(words) > 1 and not words[1].startswith("-")
                  and words[1] not in ("install", "add", "remove", "exec", "dlx", "run", "why", "list")):
                script = words[1]
            if not script:
                continue
            manifest = cwd / "package.json"
            try:
                scripts = json.loads(manifest.read_text(encoding="utf-8-sig")).get("scripts") or {}
            except (OSError, ValueError):
                continue
            if script not in scripts:
                rel = manifest.relative_to(root).as_posix() if manifest.is_relative_to(root) else str(manifest)
                problems.append(f"`{line}`: {rel} has no script `{script}` "
                                f"(scripts: {', '.join(sorted(scripts)) or 'none'})")
    return problems


def stale_board_hint(tasks: list[dict], spec_file: Path) -> str | None:
    """When every task on the board is finished and came from another plan folder, the lead is
    probably starting a new feature on the previous feature's board."""
    if not tasks or any(t["status"] in (*OPEN, NEEDS_ANSWER, ORPHANED) for t in tasks):
        return None
    folder = spec_file.resolve().parent
    others = {Path(t["spec_file"]).resolve().parent for t in tasks if t.get("spec_file")}
    if others and folder not in others:
        names = ", ".join(sorted(p.name for p in others))
        return (f"the board holds only finished tasks from another plan folder ({names}); "
                "archive them first with `board archive <name>` so this feature starts on a clean board")
    return None


def cmd_dispatch(project: Project, store: Store, args: argparse.Namespace) -> None:
    if not store.board_ignored():
        raise SystemExit(f"{project.board['dir']} is not git-ignored, so worker diffs would include the board. "
                         "Add it to .gitignore (board init does this).")
    if dispatcher_state(store):
        raise SystemExit("Another dispatcher is already running (see `board status`).")
    if args.detach:
        detach_dispatcher(project, store, args)
        return
    reap_orphans(store)
    if resumed := requeue_orphans(store):
        print(f"{now()} resuming orphaned task(s) {', '.join(resumed)} (their dispatcher had died)", flush=True)
    dispatcher = Dispatcher(project, store, args.task_timeout or project.board["task_timeout"],
                            args.idle_timeout or project.board["idle_timeout"],
                            args.parallel or project.board.get("parallel", 1))
    for task in store.all():  # fail before claiming anything if a needed worker CLI is missing
        if task["status"] in OPEN:
            dispatcher.worker(task)
    exhausted = dispatcher.loop(args.watch)
    waiting = {dispatcher.quota_key(t) for t in store.all() if t["status"] in CLAIMABLE}
    exhausted = [key for key in exhausted if key in waiting]  # a fallback model may have taken over
    cmd_list(project, store, args)
    if exhausted:
        raise SystemExit(f"Out of quota: {'; '.join(exhausted)}. Their tasks wait: run dispatch again later, "
                         "or `board requeue <id> --model <alias>` / `--worker <name>`.")


def detach_dispatcher(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Start the dispatcher as a process of its own, detached from this shell and the lead's
    session (closing either does not stop it); output goes to <board>/dispatch.log."""
    argv = [sys.executable, str(KIT_DIR / "board.py"), "dispatch"]
    if args.watch:
        argv.append("--watch")
    for option, value in (("--parallel", args.parallel), ("--task-timeout", args.task_timeout),
                          ("--idle-timeout", args.idle_timeout)):
        if value:
            argv += [option, str(value)]
    store.dir.mkdir(parents=True, exist_ok=True)
    log_path = store.dir / "dispatch.log"
    log = open(log_path, "ab")
    log.write(f"\n[board {now()}] detached: {' '.join(argv[2:])}\n".encode())
    log.flush()
    kwargs: dict = {"cwd": project.root, "stdin": subprocess.DEVNULL, "stdout": log, "stderr": subprocess.STDOUT,
                    "env": {**os.environ, "BOARD_PROJECT": str(project.root)}}
    if os.name == "nt":
        # a hidden console of its own (children inherit it, no windows pop up), its own process group,
        # and out of the caller's job object when allowed, so the lead's shell cannot take it down
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            proc = subprocess.Popen(argv, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kwargs)
        except OSError:
            proc = subprocess.Popen(argv, creationflags=flags, **kwargs)
    else:
        proc = subprocess.Popen(argv, start_new_session=True, **kwargs)
    log.close()
    deadline = time.time() + 20
    while time.time() < deadline and proc.poll() is None and dispatcher_state(store) is None:
        time.sleep(0.2)
    if dispatcher_state(store) is None and proc.poll() is not None:
        tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
        raise SystemExit("The detached dispatcher exited at once:\n" + "\n".join(tail))
    rel = log_path.relative_to(project.root).as_posix()
    print(f"Dispatcher started in the background (pid {proc.pid}); log: {rel}. "
          "Follow it with `board status` / `board wait`.")
    print("Note: a detached dispatcher outlives your session but nothing tells you when the tasks are done. "
          "If your harness can run a command in the background and notify you when it exits, run "
          "`board wait` that way. It exits 0 when no task is open (done, or waiting for your answer), 2 after "
          "--timeout seconds (default 3600) with tasks still open, 3 when no dispatcher is running: only exit 0 "
          "means done, so read the exit code and the list it prints. Otherwise check `board list` yourself. "
          "Do not promise the user a notification you have not set up.")


def print_slot(slot: dict) -> None:
    t = time.time()
    print(f"  {slot['task']} [{slot.get('worker')}] attempt {slot['attempt']}, {fmt(t - slot['started'])}")
    print(f"    last step: {slot['step']}")
    for step in slot.get("recent", [])[:-1]:
        print(f"      earlier: {step}")
    print(f"    no activity for: {fmt(t - slot['last_activity'])}")


def cmd_status(project: Project, store: Store, _: argparse.Namespace) -> None:
    if orphans := reap_orphans(store):
        print(f"orphaned (their dispatcher died; `board dispatch` resumes them): {', '.join(orphans)}")
    state = dispatcher_state(store)
    running = slots(state)
    if state is None:
        print("dispatcher: not running")
    elif not running:
        print("dispatcher: running, idle (no open task)")
    else:
        print(f"dispatcher: running {len(running)} task(s) (parallel {state.get('parallel', 1)})")
        for slot in running:
            print_slot(slot)


def cmd_inspect(project: Project, store: Store, args: argparse.Namespace) -> None:
    cmd_status(project, store, args)
    cpu = lambda p: sum(p.cpu_times()[:2])
    for slot in slots(dispatcher_state(store)):
        if not slot.get("worker_pid"):
            continue
        procs = commands(slot)
        print(f"  {slot['task']}:")
        if not procs:
            print("    no command running (the model itself is working)")
            continue
        before = {}
        for p in procs:
            try:
                before[p.pid] = cpu(p)
            except Exception:
                pass
        time.sleep(2)
        for p in procs:
            try:
                used = cpu(p) - before[p.pid]
                line = " ".join(p.cmdline())[:150]
                print(f"    pid {p.pid} {p.name()} up {fmt(time.time() - p.create_time())}, "
                      f"cpu {'busy' if used > 0.05 else 'idle'} ({used:.2f}s in 2s): {line}")
            except Exception:
                pass


def cmd_kill_cmd(project: Project, store: Store, args: argparse.Namespace) -> None:
    running = [s for s in slots(dispatcher_state(store)) if s.get("worker_pid")]
    if args.id:
        running = [s for s in running if s["task"] == args.id.upper()]
    elif len(running) > 1:
        raise SystemExit(f"Several tasks are running ({', '.join(s['task'] for s in running)}); "
                         "name one: board kill-cmd <id>")
    procs = commands(running[0]) if running else []
    if not procs:
        raise SystemExit("No worker command is running.")
    kill_procs(procs)
    print(f"Killed {len(procs)} process(es) of {running[0]['task']}; "
          "the worker sees the command fail and continues.")


def cmd_list(project: Project, store: Store, _: argparse.Namespace) -> None:
    reap_orphans(store)
    tasks = store.all()
    for t in tasks:
        tokens = sum(u.get("total_tokens", 0) for u in t.get("usage", []))
        worker = store.worker_of(t)
        verify = {True: "verify ok", False: "verify FAIL"}.get((t.get("verify") or {}).get("passed"), "")
        guard_info = t.get("guard") or {}
        guard = {True: "guard ok", False: "guard FAIL"}.get(guard_info.get("passed"), "")
        failing = {c["command"] for c in guard_info.get("commands", []) if c["exit"] != 0}
        if guard == "guard FAIL" and failing and failing <= set(guard_info.get("preexisting") or []):
            guard = "guard FAIL (pre-existing)"
        report = "" if "report_issues" not in t else "report ?" if t["report_issues"] else "report ok"
        if t.get("model"):
            worker = f"{worker}:{t['model']}"
        flags = flag_summary(task_flags(t, tasks))
        added, deleted = task_lines(store, t)
        lines = f"+{added}/-{deleted}" if t.get("result_tree") else ""
        smoke = {True: "smoke ok", False: "smoke FAIL"}.get((t.get("smoke") or {}).get("passed"), "")
        extra = "".join(f"{x}  " for x in (smoke, flags) if x)
        print(f"{t['id']}  {t['status']:<18} {worker:<8} round {len(t['feedback']) + 1}  {tokens:>9,} tok  "
              f"{lines:>11}  {verify:<11}  {guard:<25}  {report:<9}  {extra}{t['title']}")
    if line := final_guard_line(store):
        print(line)


def task_lines(store: Store, task: dict) -> tuple[int, int]:
    """Lines the task added / deleted in its scope (the whole tree without a scope), all rounds."""
    if not task.get("result_tree"):
        return 0, 0
    base = task.get("first_base_tree") or task["base_tree"]
    return store.line_changes(base, task["result_tree"], scope_pathspec(scope_paths(task["spec"])) or None)


def final_guard_line(store: Store) -> str:
    """Summary of the last final guard run, for `list` and `handoff` ('' if none ran)."""
    final = final_guard_state(store)
    if not final:
        return ""
    failed = [c["command"] for c in final["commands"] if c["exit"] != 0]
    done = f"{final['tasks'][0]}..{final['tasks'][-1]}" if final.get("tasks") else "no task"
    verdict = "ok" if final["passed"] else f"FAIL ({'; '.join(failed)})"
    return f"final guard: {verdict} at {final['at']} (tree after {done}; log final-guard.log)"


def cmd_final_guard(project: Project, store: Store, _: argparse.Namespace) -> None:
    """Run `board.final_guard` (default `board.guard`) once on the current tree."""
    if any(s.get("worker_pid") for s in slots(dispatcher_state(store))):
        print("warning: workers are still running; the result covers their unfinished work too", file=sys.stderr)
    result = run_final_guard(project, store)
    if result is None:
        raise SystemExit("No final guard configured: set board.final_guard (or board.guard) in .delegate/config.toml")
    print(f"=== Final guard at {result['at']}: {'PASSED' if result['passed'] else 'FAILED'}")
    for r in result["commands"]:
        print(f"$ {r['command']}  (exit {r['exit']})\n{r['output']}")
    for t in store.all():
        if any(f["kind"] == "damaged" for f in t.get("flags", [])):
            print(f"DANGER: {t['id']} has files changed after it finished (board show {t['id']})")
    if not result["passed"]:
        sys.exit(1)


def task_flags(task: dict, tasks: list[dict] | None = None) -> list[dict]:
    """The task's flags, most severe first: the stored ones (`damaged`, `destructive`, `deleted`,
    `tests`...) and the ones that follow from other tasks (`tasks`): a destructive command another
    worker ran on this task's scope, an upstream task rejected or reverted after this one ran, an
    `--after-accepted` dependency that can no longer be accepted."""
    flags = list(task.get("flags", []))
    by_id = {t["id"]: t for t in tasks or []}
    for other in tasks or []:
        for hit in other.get("destructive", []):
            if task["id"] in hit.get("affects", []):
                flags.append({"kind": "hit", "severity": "danger", "files": hit["paths"],
                              "message": f"{other['id']} ran `{hit['command'][:160]}` ({hit['reason']}) "
                                         "on this task's scope; check its files"})
    claimed = task.get("claimed") or ""
    for dep in dict.fromkeys([*(task.get("after") or []), *(task.get("after_accepted") or [])]):
        upstream = by_id.get(dep)
        if not upstream:
            continue
        if claimed and task["status"] not in (PENDING, CHANGES_REQUESTED):
            for event in upstream.get("history", []):
                if event["at"] >= claimed:
                    flags.append({"kind": "upstream", "severity": "warn", "files": [],
                                  "message": f"upstream {dep} was {event['action']} at {event['at']}, after this "
                                             "task started from its work: review again"})
        if dep in (task.get("after_accepted") or []) and task["status"] == PENDING \
                and upstream["status"] in (REVERTED, WORKER_FAILED):
            flags.append({"kind": "blocked", "severity": "warn", "files": [],
                          "message": f"waits for {dep} to be accepted, but {dep} is {upstream['status']}"})
    return sorted(flags, key=lambda f: f.get("severity") != "danger")


def flag_summary(flags: list[dict]) -> str:
    """Short marker for `list`: `DANGER:damaged,...` when a flag means lost work, else the kinds."""
    if not flags:
        return ""
    kinds = ",".join(dict.fromkeys(f["kind"] for f in flags))
    return f"DANGER:{kinds}" if any(f.get("severity") == "danger" for f in flags) else f"[{kinds}]"


def print_flags(task: dict, tasks: list[dict] | None = None) -> None:
    for f in task_flags(task, tasks):
        print(f"{'DANGER' if f.get('severity') == 'danger' else 'flag'} ({f['kind']}): {f['message']}")


def plan_rows_open(plan: Path) -> int:
    """Rows of the plan's markdown tables (header and separator excluded) that do not say done."""
    rows = [line for line in plan.read_text(encoding="utf-8-sig").splitlines() if line.lstrip().startswith("|")]
    body = [r for r in rows if not re.fullmatch(r"\s*\|[\s:|-]+\|?\s*", r)][1:]
    return sum(1 for r in body if not re.search(r"\b(done|accepted)\b", r, re.I))


def cmd_handoff(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Everything a lead starting a new session needs: features, task states and flags, the
    dispatcher, the final guard, and the commands to run next."""
    reap_orphans(store)
    tasks = store.all()
    if tasks:
        check_damage(store)
        tasks = store.all()
    rel = lambda p: p.relative_to(project.root).as_posix() if p.is_relative_to(project.root) else p.as_posix()
    print(f"=== Handoff: {project.root.as_posix()}  ({now()})")
    folders = list(dict.fromkeys(Path(t["spec_file"]).resolve().parent for t in tasks if t.get("spec_file")))
    for folder in folders:
        plan = folder / "plan.md"
        state = (f"{plan_rows_open(plan)} table row(s) not marked done" if plan.exists()
                 else "MISSING: write the plan before going on")
        print(f"feature: {rel(folder)}  plan.md: {state}")
    if not folders:
        print("feature: none on the board")
    state = dispatcher_state(store)
    running = slots(state)
    print("dispatcher: " + ("not running" if state is None else
                            f"running ({len(running)} task(s) now)" if running else "running, idle"))
    if tasks:
        print("\n=== Tasks")
        cmd_list(project, store, args)
        for t in tasks:
            for f in task_flags(t, tasks):
                print(f"  {t['id']} {'DANGER' if f.get('severity') == 'danger' else 'flag'} ({f['kind']}): "
                      f"{f['message']}")
    elif line := final_guard_line(store):
        print(line)

    by = lambda *statuses: [t["id"] for t in tasks if t["status"] in statuses]
    damaged = [t["id"] for t in tasks if any(f["kind"] == "damaged" for f in t.get("flags", []))]
    steps: list[str] = []
    if by(ORPHANED):
        steps.append(f"{', '.join(by(ORPHANED))} lost their dispatcher: `board dispatch --detach` resumes them")
    for task_id in damaged:
        steps.append(f"{task_id}: files changed after it finished: `board show {task_id}`, then "
                     f"`board restore {task_id}` (or `board adopt {task_id}` if the edit is yours) and review the "
                     "suspect task")
    for t in tasks:
        if t.get("review", {}).get("deferred"):
            steps.append(f"{t['id']} was accepted with review item(s) no one verified yet: tell the user "
                         f"(`board show {t['id']}`) and list them in your final report")
    for task_id in by(NEEDS_ANSWER):
        steps.append(f"{task_id} asks a question: `board show {task_id}`, then `board answer {task_id} <answer.md>`")
    if review := by(SUBMITTED, WORKER_FAILED):
        steps.append(f"review {', '.join(review)}: `board show <id>`, then `accept` / `reject` (LEAD.md Step 4)")
    if open_ids := by(*OPEN):
        steps.append(f"{', '.join(open_ids)} still open: `board wait`" if state else
                     f"{', '.join(open_ids)} open and no dispatcher: `board dispatch --detach`")
    if tasks and not steps:
        final = final_guard_state(store)
        if not final or not final["passed"] or final.get("tree") != store.snapshot():
            steps.append("all tasks done: `board final-guard` (no result yet, it failed, or the tree changed since)")
        names = ", ".join(f.name for f in folders) or "<feature>"
        steps.append(f"LEAD.md Step 5: mark plan.md done, report, then `board archive {names}`")
    if not tasks:
        steps.append("the board is empty: start a feature at LEAD.md Step 1, or resume one from its plan.md")
    print("\n=== Next")
    for step in steps:
        print(f"- {step}")


def signature_changes(diff: str) -> list[str]:
    """`file: -/+ line` for each changed function/class declaration outside test files."""
    found, path = [], ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[4:].removeprefix("b/")
            continue
        if line.startswith(("--- ", "diff ", "@@")) or line[:1] not in ("+", "-"):
            continue
        name = path.rsplit("/", 1)[-1]
        if "/test" in f"/{path}" or name.startswith("test_") or ".test." in name or ".spec." in name:
            continue
        if SIGNATURE.match(line[1:]):
            found.append(f"{path}: {line[0]} {line[1:].strip()}")
    return found


def cmd_show(project: Project, store: Store, args: argparse.Namespace) -> None:
    task = store.load(args.id)
    model = f", model {task['model']}" if task.get("model") else ""
    print(f"{task['id']}  {task['status']}  [{store.worker_of(task)}{model}]  {task['title']}")
    print_flags(task, store.all())
    runs = [u.get("total_tokens", 0) for u in task.get("usage", [])]
    if runs:
        added, deleted = task_lines(store, task)
        per_line = f", ~{sum(runs) // max(1, added + deleted):,} tokens per changed line" if added + deleted else ""
        print(f"tokens: {sum(runs):,} over {len(runs)} run(s) ({', '.join(f'{r:,}' for r in runs)}); "
              f"changed lines +{added}/-{deleted}{per_line}")
    if any(f["kind"] == "damaged" for f in task.get("flags", [])):
        print(f"  -> `board restore {task['id']}` re-applies the task's saved changes to those files; "
              f"`board adopt {task['id']}` keeps your edits to them instead")
    for adopted in task.get("adopted", []):
        print(f"note: {adopted['at']} lead adopted its own edits to {', '.join(adopted['files'])}")
    if task.get("quota_note"):
        print(f"\n=== Last run stopped on quota\n{task['quota_note']}")
    for change in task.get("model_history", []):
        print(f"note: {change['at']} model {change['from'] or 'default'} -> {change['to']} ({change['reason']})")
    for update in task.get("spec_updates", []):
        print(f"note: {update['at']} spec {', '.join('## ' + s for s in update['sections'])} "
              "replaced by an answer/feedback")
    for i, question in enumerate(task.get("questions", [])):
        answers = task.get("answers", [])
        print(f"\n=== Question {i + 1} from the worker\n{question}")
        print(f"--- Answer\n{answers[i]}" if i < len(answers) else
              f"--- Not answered yet: board answer {task['id']} <answer.md>")
    if task["reports"]:
        print("\n=== Latest report\n" + task["reports"][-1])
        for issue in task.get("report_issues", []):
            print(f"warning: {issue}")
    for key, label in (("verify", "Verify"), ("guard", "Guard"), ("smoke", "Smoke")):
        if task.get(key):
            v = task[key]
            print(f"\n=== {label} run by the board at {v['at']}: {'PASSED' if v['passed'] else 'FAILED'}")
            for r in v["commands"]:
                print(f"$ {r['command']}  (exit {r['exit']})\n{r['output']}")
            if v.get("preexisting"):
                print("note: these Guard commands had already failed before the worker started "
                      "(baseline), so the failure is not necessarily the task's:\n  "
                      + "\n  ".join(v["preexisting"]))
    if (deps := smoke_after(task["spec"])) is not None and not task.get("smoke"):
        print(f"\n=== Smoke: the board runs it once {', '.join(dict.fromkeys([*deps, task['id']]))} are accepted")
    if checklist := review_checklist(task["spec"]):
        print(f"\n=== Review checklist (check each, then `board accept {task['id']} --checked`; items you cannot "
              f"verify yourself: `--deferred N`)\n{checklist}")
        for n, item in enumerate(review_items(task["spec"]), 1):
            print(f"  [{n}] {item}")
    if task.get("review", {}).get("deferred"):
        r = task["review"]
        print(f"\n=== Review: checked {r['checked'] or 'none'}, WAITING FOR A HUMAN: "
              + "; ".join(f"{i}. {r['items'][i - 1]}" for i in r["deferred"]))
    if not task.get("result_tree"):
        return
    trees = (task.get("first_base_tree") or task["base_tree"], task["result_tree"])
    scope = scope_pathspec(scope_paths(task["spec"]))
    outside = ""
    if scope:
        print("\n=== Changes made by the worker in its scope (all rounds)")
        print(store.git("diff", "--stat", *trees, "--", *scope))
        diff = store.git("diff", *trees, "--", *scope)
        outside = store.git("diff", "--stat", *trees, "--", ".", *(f":(exclude){p}" for p in scope))
    else:
        print("\n=== Changes in the tree while the task ran (all rounds; the spec names no scope)")
        print(store.git("diff", "--stat", *trees))
        diff = store.git("diff", *trees)
    changed = signature_changes(diff)
    if changed:
        print("=== Signature lines changed (compare with the report's 'Behaviour changes')")
        print("\n".join(changed) + "\n")
    print(diff)
    if outside.strip():
        print("=== Changes outside the task's scope (the lead, another task, or a scope violation)")
        print(outside)


def cmd_accept(project: Project, store: Store, args: argparse.Namespace) -> None:
    current = store.snapshot()
    check_damage(store, current)
    task = store.load(args.id)
    items = review_items(task["spec"])
    checked: list[int] = []
    deferred: list[int] = []
    if not items and (args.checked_items or args.deferred):
        raise SystemExit(f"{task['id']} has no ## Review checklist: --checked-items / --deferred do not apply")
    if items:
        checked = parse_indexes(args.checked_items, len(items), "--checked-items")
        deferred = parse_indexes(args.deferred, len(items), "--deferred")
        if args.checked:  # all items, except the ones handed to a human
            checked = sorted({*checked, *(i for i in range(1, len(items) + 1) if i not in deferred)})
        both = sorted(set(checked) & set(deferred))
        if both:
            raise SystemExit(f"{task['id']}: item(s) {', '.join(map(str, both))} are both checked and --deferred")
        open_items = [i for i in range(1, len(items) + 1) if i not in checked and i not in deferred]
        if open_items:
            listing = "\n".join(f"  {i}. {items[i - 1]}" for i in open_items)
            raise SystemExit(
                f"{task['id']} has a ## Review checklist (`board show {task['id']}`); these items are not resolved:\n"
                f"{listing}\nCheck them yourself and run `board accept {task['id']} --checked` (all of them) or "
                f"`--checked-items 1,3`. Do not mark an item you cannot verify (a visual check, a real device or "
                f"service): hand it to the user with `--deferred N`; it stays listed as waiting for a human.")
    damaged = [f for f in task.get("flags", []) if f["kind"] == "damaged"]
    if damaged and not args.force:
        print_flags(task)
        raise SystemExit(f"{task['id']}: its files changed after it finished (above). If the change is yours "
                         f"(a fix you made on purpose), `board adopt {task['id']}` takes it into the task and keeps "
                         f"the other checks. Otherwise restore the files with `board restore {task['id']}`; "
                         "`--force` accepts the current state and skips the damage check entirely.")
    new = sorted(failed_commands(task.get("guard")) - set(preexisting_failures(task)))
    if new and not args.force and project.board.get("accept_requires_green_guard", True):
        log = store.dir / f"{task['id']}-r{len(task['feedback']) + 1}.guard.log"
        raise SystemExit(f"{task['id']}: its Guard failed with a new failure (`board show {task['id']}` has the "
                         f"output; log {log}):\n  " + "\n  ".join(new)
                         + f"\nFix it and `board reject {task['id']}` with that output. `--force` only if the failure "
                         "comes from other parallel work (another task's unfinished edits), not from this task.")
    if old := preexisting_failures(task):
        print(f"note: {task['id']}: Guard failures were already there before the worker started (baseline): "
              + ", ".join(old), file=sys.stderr)
    for f in task_flags(task, store.all()):
        if f["kind"] in ("upstream", "hit"):
            print(f"warning ({f['kind']}): {f['message']}", file=sys.stderr)
    task.update(status=ACCEPTED, accepted_tree=current, accepted_at=now())
    set_flags(task, "damaged", [])  # the accepted state is the current one
    if items:
        task["review"] = {"items": items, "checked": checked, "deferred": deferred}
        set_flags(task, "deferred", [flag(
            "warn", f"accepted with {len(deferred)} review item(s) waiting for a human: "
            + "; ".join(f"{i}. {items[i - 1]}" for i in deferred))] if deferred else [])
    store.save(task)
    print(f"{task['id']} accepted")
    if deferred:
        print(f"Waiting for a human to verify: {', '.join(f'{i}. {items[i - 1]}' for i in deferred)}")
    run_smokes(project, store)


def run_smokes(project: Project, store: Store, only: str | None = None) -> None:
    """Run each `## Smoke (after: ...)` block whose tasks are all accepted and that has not run
    yet (or, with `only`, that task's Smoke now). Prints and records the result in the task."""
    tasks = store.all()
    status = {t["id"]: t["status"] for t in tasks}
    for t in tasks:
        deps = smoke_after(t["spec"])
        if deps is None or (only and t["id"] != only.upper()):
            continue
        need = list(dict.fromkeys([*deps, t["id"]]))
        if not only and (t.get("smoke") or not all(status.get(d) == ACCEPTED for d in need)):
            continue
        lines = section_commands(t["spec"], "Smoke")
        if not lines:
            continue
        print(f"running the Smoke of {t['id']} (after {', '.join(need)})...", flush=True)
        result = run_commands(project, store.dir / f"{t['id']}.smoke.log", lines)
        store.update(t["id"], lambda fresh, result=result: fresh.update(smoke=result))
        print(f"=== Smoke of {t['id']}: {'PASSED' if result['passed'] else 'FAILED'}")
        for r in result["commands"]:
            print(f"$ {r['command']}  (exit {r['exit']})\n{r['output']}")


def cmd_smoke(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Run a task's `## Smoke (after: ...)` block now, whatever the state of those tasks."""
    task = store.load(args.id)
    if smoke_after(task["spec"]) is None:
        raise SystemExit(f"{task['id']} has no `## Smoke (after: ...)` block; run a plain `## Smoke` yourself")
    run_smokes(project, store, only=task["id"])
    if not store.load(task["id"]).get("smoke", {}).get("passed"):
        sys.exit(1)


def cmd_adopt(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Take the lead's own edits to a finished task's files into the task's state.

    When the lead fixes a few lines after a worker submitted, the task is flagged `damaged` (its
    files changed after it finished) and `accept` refuses. `adopt` re-baselines exactly the
    flagged files (or the paths given, which must be flagged) to their current content, records
    it on the task (`show` prints it), and leaves every other safety check on. Narrower than
    `accept --force`, which skips the damage check for the whole task.

    Damage that a worker task's own diff caused (flag `culprit_files`) is never adopted as the
    lead's: name the paths you really edited, or pass --force to take all of it."""
    check_damage(store, store.snapshot())
    task = store.load(args.id)
    if task["status"] not in DAMAGE_CHECKED:
        raise SystemExit(f"{task['id']} is {task['status']}: only a submitted, accepted or needs_answer task "
                         "has a finished state to adopt edits into")
    damaged = next((f for f in task.get("flags", []) if f["kind"] == "damaged"), None)
    if not damaged:
        print(f"{task['id']}: no files changed after it finished, nothing to adopt")
        return
    flagged = list(damaged["files"])
    named = [posixpath.normpath(p.replace("\\", "/")) for p in args.paths]
    unknown = [p for p in named if p not in flagged]
    if unknown:
        raise SystemExit(f"{task['id']}: not flagged as changed after it finished: {', '.join(unknown)} "
                         f"(flagged: {', '.join(flagged)})")
    chosen = named or flagged
    workers = damaged.get("culprits", [])
    theirs = [p for p in chosen if p in damaged.get("culprit_files", [])]
    if theirs and not named and not args.force:
        raise SystemExit(f"{task['id']}: {', '.join(theirs)} changed because of task(s) {', '.join(workers)} "
                         f"(a worker), not because of you. `board restore {task['id']}` puts them back; "
                         f"`board adopt {task['id']} <paths>` takes only the files you edited yourself; "
                         "`--force` takes all of it.")
    if theirs:
        print(f"warning: adopting {', '.join(theirs)}, which task(s) {', '.join(workers)} changed", file=sys.stderr)
    field = "accepted_tree" if task["status"] == ACCEPTED and task.get("accepted_tree") else "result_tree"
    current = store.snapshot()
    new_tree = store.overlay_tree(task[field], current, chosen)

    def apply(fresh: dict) -> None:
        fresh[field] = new_tree
        fresh.setdefault("adopted", []).append({"at": now(), "files": chosen})

    store.update(task["id"], apply)
    check_damage(store, current)
    left = next((f["files"] for f in store.load(task["id"]).get("flags", []) if f["kind"] == "damaged"), [])
    print(f"{task['id']}: adopted the current state of {', '.join(chosen)}"
          + (f"; still flagged: {', '.join(left)}" if left else ""))


def cmd_restore(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Re-apply the task's saved changes to the files flagged as damaged (or its whole scope).

    The patch from the task's base to its result is applied only when it applies cleanly;
    --overwrite instead writes those files exactly as the task left them (or as accepted).
    """
    task = store.load(args.id)
    if not task.get("result_tree"):
        raise SystemExit(f"{task['id']} has no submitted changes")
    damaged = next((f for f in task.get("flags", []) if f["kind"] == "damaged"), None)
    pathspec = damaged["files"] if damaged else scope_pathspec(scope_paths(task["spec"]))
    if not pathspec:
        raise SystemExit(f"{task['id']} has no scope and no damage flag: nothing to restore")
    outcome, detail = store.restore_task_files(task, pathspec, overwrite=args.overwrite)
    if outcome == "nothing":
        print(f"{task['id']}: nothing to restore")
        return
    if outcome == "conflict":
        raise SystemExit(f"{task['id']}: the saved changes do not apply cleanly, nothing changed:\n"
                         f"{detail}\nRun `board restore {task['id']} --overwrite` to write these "
                         "files as the task left them (later edits to them are lost).")
    left = check_damage(store).get(task["id"])
    print(f"{task['id']} restored" + (f"; still differing: {', '.join(left)}" if left else ""))


def cmd_reject(project: Project, store: Store, args: argparse.Namespace) -> None:
    task = store.load(args.id)
    task.setdefault("first_base_tree", task.get("base_tree"))
    text = Path(args.feedback).read_text(encoding="utf-8-sig")
    task["feedback"].append(text)
    task["status"] = CHANGES_REQUESTED
    task.setdefault("history", []).append({"at": now(), "action": "rejected"})
    updated = update_spec(project, task, text)
    store.save(task)
    print(f"{task['id']} sent back for round {len(task['feedback']) + 1}{updated}")
    warn_dependents(store, task["id"], "rejected")


def warn_dependents(store: Store, task_id: str, action: str) -> None:
    """Tell the lead which tasks already started from the work just rejected or reverted."""
    started = [t["id"] for t in store.all() if task_id in [*(t.get("after") or []), *(t.get("after_accepted") or [])]
               and t.get("claimed") and t["status"] not in (PENDING, CHANGES_REQUESTED)]
    if started:
        print(f"warning: {', '.join(started)} already ran on top of {task_id}; they are flagged "
              f"'upstream {action}': review them again", file=sys.stderr)


def update_spec(project: Project, task: dict, text: str) -> str:
    """Apply the `## Scope` / `## Verify` sections of an answer or feedback to the task's spec."""
    spec, replaced = replace_sections(task["spec"], text)
    if not replaced:
        return ""
    task["spec"] = spec
    task.setdefault("spec_updates", []).append({"at": now(), "sections": replaced})
    for problem in command_problems(project.root, [*verify_commands(spec), *section_commands(spec, "Guard")]):
        print(f"warning: {problem}", file=sys.stderr)
    return f"; spec {' and '.join('## ' + r for r in replaced)} replaced"


def cmd_answer(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Answer the worker's question; the task is queued again without starting a fix round."""
    task = store.load(args.id)
    if task["status"] != NEEDS_ANSWER:
        raise SystemExit(f"{task['id']} is {task['status']}, not waiting for an answer")
    task.setdefault("first_base_tree", task.get("base_tree"))
    text = Path(args.answer).read_text(encoding="utf-8-sig")
    task.setdefault("answers", []).append(text)
    task["status"] = CHANGES_REQUESTED if task["feedback"] else PENDING
    updated = update_spec(project, task, text)
    store.save(task)
    print(f"{task['id']} answered; queued again as {task['status']}{updated}")


def locked_by(project: Project, store: Store, path: str) -> list[dict]:
    """Tasks whose scope contains the path (relative to the cwd, or absolute); none outside the project."""
    try:
        rel = (Path.cwd() / path).resolve().relative_to(project.root).as_posix()
    except ValueError:
        return []
    return [t for t in store.all() if t["status"] in LOCKING and scopes_overlap([rel], scope_paths(t["spec"]))]


def scope_text(task: dict) -> str:
    return ", ".join(f"`{p}`" for p in scope_paths(task["spec"])) or "the whole tree (no scope)"


def cmd_locked(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Without paths: the scopes the lead must not edit now. With paths: exit 1 if one is locked."""
    if not args.paths:
        for t in store.all():
            if t["status"] in LOCKING:
                print(f"{t['id']}  {t['status']:<13} {scope_text(t)}")
        return
    hit = False
    for path in args.paths:
        for t in locked_by(project, store, path):
            hit = True
            print(f"{path}: locked by {t['id']} ({t['status']})")
    sys.exit(1 if hit else 0)


def cmd_check_edit(project: Project, store: Store, _: argparse.Namespace) -> None:
    """Claude Code PreToolUse hook: exit 2 (block) when the lead edits a file in a locked scope."""
    try:
        params = json.load(sys.stdin).get("tool_input") or {}
    except ValueError:
        return
    path = params.get("file_path") or params.get("notebook_path")
    tasks = locked_by(project, store, path) if path else []
    if tasks:
        t = tasks[0]
        print(f"{path} is in the scope of {t['id']} ({t['status']}, scope {scope_text(t)}). "
              "A worker owns these files until the task is reviewed: edit files outside the scope, "
              f"or wait for the task (or answer its question: board answer {t['id']} <answer.md>).", file=sys.stderr)
        sys.exit(2)


def cmd_check_command(project: Project, store: Store, _: argparse.Namespace) -> None:
    """Claude Code PreToolUse hook for a worker's shell tool: exit 2 (block) on a destructive command
    (git checkout/restore/reset/stash/clean/rm/switch, deleting or moving files outside the scope)."""
    try:
        params = json.load(sys.stdin).get("tool_input") or {}
    except ValueError:
        return
    command = params.get("command")
    task_id = os.environ.get("BOARD_TASK")
    if not command or not task_id:
        return
    try:
        scope = scope_paths(store.load(task_id)["spec"])
    except SystemExit:
        scope = []
    hits = destructive_commands([command], scope, project.root)
    if hits:
        reasons = "; ".join(f"{h['reason']} ({', '.join(h['paths'])})" for h in hits)
        print(f"Blocked by the task board: {reasons}. Other workers share this working tree, so never revert, "
              "reset, stash, clean or delete files outside your Scope. If a file outside the Scope is in your "
              "way (e.g. a failing test), leave it and say so under Notes in your report.", file=sys.stderr)
        sys.exit(2)


def cmd_requeue(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Put a stuck or failed task back in the queue; it gets a fresh snapshot when claimed."""
    task = store.load(args.id)
    task["status"] = CHANGES_REQUESTED if task["feedback"] else PENDING
    for key in ("base_tree", "claimed", "attempt"):
        task.pop(key, None)
    if args.worker:
        task["worker"] = args.worker
    if args.model:
        task["model"] = args.model
    task.pop("quota_note", None)
    store.save(task)
    model = f", model {task['model']}" if task.get("model") else ""
    print(f"{task['id']} requeued as {task['status']} [{store.worker_of(task)}{model}]")


def cmd_revert(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Undo the worker's changes to the working tree (all rounds) and drop the task.

    Only paths in the task's scope are reverted, so edits the lead or a parallel task made
    elsewhere survive; --all reverts every change made while the task ran.
    """
    task = store.load(args.id)
    if not task.get("result_tree"):
        raise SystemExit(f"{task['id']} has no submitted changes")
    first_base = task.get("first_base_tree") or task["base_tree"]
    patch = store.dir / f"{task['id']}.revert.patch"
    scope = [] if args.all else scope_pathspec(scope_paths(task["spec"]))
    store.git("diff", "--binary", f"--output={patch}", first_base, task["result_tree"],
              *(["--", *scope] if scope else []))
    if patch.stat().st_size:
        store.git("apply", "-R", str(patch))
    patch.unlink()
    task["status"] = REVERTED
    task.setdefault("history", []).append({"at": now(), "action": "reverted"})
    store.save(task)
    print(f"{task['id']} reverted")
    warn_dependents(store, task["id"], "reverted")


def cmd_wait(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Exit 0 when no task is open, 2 on timeout, 3 when tasks wait but no dispatcher is running
    (or a task was orphaned by a dispatcher that died)."""
    start = time.monotonic()
    while True:
        if orphans := reap_orphans(store) or [t["id"] for t in store.all() if t["status"] == ORPHANED]:
            cmd_list(project, store, args)
            print(f"Orphaned: {', '.join(orphans)} (their dispatcher died); start `board dispatch` to resume them.",
                  file=sys.stderr)
            sys.exit(3)
        open_tasks = [t for t in store.all() if t["status"] in OPEN]
        if not open_tasks:
            cmd_list(project, store, args)
            return
        elapsed = time.monotonic() - start
        if elapsed > 30 and dispatcher_state(store) is None and any(t["status"] in CLAIMABLE for t in open_tasks):
            cmd_list(project, store, args)
            print("No dispatcher is running; start `board dispatch`.", file=sys.stderr)
            sys.exit(3)
        if elapsed > args.timeout:
            cmd_list(project, store, args)
            print(f"Timed out with {len(open_tasks)} task(s) still open.", file=sys.stderr)
            sys.exit(2)
        time.sleep(10)


def cmd_archive(project: Project, store: Store, args: argparse.Namespace) -> None:
    if dispatcher_state(store) or any(t["status"] in (*OPEN, NEEDS_ANSWER, ORPHANED) for t in store.all()):
        raise SystemExit("Tasks are still open; review them first.")
    target = project.plan_dir / args.name / "board"
    if target.exists():
        raise SystemExit(f"{target} already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(store.dir), str(target))
    print(f"board moved to {target.relative_to(project.root).as_posix()}")


# ---------------------------------------------------------------- setup

def cmd_doctor(project: Project, store: Store, _: argparse.Namespace) -> None:
    kind = ("agy-delegate checkout" if KIT_DIR == project.root
            else "vendored" if KIT_DIR.is_relative_to(project.root) else "linked")
    print(f"project:  {project.root.as_posix()}")
    print(f"kit:      {KIT_DIR.as_posix()} ({kind})")
    where = (f"shared from the main worktree ({project.delegate_dir.as_posix()}); board and plan stay here"
             if project.shares_main_config else ".delegate/config.toml")
    print(f"config:   {where} {'found' if project.has_config else 'MISSING (run board init)'}")
    print(f"board:    {project.board['dir']} ({'git-ignored' if store.board_ignored() else 'NOT git-ignored'})")
    if project.board.get("max_tokens"):
        print(f"budget:   board.max_tokens = {project.board['max_tokens']:,} per worker run: it only stops a run when "
              "the worker CLI reports token usage while it runs (most do at the end only; `warn_tokens` covers those)")
    print(f"leads:    {', '.join(project.config['lead']['agents']) or '-'}")
    names = list(dict.fromkeys([project.board["default_worker"], *project.config["workers"]]))
    print("workers:")
    for name in names:
        conf = project.worker_conf(name)
        driver = drivers.make(name, conf)
        exe = driver.executable()
        models = ", ".join(f"{k}={v}" for k, v in (conf.get("models") or {}).items()) or "-"
        default = " (default)" if name == project.board["default_worker"] else ""
        where = " ".join(exe) if exe else f"NOT FOUND - {driver.install_hint}"
        print(f"  {name}{default}: driver {driver.name}, {where}\n    models: {models}")
    cmd_status(project, store, _)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="board", description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add")
    p.add_argument("spec")
    p.add_argument("--worker", help="worker name from .delegate/config.toml (default: board.default_worker)")
    p.add_argument("--model", help="model alias from the worker's `models` table, or a model id")
    p.add_argument("--title")
    p.add_argument("--idle-timeout", type=float, help="minutes without worker output before its command counts as hung")
    p.add_argument("--after", help="comma-separated task ids that must be finished (not open) before this one starts")
    p.add_argument("--after-accepted", help="comma-separated task ids that must be accepted before this one starts")
    p = sub.add_parser("dispatch")
    p.add_argument("--watch", action="store_true", help="keep waiting for new tasks instead of exiting when idle")
    p.add_argument("--detach", action="store_true",
                   help="run the dispatcher as a background process of its own (log: <board>/dispatch.log)")
    p.add_argument("--parallel", type=int,
                   help="tasks run at once when their scopes do not overlap (default: board.parallel)")
    p.add_argument("--task-timeout", type=int, help="minutes before a worker is killed")
    p.add_argument("--idle-timeout", type=float, help="default minutes without output before a command counts as hung")
    for name in ("status", "inspect", "list", "doctor", "final-guard", "handoff"):
        sub.add_parser(name)
    sub.add_parser("kill-cmd").add_argument("id", nargs="?", help="task whose command to kill (needed when several run)")
    sub.add_parser("show").add_argument("id")
    sub.add_parser("smoke").add_argument("id")
    p = sub.add_parser("accept")
    p.add_argument("id")
    p.add_argument("--force", action="store_true", help="accept although the task's files changed after it finished or its Guard failed with a new failure")
    p.add_argument("--checked", action="store_true",
                   help="you verified every item of the spec's ## Review checklist (except any --deferred)")
    p.add_argument("--checked-items", metavar="N,N",
                   help="you verified only these checklist items, numbered as `board show` prints them (1,3)")
    p.add_argument("--deferred", metavar="N,N",
                   help="checklist items you cannot verify (visual, device, real service): accept anyway, but "
                        "they stay listed as waiting for a human")
    p = sub.add_parser("adopt")
    p.add_argument("id")
    p.add_argument("paths", nargs="*", help="flagged files to adopt (default: every flagged file)")
    p.add_argument("--force", action="store_true",
                   help="also adopt files that a worker task changed (by default only your own edits)")
    p = sub.add_parser("restore")
    p.add_argument("id")
    p.add_argument("--overwrite", action="store_true",
                   help="write the damaged files as the task left them even if its changes do not apply cleanly")
    p = sub.add_parser("revert")
    p.add_argument("id")
    p.add_argument("--all", action="store_true", help="also revert changes outside the task's scope")
    p = sub.add_parser("requeue")
    p.add_argument("id")
    p.add_argument("--worker", help="hand the task to a different worker")
    p.add_argument("--model", help="run it with another model alias or id (e.g. after a model ran out of quota)")
    p = sub.add_parser("reject")
    p.add_argument("id")
    p.add_argument("feedback")
    p = sub.add_parser("answer")
    p.add_argument("id")
    p.add_argument("answer")
    sub.add_parser("locked").add_argument("paths", nargs="*")
    sub.add_parser("check-edit")
    sub.add_parser("check-command")
    p = sub.add_parser("wait")
    p.add_argument("--timeout", type=int, default=3600, help="seconds")
    sub.add_parser("archive").add_argument("name")
    install.add_parser(sub)
    args = parser.parse_args()

    if args.cmd == "init":
        lead_only("init")
        install.run(args)
        return
    if args.cmd == "check-edit":
        if os.environ.get("BOARD_WORKER"):
            return  # a Claude Code worker runs the same project hooks: its own scope is its to edit
        try:
            project = load()
        except SystemExit:
            return  # a hook must never get in the way outside a board project
        cmd_check_edit(project, Store(project), args)
        return
    if args.cmd == "check-command":
        try:
            project = load()
        except SystemExit:
            return
        cmd_check_command(project, Store(project), args)
        return
    if args.cmd in ("add", "dispatch", "accept", "reject", "answer", "revert", "requeue", "kill-cmd", "archive",
                    "restore", "adopt", "final-guard", "smoke"):
        lead_only(args.cmd)
    project = load()
    store = Store(project)
    {"add": cmd_add, "dispatch": cmd_dispatch, "status": cmd_status, "inspect": cmd_inspect,
     "kill-cmd": cmd_kill_cmd, "list": cmd_list, "show": cmd_show, "accept": cmd_accept, "restore": cmd_restore, "adopt": cmd_adopt,
     "final-guard": cmd_final_guard, "handoff": cmd_handoff, "smoke": cmd_smoke,
     "reject": cmd_reject, "answer": cmd_answer, "locked": cmd_locked, "revert": cmd_revert, "requeue": cmd_requeue, "wait": cmd_wait,
     "archive": cmd_archive, "doctor": cmd_doctor}[args.cmd](project, store, args)
