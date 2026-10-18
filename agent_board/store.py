"""Task files, working-tree snapshots, and the brief a worker receives."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from .project import KIT_DIR, Project

PENDING, IN_PROGRESS, SUBMITTED = "pending", "in_progress", "submitted"
CHANGES_REQUESTED, ACCEPTED, WORKER_FAILED, REVERTED = "changes_requested", "accepted", "worker_failed", "reverted"
CLAIMABLE = (CHANGES_REQUESTED, PENDING)  # fixes are picked up before new work
OPEN = (PENDING, IN_PROGRESS, CHANGES_REQUESTED)

CORE_RULES = KIT_DIR / "kit" / "worker-rules.md"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, project: Project):
        self.project = project
        self.dir = project.board_dir

    # -- git

    def git(self, *args: str, env: dict[str, str] | None = None) -> str:
        result = subprocess.run(
            ["git", "-C", str(self.project.root), "-c", "core.safecrlf=false", *args],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
            env=env, check=True,
        )
        return result.stdout

    def snapshot(self) -> str:
        """Write the working tree (tracked + untracked, honouring .gitignore) to a git tree object.

        Uses a temporary index so the user's real index is never touched.
        """
        fd, index = tempfile.mkstemp(prefix="board-index-")
        os.close(fd)
        os.unlink(index)
        env = {**os.environ, "GIT_INDEX_FILE": index}
        try:
            try:
                self.git("read-tree", "HEAD", env=env)
            except subprocess.CalledProcessError:  # no commit yet
                self.git("read-tree", "--empty", env=env)
            self.git("add", "-A", env=env)
            return self.git("write-tree", env=env).strip()
        finally:
            Path(index).unlink(missing_ok=True)

    def board_ignored(self) -> bool:
        probe = self.dir / "T000.json"
        result = subprocess.run(["git", "-C", str(self.project.root), "check-ignore", "-q", str(probe)],
                                stdin=subprocess.DEVNULL, capture_output=True)
        return result.returncode == 0

    # -- tasks

    def path(self, task_id: str) -> Path:
        return self.dir / f"{task_id}.json"

    def load(self, task_id: str) -> dict:
        path = self.path(task_id.upper())
        if not path.exists():
            raise SystemExit(f"No task {task_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def write_json(self, path: Path, data: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def save(self, task: dict) -> None:
        task["updated"] = now()
        self.write_json(self.path(task["id"]), task)

    def all(self) -> list[dict]:
        if not self.dir.exists():
            return []
        tasks = [json.loads(p.read_text(encoding="utf-8")) for p in self.dir.glob("T[0-9][0-9][0-9].json")]
        return sorted(tasks, key=lambda t: t["id"])

    def worker_of(self, task: dict) -> str:
        return task.get("worker") or self.project.board["default_worker"]

    # -- brief

    def rules(self) -> str:
        parts = [CORE_RULES.read_text(encoding="utf-8")]
        project_rules = self.project.delegate_dir / "worker-rules.md"
        if project_rules.exists():
            parts.append(project_rules.read_text(encoding="utf-8-sig"))
        return "\n\n".join(parts)

    def brief(self, task: dict) -> str:
        """Everything the worker needs: rules, spec, and any review feedback."""
        parts = [self.rules(), "---", f"# Task id: {task['id']}", task["spec"]]
        for i, feedback in enumerate(task["feedback"], 1):
            parts += ["---", f"# Review feedback, round {i} (fix this first)", feedback]
        if task.get("attempt", 1) > 1:
            parts += ["---", "# Note: a previous worker stopped mid-task. Its edits may already be in the "
                      "working tree; check them and finish the task."]
        if task.get("hung_commands"):
            parts += ["---", "# Commands that hung in earlier runs (killed after producing no output)",
                      "\n".join(f"- `{c}`" for c in task["hung_commands"]),
                      "Do not run these again as they are: add a timeout, narrow them, or report the problem."]
        return "\n\n".join(parts)
