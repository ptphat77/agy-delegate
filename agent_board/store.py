"""Task files, working-tree snapshots, and the brief a worker receives."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from .project import KIT_DIR, Project

PENDING, IN_PROGRESS, SUBMITTED = "pending", "in_progress", "submitted"
CHANGES_REQUESTED, ACCEPTED, WORKER_FAILED, REVERTED = "changes_requested", "accepted", "worker_failed", "reverted"
NEEDS_ANSWER = "needs_answer"  # the worker stopped with a question for the lead
CLAIMABLE = (CHANGES_REQUESTED, PENDING)  # fixes are picked up before new work
OPEN = (PENDING, IN_PROGRESS, CHANGES_REQUESTED)
LOCKING = (IN_PROGRESS, NEEDS_ANSWER)  # tasks whose scope the lead must not edit
REPORT_FIELDS = ("Files", "Verify", "Behaviour changes", "Notes")

CORE_RULES = KIT_DIR / "kit" / "worker-rules.md"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def retry(action, attempts: int = 20, delay: float = 0.05):
    """Run `action`, retrying while Windows reports the file as in use by another process.

    Windows refuses to replace or delete a file that another process has open (WinError 5/32),
    so a `status` or `wait` reading a board file can briefly block the dispatcher's write.
    """
    for i in range(attempts):
        try:
            return action()
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(delay * (i + 1))


def read_json(path: Path) -> dict:
    return json.loads(retry(lambda: path.read_text(encoding="utf-8")))


# ---------------------------------------------------------------- spec sections

def section(spec: str, name: str) -> str:
    """The body of the spec's `## <name>` section ('' if missing)."""
    match = re.search(rf"^##\s+{re.escape(name)}\b[^\n]*\n(.*?)(?=^##\s|\Z)", spec, re.M | re.S)
    return match.group(1) if match else ""


def replace_sections(spec: str, update: str, names: tuple[str, ...] = ("Scope", "Verify")) -> tuple[str, list[str]]:
    """Replace (or append) the spec's `## <name>` sections with the ones present in `update`.

    Lets an answer or feedback file correct the spec it answers (a wider Scope, a Verify
    command that does not exist); returns the new spec and the names of the sections replaced.
    """
    replaced: list[str] = []
    for name in names:
        pattern = re.compile(rf"^##\s+{re.escape(name)}\b[^\n]*\n.*?(?=^##\s|\Z)", re.M | re.S)
        match = pattern.search(update)
        if not match:
            continue
        block = match.group(0).rstrip() + "\n\n"
        spec = pattern.sub(lambda _: block, spec, count=1) if pattern.search(spec) else spec.rstrip() + "\n\n" + block
        replaced.append(name)
    return spec, replaced


def section_commands(spec: str, name: str) -> list[str]:
    """The command lines in the fenced block(s) of a spec section such as `## Verify`."""
    blocks = re.findall(r"^```[^\n]*\n(.*?)^```", section(spec, name), re.M | re.S)
    lines = [line.strip() for block in blocks for line in block.splitlines()]
    return [line for line in lines if line and not line.startswith(("#", "<"))]


def scope_paths(spec: str) -> list[str]:
    """Paths the worker may modify: the backticked paths in the first bullet list of `## Scope`
    (the read-only references that follow form a separate list).

    A stray non-path token only makes the scope wider (more conservative). Empty when the spec
    names no paths; such a task never runs in parallel with another.
    """
    paths: list[str] = []
    for line in section(spec, "Scope").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.startswith(("- ", "* ")):
            if paths:
                break  # end of the first list
            continue
        for token in re.findall(r"`([^`\s]+)`", stripped):
            path = token.removeprefix("./").rstrip("/")
            if re.fullmatch(r"[\w.\-/*?\[\]]+", path) and ("/" in path or "." in path) and path not in paths:
                paths.append(path)
    return paths


def parse_report(report: str) -> dict[str, str]:
    """The fields of a `WORKER REPORT` (see kit/worker-rules.md): `Verify` holds the command
    line followed by its pasted output."""
    fields: dict[str, list[str]] = {}
    current = None
    pattern = re.compile(rf"^({'|'.join(map(re.escape, REPORT_FIELDS))}):\s*(.*)$")
    for line in report.splitlines()[1:]:
        match = pattern.match(line.strip())
        if match:
            current = match.group(1)
            fields[current] = [match.group(2).strip()]
        elif current:
            fields[current].append(line.rstrip())
    return {name: "\n".join(lines).strip() for name, lines in fields.items()}


def report_paths(files: str) -> list[str]:
    """The paths named on a report's `Files:` line ([] for "none")."""
    items = [item.strip().strip("`").removeprefix("./").rstrip("/") for item in re.split(r"[,\n]", files)]
    return [item for item in items if item and item.lower() not in ("none", "-", "n/a")]


def report_issues(fields: dict[str, str], changed_in_scope: list[str], changed: list[str]) -> list[str]:
    """What is missing or does not match the diff in a parsed report. `changed_in_scope` are the
    files the task changed in its scope, `changed` every file changed while it ran."""
    issues = [f"report has no '{name}:' line" for name in REPORT_FIELDS if name not in fields]
    if "Verify" in fields and len(fields["Verify"].splitlines()) < 2:
        issues.append("report has no Verify output under the command")
    if "Files" in fields:
        reported = report_paths(fields["Files"])
        covers = lambda path: any(path == r or path.startswith(r + "/") for r in reported)
        if missing := [path for path in changed_in_scope if not covers(path)]:
            issues.append(f"changed but not in 'Files:': {', '.join(missing)}")
        if extra := [r for r in reported if not any(c == r or c.startswith(r + "/") for c in changed)]:
            issues.append(f"in 'Files:' but unchanged: {', '.join(extra)}")
    return issues


def _literal_prefix(path: str) -> str:
    """The part of a path before any glob character."""
    return re.split(r"[*?\[]", path, maxsplit=1)[0].rstrip("/")


def scopes_overlap(a: list[str], b: list[str]) -> bool:
    """True if a path of one scope equals or contains a path of the other. An unknown scope overlaps all."""
    if not a or not b:
        return True
    for x in map(_literal_prefix, a):
        for y in map(_literal_prefix, b):
            if not x or not y or x == y or y.startswith(x + "/") or x.startswith(y + "/"):
                return True
    return False


def scope_pathspec(paths: list[str]) -> list[str]:
    return [f":(glob){p}" if any(c in p for c in "*?[") else p for p in paths]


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

    def changed_files(self, a: str, b: str, pathspec: list[str] | None = None) -> list[str]:
        return self.git("diff", "--name-only", a, b, *(["--", *pathspec] if pathspec else [])).splitlines()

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
        return read_json(path)

    def write_json(self, path: Path, data: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")  # per process: the lead and the dispatcher both write
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            retry(lambda: tmp.replace(path))
        finally:
            tmp.unlink(missing_ok=True)

    def save(self, task: dict) -> None:
        task["updated"] = now()
        self.write_json(self.path(task["id"]), task)

    def all(self) -> list[dict]:
        if not self.dir.exists():
            return []
        tasks = [read_json(p) for p in self.dir.glob("T[0-9][0-9][0-9].json")]
        return sorted(tasks, key=lambda t: t["id"])

    def run_stem(self, task: dict) -> Path:
        """Log file stem of the task's current worker run."""
        asked = f"-q{len(task['answers'])}" if task.get("answers") else ""
        return self.dir / f"{task['id']}-r{len(task['feedback']) + 1}{asked}-a{task['attempt']}"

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
        for question, answer in zip(task.get("questions", []), task.get("answers", [])):
            parts += ["---", "# Your earlier question, and the lead's answer (follow it)", question,
                      "## Answer", answer]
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
