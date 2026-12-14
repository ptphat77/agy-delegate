"""Locate the project the board works on and load its `.delegate/config.toml`."""

from __future__ import annotations

import copy
import os
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parents[1]  # this checkout, or a copy vendored into a project
DELEGATE_DIR = ".delegate"
CONFIG_FILE = "config.toml"

DEFAULTS: dict = {
    "board": {
        "dir": ".plan/board",      # task JSON and worker logs; must be git-ignored
        "plan_dir": ".plan",       # where the lead writes specs and review feedback
        "default_worker": "agy",
        "task_timeout": 45,        # minutes before a worker is killed
        "idle_timeout": 10,        # minutes without worker output before its command counts as hung
        "attempts": 2,             # fresh worker processes per round before the task fails
        "verify": True,            # run the spec's Verify commands after a report and record the result
        "guard": [],               # broader commands run after Verify for every task (e.g. the full test suite)
        "guard_baseline": False,   # run the Guard once before the worker starts, so failures that already existed are told apart
        "accept_requires_green_guard": True,  # `accept` refuses a new Guard failure (not in the baseline) unless --force
        "parallel": 1,             # tasks run at once when their Scopes do not overlap (`dispatch --parallel`)
        # final_guard: commands run once on the whole tree when the board empties (default: `guard`)
        "verify_serial": False,    # also run Verify under the Guard lock (never two Verify/Guard at once)
        "context_max_kb": 64,      # size limit of the `## Context files` pasted into a brief
        "block_destructive": True,  # claude workers: a hook blocks git checkout/reset/... and deletes outside the scope
        # put back files of a finished task that another worker task changed or deleted, when the saved changes
        # apply cleanly (never the lead's own edits); recorded on the victim as flag `auto_restored`
        "auto_restore_victims": False,
        "warn_tokens": 0,          # 0 = off; flag `tokens` when a task has used more than this many tokens in total
        "max_tokens": 0,           # 0 = off; kill one worker run that used more (only if the CLI reports usage while running)
        # deleted files matching these are flagged (a Guard stays green when the failing test is gone)
        "test_globs": ["*_test.*", "test_*", "*.test.*", "*.spec.*", "tests/**", "__tests__/**"],
        "test_count_regex": "",    # e.g. "(\\d+) passed": tests counted in Guard output, compared with the baseline
    },
    "lead": {"agents": []},
    "workers": {},
}


def find_root(start: Path | None = None) -> Path:
    """The project root: $BOARD_PROJECT, else the git top level of `start` (default: cwd)."""
    if os.environ.get("BOARD_PROJECT"):
        return Path(os.environ["BOARD_PROJECT"]).resolve()
    try:
        out = subprocess.run(
            ["git", "-C", str(start or Path.cwd()), "rev-parse", "--show-toplevel"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", check=True,
        ).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        raise SystemExit("Not inside a git repository (the board snapshots the working tree with git). "
                         "Run from the project, or set BOARD_PROJECT.")
    return Path(out).resolve()


def main_worktree_root(root: Path) -> Path | None:
    """The main worktree's root when `root` is a linked `git worktree` checkout, else None (not a
    linked worktree, a bare repository without a main worktree, or git too old to say)."""
    def git(*args: str) -> str:
        try:
            return subprocess.run(["git", "-C", str(root), *args], stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, encoding="utf-8", check=True).stdout
        except (subprocess.CalledProcessError, FileNotFoundError):
            return ""
    # the first entry of `git worktree list` is the main worktree; a bare repository lists itself as `bare`
    entries: list[list[str]] = [[]]
    for line in git("worktree", "list", "--porcelain").splitlines():
        if line.strip():
            entries[-1].append(line)
        elif entries[-1]:
            entries.append([])
    entries = [entry for entry in entries if entry]
    if len(entries) < 2 or "bare" in entries[0] or not entries[0][0].startswith("worktree "):
        return None
    main = Path(entries[0][0].removeprefix("worktree ")).resolve()
    if not (main / ".git").exists():
        # `git init --separate-git-dir` lists the git directory, not the working tree: its core.worktree
        # (absolute, or relative to the git directory) names the real one
        try:
            configured = subprocess.run(
                ["git", f"--git-dir={main}", "config", "--get", "core.worktree"], stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            configured = ""
        if not configured:
            return None
        main = (main / configured).resolve()
    return main if main != root.resolve() else None


def merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        out[key] = merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


@dataclass
class Project:
    root: Path
    config: dict
    has_config: bool
    # where `.delegate/` lives: `root`, or the main worktree when `root` is a linked worktree that
    # has none of its own (the board and plan dirs always stay in `root`)
    delegate_root: Path | None = None

    @property
    def delegate_dir(self) -> Path:
        return (self.delegate_root or self.root) / DELEGATE_DIR

    @property
    def shares_main_config(self) -> bool:
        return self.delegate_root is not None and self.delegate_root != self.root

    @property
    def board(self) -> dict:
        return self.config["board"]

    @property
    def board_dir(self) -> Path:
        return self.root / self.board["dir"]

    @property
    def plan_dir(self) -> Path:
        return self.root / self.board["plan_dir"]

    def worker_conf(self, name: str) -> dict:
        """A worker's config; a worker named after a built-in driver needs no config entry."""
        conf = dict(self.config["workers"].get(name) or {})
        conf.setdefault("driver", name)
        return conf


def load(start: Path | None = None) -> Project:
    root = find_root(start)
    delegate_root = root
    if not (root / DELEGATE_DIR / CONFIG_FILE).exists():
        # a fresh `git worktree add` does not have the (usually git-ignored) .delegate/config.toml: use the main
        # worktree's config and rules, keep this worktree's own board and plan dirs
        main = main_worktree_root(root)
        if main and (main / DELEGATE_DIR / CONFIG_FILE).exists():
            delegate_root = main
    path = delegate_root / DELEGATE_DIR / CONFIG_FILE
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    config = merge(DEFAULTS, data)
    check_options(config, path)
    return Project(root=root, config=config, has_config=path.exists(), delegate_root=delegate_root)


COUNT_OPTIONS = ("warn_tokens", "max_tokens")  # [board] keys that must be non-negative integers (0 = off)


def check_options(config: dict, path: Path) -> None:
    """Fail with a clear message on a [board] value the dispatcher would otherwise crash on later."""
    for key in COUNT_OPTIONS:
        value = config["board"].get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SystemExit(f"{path}: board.{key} must be a whole number of tokens, 0 or more (0 = off); "
                             f"got {value!r}")
