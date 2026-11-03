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
        "parallel": 1,             # tasks run at once when their Scopes do not overlap (`dispatch --parallel`)
        # final_guard: commands run once on the whole tree when the board empties (default: `guard`)
        "verify_serial": False,    # also run Verify under the Guard lock (never two Verify/Guard at once)
        "context_max_kb": 64,      # size limit of the `## Context files` pasted into a brief
        "block_destructive": True,  # claude workers: a hook blocks git checkout/reset/... and deletes outside the scope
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

    @property
    def delegate_dir(self) -> Path:
        return self.root / DELEGATE_DIR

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
    path = root / DELEGATE_DIR / CONFIG_FILE
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return Project(root=root, config=merge(DEFAULTS, data), has_config=path.exists())
