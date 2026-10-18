from pathlib import Path

import pytest

from agent_board import store as store_mod
from agent_board.dispatch import verify_commands
from agent_board.project import DEFAULTS, Project
from agent_board.store import Store, read_json


def make_store(tmp_path):
    return Store(Project(root=tmp_path, config=DEFAULTS, has_config=False))


def test_write_json_retries_while_file_is_in_use(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    real_replace, calls = Path.replace, []

    def flaky_replace(self, target):  # Windows: another process has the target open
        calls.append(target)
        if len(calls) < 3:
            raise PermissionError(5, "Access is denied")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    monkeypatch.setattr(store_mod.time, "sleep", lambda _: None)
    target = store.dir / "T001.json"
    store.write_json(target, {"id": "T001"})
    assert len(calls) == 3 and read_json(target) == {"id": "T001"}
    assert not list(store.dir.glob("*.tmp"))


def test_write_json_gives_up_and_cleans_tmp(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    monkeypatch.setattr(Path, "replace", lambda self, target: (_ for _ in ()).throw(PermissionError(5, "denied")))
    monkeypatch.setattr(store_mod.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        store.write_json(store.dir / "T001.json", {})
    assert not list(store.dir.glob("*.tmp"))


def test_verify_commands_reads_only_the_verify_block():
    spec = ("# Task\n\n## Spec\n```\nnot a command\n```\n\n## Verify\nRun:\n```powershell\n"
            "# comment\n<placeholder>\ncd crawler; uv run pytest -q\n\nuv run ruff check src\n```\n\n## Done when\n- x\n")
    assert verify_commands(spec) == ["cd crawler; uv run pytest -q", "uv run ruff check src"]
    assert verify_commands("# Task\n## Verify\nnone\n") == []
