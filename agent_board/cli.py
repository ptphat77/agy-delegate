"""Command line of the board. See README.md for the workflow."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
from pathlib import Path

from . import drivers, install
from .dispatch import Dispatcher, commands, dispatcher_state, fmt, kill_procs, verify_commands
from .project import KIT_DIR, Project, load
from .store import ACCEPTED, CHANGES_REQUESTED, CLAIMABLE, OPEN, PENDING, REVERTED, Store, now

USAGE = """\
lead:
  board add <spec.md> [--worker W] [--model M] [--title T] [--idle-timeout MIN]
  board dispatch [--watch] [--task-timeout MIN] [--idle-timeout MIN]
  board wait [--timeout S]          block until no task is open (or no dispatcher is running)
  board list | show <id> | accept <id> | reject <id> <feedback.md> | revert <id> | requeue <id>
  board status | inspect | kill-cmd
  board archive <name>              move the board to <plan_dir>/<name>/board when a feature is done
setup:
  board init [project] [--lead claude|antigravity|codex|gemini ...] [--worker W] [--mode vendor|link]
  board doctor                      config, workers found, board dir ignored?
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
    existing = [int(t["id"].lstrip("T")) for t in store.all()]
    task_id = f"T{max(existing, default=0) + 1:03d}"
    store.save({
        "id": task_id, "title": title, "spec_file": str(spec_file), "spec": spec, "worker": worker,
        "model": args.model, "idle_timeout": args.idle_timeout, "status": PENDING, "created": now(),
        "feedback": [], "reports": [],
    })
    print(task_id)


def cmd_dispatch(project: Project, store: Store, args: argparse.Namespace) -> None:
    if not store.board_ignored():
        raise SystemExit(f"{project.board['dir']} is not git-ignored, so worker diffs would include the board. "
                         "Add it to .gitignore (board init does this).")
    if dispatcher_state(store):
        raise SystemExit("Another dispatcher is already running (see `board status`).")
    dispatcher = Dispatcher(project, store, args.task_timeout or project.board["task_timeout"],
                            args.idle_timeout or project.board["idle_timeout"])
    for task in store.all():  # fail before claiming anything if a needed worker CLI is missing
        if task["status"] in OPEN:
            dispatcher.worker(task)
    exhausted = dispatcher.loop(args.watch)
    cmd_list(project, store, args)
    if exhausted:
        raise SystemExit(f"Out of quota: {', '.join(exhausted)}. Their tasks wait; run dispatch again later.")


def cmd_status(project: Project, store: Store, _: argparse.Namespace) -> None:
    state = dispatcher_state(store)
    if state is None:
        print("dispatcher: not running")
    elif not state.get("task"):
        print("dispatcher: running, idle (no open task)")
    else:
        t = time.time()
        print(f"dispatcher: running, {state['task']} [{state.get('worker')}] attempt {state['attempt']}, "
              f"{fmt(t - state['started'])}")
        print(f"  last step: {state['step']}")
        for step in state.get("recent", [])[:-1]:
            print(f"    earlier: {step}")
        print(f"  no activity for: {fmt(t - state['last_activity'])}")


def cmd_inspect(project: Project, store: Store, args: argparse.Namespace) -> None:
    cmd_status(project, store, args)
    state = dispatcher_state(store)
    if not state or not state.get("worker_pid"):
        return
    procs = commands(state)
    if not procs:
        print("  no command running (the model itself is working)")
        return
    cpu = lambda p: sum(p.cpu_times()[:2])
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
            print(f"  pid {p.pid} {p.name()} up {fmt(time.time() - p.create_time())}, "
                  f"cpu {'busy' if used > 0.05 else 'idle'} ({used:.2f}s in 2s): {line}")
        except Exception:
            pass


def cmd_kill_cmd(project: Project, store: Store, _: argparse.Namespace) -> None:
    state = dispatcher_state(store)
    procs = commands(state) if state else []
    if not procs:
        raise SystemExit("No worker command is running.")
    kill_procs(procs)
    print(f"Killed {len(procs)} process(es) of {state['task']}; the worker sees the command fail and continues.")


def cmd_list(project: Project, store: Store, _: argparse.Namespace) -> None:
    for t in store.all():
        tokens = sum(u.get("total_tokens", 0) for u in t.get("usage", []))
        worker = store.worker_of(t)
        verify = {True: "verify ok", False: "verify FAIL"}.get((t.get("verify") or {}).get("passed"), "")
        print(f"{t['id']}  {t['status']:<18} {worker:<8} round {len(t['feedback']) + 1}  {tokens:>9,} tok  "
              f"{verify:<11}  {t['title']}")


def cmd_show(project: Project, store: Store, args: argparse.Namespace) -> None:
    task = store.load(args.id)
    print(f"{task['id']}  {task['status']}  [{store.worker_of(task)}]  {task['title']}")
    if task["reports"]:
        print("\n=== Latest report\n" + task["reports"][-1])
    if task.get("verify"):
        v = task["verify"]
        print(f"\n=== Verify run by the board at {v['at']}: {'PASSED' if v['passed'] else 'FAILED'}")
        for r in v["commands"]:
            print(f"$ {r['command']}  (exit {r['exit']})\n{r['output']}")
    if task.get("result_tree"):
        first_base = task.get("first_base_tree") or task["base_tree"]
        print("\n=== Changes made by the worker (all rounds)")
        print(store.git("diff", "--stat", first_base, task["result_tree"]))
        print(store.git("diff", first_base, task["result_tree"]))


def cmd_accept(project: Project, store: Store, args: argparse.Namespace) -> None:
    task = store.load(args.id)
    task["status"] = ACCEPTED
    store.save(task)
    print(f"{task['id']} accepted")


def cmd_reject(project: Project, store: Store, args: argparse.Namespace) -> None:
    task = store.load(args.id)
    task.setdefault("first_base_tree", task.get("base_tree"))
    task["feedback"].append(Path(args.feedback).read_text(encoding="utf-8-sig"))
    task["status"] = CHANGES_REQUESTED
    store.save(task)
    print(f"{task['id']} sent back for round {len(task['feedback']) + 1}")


def cmd_requeue(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Put a stuck or failed task back in the queue; it gets a fresh snapshot when claimed."""
    task = store.load(args.id)
    task["status"] = CHANGES_REQUESTED if task["feedback"] else PENDING
    for key in ("base_tree", "claimed", "attempt"):
        task.pop(key, None)
    if args.worker:
        task["worker"] = args.worker
    store.save(task)
    print(f"{task['id']} requeued as {task['status']} [{store.worker_of(task)}]")


def cmd_revert(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Undo the worker's changes to the working tree (all rounds) and drop the task."""
    task = store.load(args.id)
    if not task.get("result_tree"):
        raise SystemExit(f"{task['id']} has no submitted changes")
    first_base = task.get("first_base_tree") or task["base_tree"]
    patch = store.dir / f"{task['id']}.revert.patch"
    store.git("diff", "--binary", f"--output={patch}", first_base, task["result_tree"])
    if patch.stat().st_size:
        store.git("apply", "-R", str(patch))
    patch.unlink()
    task["status"] = REVERTED
    store.save(task)
    print(f"{task['id']} reverted")


def cmd_wait(project: Project, store: Store, args: argparse.Namespace) -> None:
    """Exit 0 when no task is open, 2 on timeout, 3 when tasks wait but no dispatcher is running."""
    start = time.monotonic()
    while True:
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
    if dispatcher_state(store) or any(t["status"] in OPEN for t in store.all()):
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
    print(f"config:   .delegate/config.toml {'found' if project.has_config else 'MISSING (run board init)'}")
    print(f"board:    {project.board['dir']} ({'git-ignored' if store.board_ignored() else 'NOT git-ignored'})")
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
    p = sub.add_parser("dispatch")
    p.add_argument("--watch", action="store_true", help="keep waiting for new tasks instead of exiting when idle")
    p.add_argument("--task-timeout", type=int, help="minutes before a worker is killed")
    p.add_argument("--idle-timeout", type=float, help="default minutes without output before a command counts as hung")
    for name in ("status", "inspect", "kill-cmd", "list", "doctor"):
        sub.add_parser(name)
    for name in ("show", "accept", "revert"):
        sub.add_parser(name).add_argument("id")
    p = sub.add_parser("requeue")
    p.add_argument("id")
    p.add_argument("--worker", help="hand the task to a different worker")
    p = sub.add_parser("reject")
    p.add_argument("id")
    p.add_argument("feedback")
    p = sub.add_parser("wait")
    p.add_argument("--timeout", type=int, default=3600, help="seconds")
    sub.add_parser("archive").add_argument("name")
    install.add_parser(sub)
    args = parser.parse_args()

    if args.cmd == "init":
        lead_only("init")
        install.run(args)
        return
    if args.cmd in ("add", "dispatch", "accept", "reject", "revert", "requeue", "kill-cmd", "archive"):
        lead_only(args.cmd)
    project = load()
    store = Store(project)
    {"add": cmd_add, "dispatch": cmd_dispatch, "status": cmd_status, "inspect": cmd_inspect,
     "kill-cmd": cmd_kill_cmd, "list": cmd_list, "show": cmd_show, "accept": cmd_accept,
     "reject": cmd_reject, "revert": cmd_revert, "requeue": cmd_requeue, "wait": cmd_wait,
     "archive": cmd_archive, "doctor": cmd_doctor}[args.cmd](project, store, args)
