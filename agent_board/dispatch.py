"""The dispatcher: one fresh headless worker process per task, with hang detection.

No LLM sits in this loop. The dispatcher claims a task, starts the task's worker CLI with the
brief, follows its output, records its final message as the report, and moves on.

Hang detection: when the worker prints nothing for the idle timeout while it runs a tool, the
dispatcher kills the processes that tool started and keeps the worker (it sees the command
fail); if the worker then stays silent for another idle timeout, the whole worker is killed
and retried with the hung command named in its brief.

A process counts as the worker's own (not a command) if it existed while no tool was running.
This covers launcher shims (`claude.cmd` -> node) and helper servers the agent keeps.

Parallel mode (`--parallel N`): up to N tasks run at once in the same working tree, but only
tasks whose `## Scope` paths do not overlap; a task without parseable scope runs alone.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

from . import drivers
from .drivers import Driver, RunState
from .project import Project
from .store import (ACCEPTED, CHANGES_REQUESTED, CLAIMABLE, IN_PROGRESS, LOCKING, NEEDS_ANSWER, OPEN, ORPHANED, PENDING,
                    SUBMITTED, WORKER_FAILED, Store, check_damage, destructive_commands, flag, glob_match, in_scope,
                    now, parse_report, read_json, report_issues, retry, scope_pathspec, scope_paths, scopes_overlap,
                    section_commands, set_flags)

POLL_S = float(os.environ.get("BOARD_POLL_S", 5))  # tests shorten it
STALE_S = 90  # a dispatcher silent for this long is considered dead
LEASE_S = float(os.environ.get("BOARD_LEASE_S", STALE_S))  # a task's lease lasts this long unless renewed
RENEW_S = min(30.0, LEASE_S / 3)


def fmt(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m{secs:02d}s"


# ---------------------------------------------------------------- lock / heartbeat

def lock_path(store: Store) -> Path:
    return store.dir / "_dispatcher.json"


def heartbeat(store: Store, state: dict) -> None:
    try:
        store.write_json(lock_path(store), {**state, "pid": os.getpid(), "last_seen": time.time()})
    except PermissionError:  # file still held by a reader after retries; the next poll writes again
        pass


def dispatcher_state(store: Store) -> dict | None:
    """The running dispatcher's last heartbeat, or None if no dispatcher is alive."""
    try:
        state = read_json(lock_path(store))
    except (OSError, ValueError):
        return None
    return state if time.time() - state.get("last_seen", 0) < STALE_S else None


def kill_worker_of(lease: dict) -> bool:
    """Kill the worker process a lease names, if it still runs (pid and start time must match,
    so a reused pid is never killed). Returns True if it was killed."""
    pid = lease.get("worker_pid")
    if not pid:
        return False
    try:
        proc = psutil.Process(pid)
        if lease.get("worker_ctime") and abs(proc.create_time() - lease["worker_ctime"]) > 1:
            return False
        kill_procs([*descendants(pid), proc])
        return True
    except psutil.Error:
        return False


def reap_orphans(store: Store) -> list[str]:
    """Mark `in_progress` tasks whose lease expired and that no live dispatcher runs as `orphaned`
    (their logs and base snapshot are kept; the next `dispatch` resumes them). A worker process the
    dead dispatcher left behind is killed: nobody would watch it or record its report. Tasks
    claimed by an older dispatcher (no lease) are left as they are."""
    state = dispatcher_state(store)
    running = {s["task"] for s in slots(state)}
    reaped = []
    for t in store.all():
        lease = t.get("lease")
        if t["status"] != IN_PROGRESS or not lease or t["id"] in running or lease.get("until", 0) > time.time():
            continue
        if state and state.get("pid") == lease.get("dispatcher_pid"):
            continue  # its own dispatcher is alive (between two attempts)
        killed = kill_worker_of(lease)

        def orphan(fresh: dict) -> bool:
            if fresh["status"] != IN_PROGRESS:
                return False
            fresh.update(status=ORPHANED, orphaned_at=now())
            fresh.setdefault("orphaned_runs", []).append({"at": now(), "lease": lease, "worker_killed": killed})
            return True
        store.update(t["id"], orphan)
        reaped.append(t["id"])
    return reaped


def requeue_orphans(store: Store) -> list[str]:
    """Put orphaned tasks back in the queue, keeping their base snapshot: the dead worker's edits
    stay part of the task's diff and the next worker is told to finish them."""
    ids = []
    for t in store.all():
        if t["status"] == ORPHANED:
            store.update(t["id"], lambda fresh: fresh.update(
                status=CHANGES_REQUESTED if fresh["feedback"] else PENDING, resume=True))
            ids.append(t["id"])
    return ids


def slots(state: dict | None) -> list[dict]:
    """The per-task states in a heartbeat (one per running task; empty when idle)."""
    if not state:
        return []
    if "slots" in state:
        return [s for _, s in sorted(state["slots"].items())]
    return [state] if state.get("task") else []  # heartbeat written by an older dispatcher


# ---------------------------------------------------------------- processes

def descendants(pid: int) -> list[psutil.Process]:
    try:
        return psutil.Process(pid).children(recursive=True)
    except psutil.NoSuchProcess:
        return []


def commands(state: dict) -> list[psutil.Process]:
    """Processes the worker started for its current tool call (not its own helpers)."""
    own = set(state.get("worker_pids") or [])
    return [p for p in descendants(state["worker_pid"]) if p.pid not in own] if state.get("worker_pid") else []


def kill_procs(procs: list[psutil.Process]) -> None:
    for proc in reversed(procs):
        try:
            proc.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(procs, timeout=10)


# ---------------------------------------------------------------- verify

def verify_commands(spec: str) -> list[str]:
    """The command lines in the fenced block(s) of the spec's `## Verify` section."""
    return section_commands(spec, "Verify")


def guard_commands(spec: str, configured: list[str] | None) -> list[str]:
    """`board.guard` from config followed by the spec's own `## Guard` block, without duplicates."""
    return list(dict.fromkeys([*(configured or []), *section_commands(spec, "Guard")]))


def failed_commands(result: dict | None) -> set[str]:
    return {r["command"] for r in (result or {}).get("commands", []) if r["exit"] != 0}


def preexisting_failures(task: dict) -> list[str]:
    """Guard commands that failed after the task and had already failed in the baseline run
    (before the worker started). Empty without a baseline."""
    return sorted(failed_commands(task.get("guard")) & failed_commands(task.get("guard_baseline")))


def test_count(result: dict | None) -> int | None:
    """Tests counted in a Verify/Guard result by `board.test_count_regex` (None when not counted)."""
    counts = [c["test_count"] for c in (result or {}).get("commands", []) if "test_count" in c]
    return sum(counts) if counts else None


def verify_shell(conf: list[str] | None) -> list[str]:
    if conf:
        return list(conf)
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command"] if os.name == "nt" else ["sh", "-c"]


def child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for workers and Verify: without the board's own `uv run --script` venv.

    Otherwise every `uv run` in the project warns that VIRTUAL_ENV does not match its `.venv`.
    A VIRTUAL_ENV the user set (pointing elsewhere) is kept.
    """
    env = dict(os.environ if base is None else base)
    venv = env.get("VIRTUAL_ENV")
    if venv:
        try:
            same = Path(venv).resolve() == Path(sys.prefix).resolve()
        except OSError:
            same = False
        if same:
            env.pop("VIRTUAL_ENV")
    return env


@contextlib.contextmanager
def keepalive(callback):
    """Call `callback()` every min(30, STALE_S/3, LEASE_S/3) seconds from a background thread while the
    block runs, so a long command does not make the dispatcher look dead (see `dispatcher_state`)."""
    if callback is None:
        yield
        return
    stop = threading.Event()
    interval = min(30.0, STALE_S / 3, LEASE_S / 3)

    def tick() -> None:
        while not stop.wait(interval):
            try:
                callback()
            except Exception:  # a failed renewal must not kill the command; the next tick tries again
                pass

    thread = threading.Thread(target=tick, name="board-keepalive", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=10)


def run_commands(project: Project, log_path: Path, lines: list[str], timeout_min: float | None = None,
                 renew=None) -> dict:
    """Run command lines one by one from the repo root, writing their output to `log_path`;
    return {passed, at, commands} for the task JSON. With `board.test_count_regex` set, each
    command also records `test_count`: the sum of the regex's first group over its whole output.
    `renew` is called periodically while the commands run (heartbeat and lease renewal)."""
    shell = verify_shell(project.board.get("verify_shell"))
    env = {k: v for k, v in child_env().items() if not k.startswith("BOARD_")}
    timeout_min = timeout_min or project.board["idle_timeout"]
    count_regex = project.board.get("test_count_regex") or ""
    results = []
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "wb") as log, keepalive(renew):
        for line in lines:
            log.seek(0, os.SEEK_END)  # the previous command wrote through its own handle
            log.write(f"$ {line}\n".encode())
            log.flush()
            start = log.tell()
            proc = subprocess.Popen([*shell, line], cwd=project.root, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, env=env)
            try:
                code = proc.wait(timeout=timeout_min * 60)
            except subprocess.TimeoutExpired:
                kill_procs([*descendants(proc.pid), psutil.Process(proc.pid)])
                code = "timeout"
            log.flush()
            with open(log.name, "rb") as f:
                f.seek(start)
                text = f.read().decode("utf-8", errors="replace").strip()
            result = {"command": line, "exit": code, "output": "\n".join(text.splitlines()[-15:])}
            if count_regex:
                result["test_count"] = sum(int(m) for m in re.findall(count_regex, text) if str(m).isdigit())
            results.append(result)
    return {"passed": all(r["exit"] == 0 for r in results), "at": now(), "commands": results}


# ---------------------------------------------------------------- final guard

FINAL_GUARD_FILE = "_final_guard.json"


def final_guard_commands(project: Project) -> list[str]:
    """`board.final_guard`, or `board.guard` when it is not set."""
    configured = project.board.get("final_guard")
    return list(configured if configured is not None else project.board.get("guard") or [])


def run_final_guard(project: Project, store: Store, lock=None, renew=None) -> dict | None:
    """Run the final guard once on the current tree (all tasks' work together), save the result
    in `<board>/_final_guard.json` and re-check every finished task for damage. None when no
    final guard is configured."""
    lines = final_guard_commands(project)
    if not lines:
        return None
    tree = store.snapshot()
    with lock or contextlib.nullcontext():
        result = run_commands(project, store.dir / "final-guard.log", lines, renew=renew)
    result.update(tree=tree, tasks=[t["id"] for t in store.all()])
    store.write_json(store.dir / FINAL_GUARD_FILE, result)
    check_damage(store, tree)
    return result


def final_guard_state(store: Store) -> dict | None:
    try:
        return read_json(store.dir / FINAL_GUARD_FILE)
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- one task

class Dispatcher:
    def __init__(self, project: Project, store: Store, task_timeout: int, idle_timeout: float,
                 parallel: int = 1):
        self.project, self.store = project, store
        self.task_timeout, self.idle_timeout = task_timeout, idle_timeout
        self.parallel = max(1, parallel)
        self._slots: dict[str, dict] = {}       # task id -> its heartbeat state
        self._beat_lock = threading.Lock()
        self._guard_lock = threading.Lock()     # Guard commands are broad: never two at once
        self._damage_lock = threading.Lock()    # one cross-task damage check at a time
        self.exhausted: set[str] = set()        # quota keys ("worker (model m)") out of quota this run
        self.since_final = 0                    # tasks finished since the last final guard

    # -- heartbeat

    def beat(self, task_id: str | None = None, state: dict | None = None) -> None:
        """Record one slot's state (None removes the slot) and write the heartbeat file."""
        with self._beat_lock:
            if task_id is not None:
                if state is None:
                    self._slots.pop(task_id, None)
                else:
                    self._slots[task_id] = dict(state)
            heartbeat(self.store, {"slots": dict(self._slots), "parallel": self.parallel})

    def worker(self, task: dict) -> tuple[Driver, list[str]]:
        name = self.store.worker_of(task)
        driver = drivers.make(name, self.project.worker_conf(name))
        exe = driver.executable()
        if not exe:
            raise SystemExit(f"Worker '{name}' not found. Install: {driver.install_hint}")
        return driver, exe

    def quota_key(self, task: dict) -> str:
        """Quota is tracked per worker and model: one model running out must not stop the others."""
        name = self.store.worker_of(task)
        model = drivers.resolve_model(self.project.worker_conf(name), task.get("model"))
        return f"{name} (model {model})" if model else f"{name} (its default model)"

    def claim(self, skip_workers: set[str], running: dict[str, list[str]] | None = None) -> dict | None:
        """Next task to run, or None. `running` maps the ids of tasks already running to their scopes;
        a task is only claimed if its scope overlaps none of them and its `after` tasks are done.
        `skip_workers` holds quota keys (see `quota_key`) that ran out of quota."""
        running = running or {}
        tasks = self.store.all()
        by_id = {t["id"]: t for t in tasks}

        def fits(task: dict) -> bool:
            if any(by_id.get(dep, {}).get("status") in (*OPEN, ORPHANED) for dep in task.get("after") or []):
                return False
            if any(by_id.get(dep, {}).get("status") != ACCEPTED for dep in task.get("after_accepted") or []):
                return False
            scope = scope_paths(task["spec"])
            return not any(scopes_overlap(scope, other) for other in running.values())

        for task in tasks:
            if task["status"] == IN_PROGRESS and task["id"] not in running and fits(task):
                task["lease"] = self.new_lease()
                self.store.save(task)
                return task  # left over by a dispatcher that died, or a retry
        for status in CLAIMABLE:
            for task in tasks:
                if task["status"] == status and self.quota_key(task) not in skip_workers and fits(task):
                    resume = task.pop("resume", False) and task.get("base_tree")
                    task.update(status=IN_PROGRESS, claimed=now(), attempt=1, resumed=bool(resume),
                                base_tree=task["base_tree"] if resume else self.store.snapshot(),
                                lease=self.new_lease())
                    self.store.save(task)
                    return task
        return None

    def new_lease(self, proc: subprocess.Popen | None = None) -> dict:
        """Who runs the task and until when: renewed while the worker runs, so `reap_orphans` can
        tell a task whose dispatcher died from one that is running."""
        lease = {"dispatcher_pid": os.getpid(), "until": time.time() + LEASE_S}
        if proc is not None:
            try:
                lease.update(worker_pid=proc.pid, worker_ctime=psutil.Process(proc.pid).create_time())
            except psutil.Error:
                lease["worker_pid"] = proc.pid
        return lease

    def run(self, task: dict, driver: Driver, exe: list[str]) -> tuple[RunState, str]:
        """Run one fresh worker process on the task, killing what hangs; return (state, stderr)."""
        store = self.store
        stem = store.run_stem(task)
        text = store.brief(task)
        brief_file = stem.with_suffix(".brief.md")
        brief_file.write_text(text, encoding="utf-8")
        conf = self.project.worker_conf(store.worker_of(task))
        model = drivers.resolve_model(conf, task.get("model"))
        cmd = driver.build(exe, model, self.task_timeout, brief_file)
        if isinstance(driver, drivers.Claude) and self.project.board.get("block_destructive", True):
            cmd += ["--settings", str(self.write_command_hook(stem))]
        idle_min = task.get("idle_timeout") or self.idle_timeout
        max_tokens = int(self.project.board.get("max_tokens") or 0)
        env = {**child_env(), **(conf.get("env") or {}), "BOARD_WORKER": "1", "BOARD_TASK": task["id"]}

        out_path, err_path = stem.with_suffix(".out.log"), stem.with_suffix(".err.log")
        st = RunState()
        started = time.time()
        deadline = started + self.task_timeout * 60 + 120  # backstop in case the CLI ignores its own timeout
        state = {"task": task["id"], "worker": store.worker_of(task), "attempt": task["attempt"],
                 "started": started, "last_activity": started, "step": st.step, "recent": []}
        offset, cmd_killed_at = 0, None
        own: set[int] = set()
        with open(out_path, "wb") as out, open(err_path, "wb") as err:
            def note(message: str) -> None:
                err.write(f"\n[board {now()}] {message}\n".encode())
                err.flush()

            def kill_worker(reason: str) -> None:
                note(reason)
                kill_procs([*descendants(proc.pid), psutil.Process(proc.pid)])

            stdin = subprocess.PIPE if driver.reads_stdin() else subprocess.DEVNULL
            try:
                proc = subprocess.Popen(cmd, cwd=self.project.root, stdin=stdin, stdout=out, stderr=err, env=env)
            except OSError as exc:
                note(f"could not start {cmd[0]}: {exc}")
                return st, err_path.read_text(encoding="utf-8", errors="replace")
            if proc.stdin:
                try:
                    proc.stdin.write(text.encode("utf-8"))
                    proc.stdin.close()
                except OSError:
                    pass  # the worker exited before reading; its stderr says why
            state["worker_pid"] = proc.pid
            task["lease"] = self.new_lease(proc)
            store.save(task)
            renewed = time.time()
            while True:
                if time.time() - renewed > RENEW_S:
                    task["lease"] = self.new_lease(proc)
                    store.save(task)
                    renewed = time.time()
                if not st.tool_running:
                    own |= {p.pid for p in descendants(proc.pid)}
                if st.step != state["step"]:
                    state["recent"] = [*state["recent"], f"{fmt(time.time() - started)} {st.step}"][-5:]
                state.update(step=st.step, worker_pids=sorted(own))
                self.beat(task["id"], state)
                try:
                    proc.wait(timeout=POLL_S)
                    exited = True
                except subprocess.TimeoutExpired:
                    exited = False
                with open(out_path, "rb") as f:
                    f.seek(offset)
                    chunk = f.read()
                complete = chunk[:chunk.rfind(b"\n") + 1] if not exited else chunk
                offset += len(complete)
                for line in complete.decode("utf-8", errors="replace").splitlines():
                    if line.strip():
                        driver.feed(line.rstrip("\r"), st)
                        state["last_activity"], cmd_killed_at = time.time(), None
                used = st.usage.get("total_tokens") or st.usage.get("input_tokens", 0) + st.usage.get("output_tokens", 0)
                if max_tokens and used > max_tokens and not st.over_budget:
                    # also when the worker just exited: usage that arrives in its last output counts, and a run
                    # that ended over budget without a report must not be retried
                    st.over_budget = f"this worker run used {used:,} tokens, over board.max_tokens = {max_tokens:,}"
                    if not exited:
                        kill_worker(f"killed worker: {st.over_budget}")
                        break
                if exited:
                    break
                idle = time.time() - state["last_activity"]
                if time.time() > deadline:
                    kill_worker(f"killed worker: total timeout {self.task_timeout}m")
                    break
                if cmd_killed_at is None and idle > idle_min * 60:
                    procs = commands(state) if st.tool_running else []
                    if procs:  # stuck on a command: kill it, keep the worker so it sees the failure
                        hung = st.step.removeprefix("running ")
                        task.setdefault("hung_commands", []).append(hung)
                        store.save(task)
                        note(f"killed hung command after {fmt(idle)} without output: {hung}")
                        kill_procs(procs)
                    cmd_killed_at = time.time()
                elif cmd_killed_at is not None and time.time() - cmd_killed_at > idle_min * 60:
                    kill_worker(f"killed worker: silent for {fmt(time.time() - state['last_activity'])}")
                    break
        if st.commands:
            stem.with_suffix(".commands.log").write_text("\n".join(st.commands) + "\n", encoding="utf-8")
        return st, err_path.read_text(encoding="utf-8", errors="replace")

    def write_command_hook(self, stem: Path) -> Path:
        """Claude Code settings for one worker run: a PreToolUse hook that blocks destructive shell
        commands (`board check-command`) before they run. Paths are quoted for folders with spaces."""
        board_py = (Path(__file__).resolve().parents[1] / "board.py").as_posix()
        command = f'"{Path(sys.executable).as_posix()}" "{board_py}" check-command'
        settings = {"hooks": {"PreToolUse": [{"matcher": "Bash|PowerShell",
                                              "hooks": [{"type": "command", "command": command, "timeout": 30}]}]}}
        path = stem.with_suffix(".settings.json")
        path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        return path

    def check_commands(self, task: dict, commands: list[str]) -> None:
        """Flag destructive commands of this run (see `destructive_commands`). Each hit records in
        `affects` the other unfinished or finished tasks whose scope its paths touch."""
        hits = destructive_commands(commands, scope_paths(task["spec"]), self.project.root)
        if not hits:
            return
        others = [t for t in self.store.all() if t["id"] != task["id"]
                  and t["status"] in (*LOCKING, SUBMITTED, ACCEPTED, NEEDS_ANSWER)]
        for hit in hits:
            hit["affects"] = [t["id"] for t in others
                              if "." in hit["paths"] or scopes_overlap(hit["paths"], scope_paths(t["spec"]))]
            hit["at"] = now()
        task.setdefault("destructive", []).extend(hits)
        set_flags(task, "destructive", [
            flag("danger", f"ran `{h['command'][:160]}` ({h['reason']}"
                 + (f"; touches the scope of {', '.join(h['affects'])}" if h["affects"] else "") + ")",
                 h["paths"], affects=h["affects"]) for h in task["destructive"]])

    def finish(self, task: dict, driver: Driver, st: RunState, stderr: str) -> str:
        """Record one worker run. Returns 'done', 'retry' or 'quota'.
        A report goes to Verify; a question stops the task until the lead answers it."""
        store = self.store
        response = st.response.strip()
        usage = dict(st.usage)
        usage.setdefault("total_tokens", usage.get("input_tokens", 0) + usage.get("output_tokens", 0))
        task.setdefault("usage", []).append(usage)
        warn_tokens = int(self.project.board.get("warn_tokens") or 0)
        spent = sum(u.get("total_tokens", 0) for u in task["usage"])
        set_flags(task, "tokens", [flag(
            "warn", f"used {spent:,} tokens over {len(task['usage'])} run(s), above board.warn_tokens = "
                    f"{warn_tokens:,}: split the task or tighten its spec (Context files, exact names) next time")]
                  if warn_tokens and spent > warn_tokens else [])
        self.check_commands(task, st.commands)
        if "WORKER REPORT" in response:
            self.submit(task, SUBMITTED)
            report = response[response.index("WORKER REPORT"):].strip().removesuffix("```").strip()  # models copy the template's fence
            task["reports"].append(report)
            self.check_report(task, report)
            store.save(task)
            self.verify(task)
            self.check_others(task)
            return "done"
        if "WORKER QUESTION" in response:
            question = response[response.index("WORKER QUESTION"):].strip().removesuffix("```").strip()
            self.submit(task, NEEDS_ANSWER)
            task.setdefault("questions", []).append(question)
            store.save(task)
            self.check_others(task)
            return "done"
        errors = stderr + st.error + "\n".join(st.tail[-20:])
        markers = [m.lower() for m in driver.markers()]
        if any(m in errors.lower() for m in markers):
            task["status"] = CHANGES_REQUESTED if task["feedback"] else PENDING
            hits = [line.strip() for line in errors.splitlines() if any(m in line.lower() for m in markers)]
            task["quota_note"] = (hits[0] if hits else "")[:300]
            self.on_quota(task)
            store.save(task)
            return "quota"
        if st.over_budget:  # a retry would spend another budget: stop and let the lead decide
            self.submit(task, WORKER_FAILED)
            task["reports"].append(
                f"OVER TOKEN BUDGET: {st.over_budget}. Not retried. Split the task, add `## Context files` and exact "
                "names to the spec, or raise board.max_tokens, then `board requeue`.")
            store.save(task)
            self.check_others(task)
            return "done"
        if task["attempt"] < self.project.board["attempts"]:
            task["attempt"] += 1
            store.save(task)
            return "retry"
        self.submit(task, WORKER_FAILED)
        task["reports"].append(f"NO REPORT after {task['attempt']} worker runs. Last output:\n"
                               f"{response[-2000:] or st.error or stderr[-2000:]}")
        store.save(task)
        self.check_others(task)
        return "done"

    def submit(self, task: dict, status: str) -> None:
        """End a worker run: snapshot the tree the task now owns and drop its stale damage flags."""
        task.update(status=status, result_tree=self.store.snapshot(), submitted_at=now())
        set_flags(task, "damaged", [])

    def check_others(self, task: dict) -> None:
        """After a run, check that no finished task's files changed (see `check_damage`). Tasks
        this dispatcher is still handling are skipped: their threads hold their JSON."""
        with self._damage_lock:
            with self._beat_lock:
                busy = set(self._slots) - {task["id"]}
            skip = busy | {task["id"]}
            found = check_damage(self.store, task["result_tree"], skip=skip)
            if found and self.project.board.get("auto_restore_victims"):
                restored = self.auto_restore(found)
                if restored:
                    # compare against the tree this task finished with, plus the files just put back
                    tree = self.store.overlay_tree(task["result_tree"], self.store.snapshot(), restored)
                    check_damage(self.store, tree, skip=skip)

    def auto_restore(self, found: dict[str, list[str]]) -> list[str]:
        """`board.auto_restore_victims`: put back the files of a finished task that another WORKER
        task changed or deleted (the damage flag names it among its `culprits`: tasks whose own diff touched
        the file or whose command deleted it; `suspects` also lists tasks that merely ran meanwhile, which
        proves nothing). Applies the victim's
        saved changes only when they apply cleanly; never touches damage the lead or an unknown
        process may have caused on purpose. Recorded on the victim (`auto_restored`, flag).
        Returns the files put back."""
        restored_files: list[str] = []
        for victim_id, files in found.items():
            victim = self.store.load(victim_id)
            damage = next((f for f in victim.get("flags", []) if f["kind"] == "damaged"), None)
            files = [p for p in files if p in (damage or {}).get("culprit_files", [])]
            if not damage or not damage.get("culprits") or not files or not victim.get("result_tree"):
                continue
            outcome, _ = self.store.restore_task_files(victim, files)
            if outcome != "restored":
                continue
            suspects = list(damage["culprits"])
            note = f"restored automatically after {', '.join(suspects)} changed them: {', '.join(files)}"

            def record(fresh: dict, files=files, suspects=suspects, note=note) -> None:
                fresh.setdefault("auto_restored", []).append({"at": now(), "files": files, "suspects": suspects})
                set_flags(fresh, "auto_restored", [flag("warn", note, files, suspects=suspects)])

            self.store.update(victim_id, record)
            restored_files += files
            print(f"{now()} {victim_id}: {note}", flush=True)
        return restored_files

    def on_quota(self, task: dict) -> None:
        """Mark the task's worker+model as exhausted and, when the worker lists `quota_fallback`
        aliases, move the task to the first one that has not run out yet (it is claimed again)."""
        key = self.quota_key(task)
        self.exhausted.add(key)
        conf = self.project.worker_conf(self.store.worker_of(task))
        for alias in conf.get("quota_fallback") or []:
            candidate = {**task, "model": alias}
            if self.quota_key(candidate) not in self.exhausted:
                task.setdefault("model_history", []).append(
                    {"at": now(), "from": task.get("model"), "to": alias, "reason": "quota"})
                task["model"] = alias
                return

    def check_report(self, task: dict, report: str) -> None:
        """Parse the report into `report_fields` and record in `report_issues` what is missing
        or does not match the files changed (in its scope this run; anywhere, all rounds)."""
        fields = parse_report(report)
        store, result = self.store, task["result_tree"]
        scope = scope_pathspec(scope_paths(task["spec"]))
        in_scope = store.changed_files(task["base_tree"], result, scope or None)
        changed = store.changed_files(task.get("first_base_tree") or task["base_tree"], result)
        task.update(report_fields=fields, report_issues=report_issues(fields, in_scope, changed))
        self.check_deletions(task)

    def check_deletions(self, task: dict) -> None:
        """Flag files this run deleted outside its scope (the worst scope violation) and deleted
        test files (`board.test_globs`): a Guard stays green when the failing test is gone.
        Files in the scope of a task that ran at the same time are that task's business."""
        scope = scope_paths(task["spec"])
        claimed = task.get("claimed") or ""
        parallel = [scope_paths(t["spec"]) for t in self.store.all() if t["id"] != task["id"]
                    and (t["status"] == IN_PROGRESS or (t.get("submitted_at") or "") >= claimed)]
        deleted = [p for s, p in self.store.changes(task["base_tree"], task["result_tree"]) if s == "D"
                   and not any(other and in_scope(p, other) for other in parallel)]
        outside = [p for p in deleted if scope and not in_scope(p, scope)]
        set_flags(task, "deleted", [flag("danger", f"deleted outside its scope: {', '.join(outside)}", outside)]
                  if outside else [])
        globs = self.project.board.get("test_globs") or []
        tests = [p for p in deleted if any(glob_match(p, g) for g in globs)]
        tests_out = [p for p in tests if p in outside]
        tests_in = [p for p in tests if p not in outside]
        set_flags(task, "tests", [
            *([flag("danger", f"deleted test files outside its scope: {', '.join(tests_out)}", tests_out)]
              if tests_out else []),
            *([flag("warn", f"deleted test files in its scope (check the spec asked for it): "
                            f"{', '.join(tests_in)}", tests_in)] if tests_in else [])])

    # -- verify / guard

    def run_commands(self, task: dict, lines: list[str], label: str) -> dict:
        """Run command lines from the repo root; return {passed, at, commands} for the task JSON."""
        state = {"task": task["id"], "worker": label.lower(), "attempt": task["attempt"],
                 "started": time.time(), "last_activity": time.time(), "step": f"running {label}"}
        self.beat(task["id"], state)
        log = self.store.dir / f"{task['id']}-r{len(task['feedback']) + 1}.{label.lower()}.log"

        def renew() -> None:  # the main thread waits on the command: only this thread writes the task
            self.beat(task["id"], state)
            if task.get("status") == IN_PROGRESS:
                task["lease"] = self.new_lease()
                self.store.save(task)

        return run_commands(self.project, log, lines, self.idle_timeout, renew=renew)

    def baseline(self, task: dict) -> None:
        """Run the Guard before the worker starts (first round only, `board.guard_baseline`), so
        `verify` can tell failures that already existed from the ones the task caused."""
        if not self.project.board.get("guard_baseline") or "guard_baseline" in task or not self.project.board["verify"]:
            return
        guard = guard_commands(task["spec"], self.project.board.get("guard"))
        if not guard:
            return
        with self._guard_lock:
            task["guard_baseline"] = self.run_commands(task, guard, "Baseline")
        self.store.save(task)

    def verify(self, task: dict) -> None:
        """Run the spec's Verify commands, then the Guard commands, on the submitted tree and
        record the evidence in the task."""
        enabled = self.project.board["verify"]
        lines = verify_commands(task["spec"]) if enabled else []
        if lines:
            serial = self._guard_lock if self.project.board.get("verify_serial") else contextlib.nullcontext()
            with serial:
                task["verify"] = self.run_commands(task, lines, "Verify")
        else:
            task.pop("verify", None)
        guard = guard_commands(task["spec"], self.project.board.get("guard")) if enabled else []
        if guard:
            with self._guard_lock:
                task["guard"] = self.run_commands(task, guard, "Guard")
            task["guard"]["preexisting"] = preexisting_failures(task)
        else:
            task.pop("guard", None)
        before, after = test_count(task.get("guard_baseline")), test_count(task.get("guard"))
        set_flags(task, "test_count", [flag("warn", f"the Guard ran fewer tests than before the worker started: "
                                                    f"{before} -> {after}")]
                  if before is not None and after is not None and after < before else [])
        self.store.save(task)

    def final_guard(self) -> None:
        """The board just emptied: run the final guard on everything the tasks produced."""
        self.since_final = 0
        if not final_guard_commands(self.project):
            return
        state = {"task": "final guard", "worker": "board", "attempt": 1, "started": time.time(),
                 "last_activity": time.time(), "step": "running Final guard"}
        self.beat("final", state)
        try:
            result = run_final_guard(self.project, self.store, self._guard_lock, renew=lambda: self.beat("final", state))
        finally:
            self.beat("final", None)
        print(f"{now()} final guard: {'ok' if result['passed'] else 'FAIL'}", flush=True)

    # -- loop

    def process(self, task: dict) -> tuple[str, str]:
        """Run the task until it is done, retried or out of quota; returns (quota key, outcome)."""
        name = self.store.worker_of(task)
        key = self.quota_key(task)
        try:
            driver, exe = self.worker(task)
            print(f"{now()} {task['id']} [{name}] attempt {task['attempt']}: {task['title']}", flush=True)
            self.baseline(task)
            outcome = self.finish(task, driver, *self.run(task, driver, exe))
            print(f"{now()} {task['id']} -> {self.store.load(task['id'])['status']}", flush=True)
            return key, outcome
        finally:
            self.beat(task["id"], None)

    def loop(self, watch: bool) -> list[str]:
        """Work through open tasks; returns the worker+model keys that ran out of quota."""
        exhausted = self.exhausted
        running: dict[str, tuple[concurrent.futures.Future, list[str]]] = {}
        self.beat()
        try:
            with concurrent.futures.ThreadPoolExecutor(self.parallel, thread_name_prefix="board") as pool:
                while True:
                    for task_id, (future, _) in list(running.items()):
                        if future.done():
                            del running[task_id]
                            self.since_final += 1
                            key, outcome = future.result()
                            if outcome == "quota":
                                t = self.store.load(task_id)
                                note = f": {t['quota_note']}" if t.get("quota_note") else ""
                                moved = (f"; {task_id} moves to model {t['model']}"
                                         if self.quota_key(t) != key else "; its tasks wait")
                                print(f"{now()} {key} is out of quota{note}{moved}", flush=True)
                                exhausted.add(key)
                    while len(running) < self.parallel:
                        task = self.claim(exhausted, {tid: scope for tid, (_, scope) in running.items()})
                        if task is None:
                            break
                        running[task["id"]] = (pool.submit(self.process, task), scope_paths(task["spec"]))
                    if running:
                        concurrent.futures.wait([f for f, _ in running.values()], timeout=POLL_S,
                                                return_when=concurrent.futures.FIRST_COMPLETED)
                        continue
                    if self.since_final and not any(t["status"] in OPEN for t in self.store.all()):
                        self.final_guard()
                    if not watch:
                        break
                    self.beat()
                    time.sleep(POLL_S)
        finally:
            try:
                retry(lambda: lock_path(self.store).unlink(missing_ok=True))
            except PermissionError:  # left behind; it goes stale after STALE_S
                pass
        return sorted(exhausted)
