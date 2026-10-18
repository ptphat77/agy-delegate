"""The dispatcher: one fresh headless worker process per task, with hang detection.

No LLM sits in this loop. The dispatcher claims a task, starts the task's worker CLI with the
brief, follows its output, records its final message as the report, and moves on.

Hang detection: when the worker prints nothing for the idle timeout while it runs a tool, the
dispatcher kills the processes that tool started and keeps the worker (it sees the command
fail); if the worker then stays silent for another idle timeout, the whole worker is killed
and retried with the hung command named in its brief.

A process counts as the worker's own (not a command) if it existed while no tool was running.
This covers launcher shims (`claude.cmd` -> node) and helper servers the agent keeps.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

import psutil

from . import drivers
from .drivers import Driver, RunState
from .project import Project
from .store import (CHANGES_REQUESTED, CLAIMABLE, IN_PROGRESS, PENDING, SUBMITTED, WORKER_FAILED,
                    Store, now, read_json, retry)

POLL_S = float(os.environ.get("BOARD_POLL_S", 5))  # tests shorten it
STALE_S = 90  # a dispatcher silent for this long is considered dead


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
    match = re.search(r"^##\s+Verify\b[^\n]*\n(.*?)(?=^##\s|\Z)", spec, re.M | re.S)
    blocks = re.findall(r"^```[^\n]*\n(.*?)^```", match.group(1), re.M | re.S) if match else []
    lines = [line.strip() for block in blocks for line in block.splitlines()]
    return [line for line in lines if line and not line.startswith(("#", "<"))]


def verify_shell(conf: list[str] | None) -> list[str]:
    if conf:
        return list(conf)
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command"] if os.name == "nt" else ["sh", "-c"]


# ---------------------------------------------------------------- one task

class Dispatcher:
    def __init__(self, project: Project, store: Store, task_timeout: int, idle_timeout: float):
        self.project, self.store = project, store
        self.task_timeout, self.idle_timeout = task_timeout, idle_timeout

    def worker(self, task: dict) -> tuple[Driver, list[str]]:
        name = self.store.worker_of(task)
        driver = drivers.make(name, self.project.worker_conf(name))
        exe = driver.executable()
        if not exe:
            raise SystemExit(f"Worker '{name}' not found. Install: {driver.install_hint}")
        return driver, exe

    def claim(self, skip_workers: set[str]) -> dict | None:
        tasks = self.store.all()
        for task in tasks:
            if task["status"] == IN_PROGRESS:  # left over by a dispatcher that died
                return task
        for status in CLAIMABLE:
            for task in tasks:
                if task["status"] == status and self.store.worker_of(task) not in skip_workers:
                    task.update(status=IN_PROGRESS, claimed=now(), base_tree=self.store.snapshot(), attempt=1)
                    self.store.save(task)
                    return task
        return None

    def run(self, task: dict, driver: Driver, exe: list[str]) -> tuple[RunState, str]:
        """Run one fresh worker process on the task, killing what hangs; return (state, stderr)."""
        store = self.store
        stem = store.dir / f"{task['id']}-r{len(task['feedback']) + 1}-a{task['attempt']}"
        text = store.brief(task)
        brief_file = stem.with_suffix(".brief.md")
        brief_file.write_text(text, encoding="utf-8")
        conf = self.project.worker_conf(store.worker_of(task))
        model = drivers.resolve_model(conf, task.get("model"))
        cmd = driver.build(exe, model, self.task_timeout, brief_file)
        idle_min = task.get("idle_timeout") or self.idle_timeout
        env = {**os.environ, **(conf.get("env") or {}), "BOARD_WORKER": "1", "BOARD_TASK": task["id"]}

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
            while True:
                if not st.tool_running:
                    own |= {p.pid for p in descendants(proc.pid)}
                if st.step != state["step"]:
                    state["recent"] = [*state["recent"], f"{fmt(time.time() - started)} {st.step}"][-5:]
                state.update(step=st.step, worker_pids=sorted(own))
                heartbeat(store, state)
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
        return st, err_path.read_text(encoding="utf-8", errors="replace")

    def finish(self, task: dict, driver: Driver, st: RunState, stderr: str) -> str:
        """Record one worker run. Returns 'done', 'retry' or 'quota'."""
        store = self.store
        response = st.response.strip()
        usage = dict(st.usage)
        usage.setdefault("total_tokens", usage.get("input_tokens", 0) + usage.get("output_tokens", 0))
        task.setdefault("usage", []).append(usage)
        if "WORKER REPORT" in response:
            task.update(status=SUBMITTED, result_tree=store.snapshot())
            report = response[response.index("WORKER REPORT"):].strip().removesuffix("```").strip()  # models copy the template's fence
            task["reports"].append(report)
            store.save(task)
            self.verify(task)
            return "done"
        errors = stderr + st.error + "\n".join(st.tail[-20:])
        if any(m.lower() in errors.lower() for m in driver.markers()):
            task["status"] = CHANGES_REQUESTED if task["feedback"] else PENDING
            store.save(task)
            return "quota"
        if task["attempt"] < self.project.board["attempts"]:
            task["attempt"] += 1
            store.save(task)
            return "retry"
        task.update(status=WORKER_FAILED, result_tree=store.snapshot())
        task["reports"].append(f"NO REPORT after {task['attempt']} worker runs. Last output:\n"
                               f"{response[-2000:] or st.error or stderr[-2000:]}")
        store.save(task)
        return "done"

    def verify(self, task: dict) -> None:
        """Run the spec's Verify commands on the submitted tree and record the evidence in the task."""
        lines = verify_commands(task["spec"]) if self.project.board["verify"] else []
        if not lines:
            task.pop("verify", None)
            self.store.save(task)
            return
        shell = verify_shell(self.project.board.get("verify_shell"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("BOARD_")}
        stem = self.store.dir / f"{task['id']}-r{len(task['feedback']) + 1}"
        results = []
        heartbeat(self.store, {"task": task["id"], "worker": "verify", "attempt": task["attempt"],
                               "started": time.time(), "last_activity": time.time(), "step": "running Verify"})
        with open(stem.with_suffix(".verify.log"), "wb") as log:
            for line in lines:
                log.seek(0, os.SEEK_END)  # the previous command wrote through its own handle
                log.write(f"$ {line}\n".encode())
                log.flush()
                start = log.tell()
                proc = subprocess.Popen([*shell, line], cwd=self.project.root, stdin=subprocess.DEVNULL,
                                        stdout=log, stderr=subprocess.STDOUT, env=env)
                try:
                    code = proc.wait(timeout=self.idle_timeout * 60)
                except subprocess.TimeoutExpired:
                    kill_procs([*descendants(proc.pid), psutil.Process(proc.pid)])
                    code = "timeout"
                log.flush()
                with open(log.name, "rb") as f:
                    f.seek(start)
                    output = f.read().decode("utf-8", errors="replace").strip().splitlines()
                results.append({"command": line, "exit": code, "output": "\n".join(output[-15:])})
        task["verify"] = {"passed": all(r["exit"] == 0 for r in results), "at": now(), "commands": results}
        self.store.save(task)

    def loop(self, watch: bool) -> list[str]:
        """Work through open tasks; returns the workers that ran out of quota."""
        exhausted: set[str] = set()
        heartbeat(self.store, {"task": None})
        try:
            while True:
                task = self.claim(exhausted)
                if task is None:
                    if not watch:
                        break
                    heartbeat(self.store, {"task": None})
                    time.sleep(POLL_S)
                    continue
                name = self.store.worker_of(task)
                driver, exe = self.worker(task)
                print(f"{now()} {task['id']} [{name}] attempt {task['attempt']}: {task['title']}", flush=True)
                outcome = self.finish(task, driver, *self.run(task, driver, exe))
                print(f"{now()} {task['id']} -> {self.store.load(task['id'])['status']}", flush=True)
                if outcome == "quota":
                    print(f"{now()} worker '{name}' is out of quota; its tasks wait", flush=True)
                    exhausted.add(name)
        finally:
            try:
                retry(lambda: lock_path(self.store).unlink(missing_ok=True))
            except PermissionError:  # left behind; it goes stale after STALE_S
                pass
        return sorted(exhausted)
