from pathlib import Path

import pytest

from agent_board import store as store_mod
from agent_board.dispatch import guard_commands, verify_commands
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


def test_smoke_block_is_never_run_by_the_board():
    spec = ("# Task\n\n## Verify\n```\nuv run pytest -q\n```\n\n## Guard\n```\nuv run pytest\n```\n\n"
            "## Smoke (optional)\n```\nuv run python -m app --real-run\n```\n\n## Done when\n- x\n")
    assert verify_commands(spec) == ["uv run pytest -q"]
    assert guard_commands(spec, None) == ["uv run pytest"]


def test_scope_paths_reads_only_the_first_bullet_list():
    from agent_board.store import scope_paths
    spec = ("# T\n\n## Scope\nMay modify:\n- `src/a.py`\n- `src/pkg/` and `tests/test_a.py` (only if needed)\n"
            "  - `src/pkg/b.py`\n\nRead-only:\n- `docs/x.md`: why\n\n## Spec\n- `other.py`\n")
    assert scope_paths(spec) == ["src/a.py", "src/pkg", "tests/test_a.py", "src/pkg/b.py"]
    assert scope_paths("# T\n## Scope\n- `<path>`\n") == []
    assert scope_paths("# T\n") == []


def test_scopes_overlap():
    from agent_board.store import scopes_overlap
    assert scopes_overlap(["src/pkg"], ["src/pkg/b.py"])
    assert scopes_overlap(["src/*.py"], ["src/x.py"])
    assert not scopes_overlap(["src/a"], ["src/ab"])
    assert not scopes_overlap(["a.txt"], ["b.txt"])
    assert scopes_overlap([], ["b.txt"])  # unknown scope runs alone


def test_guard_commands_merges_config_and_spec():
    from agent_board.dispatch import guard_commands
    spec = "# T\n## Verify\n```\nv\n```\n## Guard (optional)\n```\nuv run pytest -q\n<placeholder>\n```\n"
    assert guard_commands(spec, ["uv run pytest -q", "lint"]) == ["uv run pytest -q", "lint"]
    assert guard_commands(spec, None) == ["uv run pytest -q"]


def test_child_env_drops_only_the_boards_own_venv(tmp_path):
    import sys
    from agent_board.dispatch import child_env
    assert "VIRTUAL_ENV" not in child_env({"VIRTUAL_ENV": sys.prefix, "X": "1"})
    assert child_env({"VIRTUAL_ENV": str(tmp_path)})["VIRTUAL_ENV"] == str(tmp_path)


def test_signature_changes_skips_tests():
    from agent_board.cli import signature_changes
    diff = ("diff --git a/src/m.py b/src/m.py\n--- a/src/m.py\n+++ b/src/m.py\n@@ -1 +1 @@\n"
            "-def run(db_url: str = DB_URL):\n+def run(db_url: str = \"\"):\n x = 1\n"
            "diff --git a/tests/test_m.py b/tests/test_m.py\n--- a/tests/test_m.py\n+++ b/tests/test_m.py\n"
            "@@ -1 +1 @@\n-def test_old():\n+def test_new():\n")
    assert signature_changes(diff) == ["src/m.py: - def run(db_url: str = DB_URL):",
                                       "src/m.py: + def run(db_url: str = \"\"):"]


def test_parse_report_keeps_verify_output_and_paths():
    report = ("WORKER REPORT T001\nFiles: `src/a.py`, ./src/b/\nVerify: pytest -q tests/test_a.py\n"
              "3 passed in 0.1s\nBehaviour changes: none\nNotes: none")
    fields = store_mod.parse_report(report)
    assert fields["Verify"] == "pytest -q tests/test_a.py\n3 passed in 0.1s"
    assert store_mod.report_paths(fields["Files"]) == ["src/a.py", "src/b"]
    assert store_mod.report_issues(fields, ["src/a.py", "src/b/c.py"], ["src/a.py", "src/b/c.py"]) == []
    assert store_mod.report_issues({**fields, "Verify": "pytest -q"}, [], ["src/a.py", "src/b/c.py"]) == [
        "report has no Verify output under the command"]


from agent_board.store import destructive_commands, glob_match, in_scope


@pytest.mark.parametrize("path,pattern,expected", [
    ("pkg/api/user_test.go", "*_test.*", True),
    ("web/src/a.test.tsx", "*.test.*", True),
    ("tests/unit/test_x.py", "tests/**", True),
    ("backend/tests/x.py", "tests/**", True),
    ("src/__tests__/a.ts", "__tests__/**", True),
    ("src/testing.py", "test_*", False),
    ("src/contest.go", "*_test.*", False),
])
def test_glob_match(path, pattern, expected):
    assert glob_match(path, pattern) is expected


def test_in_scope_handles_dirs_files_and_globs():
    assert in_scope("backend/api/user.go", ["backend/api"])
    assert not in_scope("backend/apix/user.go", ["backend/api"])
    assert in_scope("web/a.test.ts", ["web/*.ts"])
    assert not in_scope("web/sub/a.ts", ["web/*.ts"])


def test_destructive_commands(tmp_path):
    scope = ["backend/api/user.go", "backend/api/user_test.go"]
    hits = lambda cmd: destructive_commands([cmd], scope, tmp_path)
    assert hits("git checkout -- backend/api/")[0] == {
        "command": "git checkout -- backend/api/", "reason": "git checkout", "paths": ["backend/api"]}
    assert hits("cd backend; git restore api/order.go")[0]["paths"] == ["backend/api/order.go"]
    assert hits("git stash")[0]["paths"] == ["."]
    assert hits("git -C backend clean -fd")[0]["reason"] == "git clean"
    assert hits("git stash list") == [] and hits("git status; git diff") == []
    assert hits("rm backend/api/order.go")[0]["paths"] == ["backend/api/order.go"]
    assert hits("rm -f backend/api/user.go") == []  # inside the scope
    assert hits('Remove-Item -Recurse "backend\api"')[0]["reason"] == "deletes files outside the scope"
    assert hits("mv backend/api/order.go /tmp/x")[0]["reason"] == "moves files outside the scope"
    assert hits("rm -rf /tmp/build $env:TEMP/x") == []  # outside the repo / unknown
    assert hits("cd backend; go test ./... && rm api/user_test.go") == []
    assert destructive_commands(["rm other.txt"], [], tmp_path) == []  # no scope: cannot judge deletes


def test_split_segments_respects_quotes():
    from agent_board.store import split_segments

    assert split_segments('a && b; c | d') == ["a", "b", "c", "d"]
    assert split_segments('Select-String -Pattern "stairs|move" -Context 3') == [
        'Select-String -Pattern "stairs|move" -Context 3']
    assert split_segments("echo 'a;b' && echo \"c||d\"") == ["echo 'a;b'", 'echo "c||d"']
    # an unbalanced quote falls back to the naive split: nothing can hide after it
    assert "rm x" in split_segments("echo it's; rm x")


def test_quoted_separators_do_not_look_like_destructive_commands(tmp_path):
    scope = ["src/a.py"]
    cmd = 'Get-Content -Path "dist/x.json" | Select-String -Pattern "stairs|move" -Context 3'
    assert destructive_commands([cmd], scope, tmp_path) == []
    assert destructive_commands(['grep "a;rm b" file.txt'], scope, tmp_path) == []
    # a real destructive command after a pipe is still caught
    assert destructive_commands(['echo "x|y" | rm other.txt'], scope, tmp_path)[0]["paths"] == ["other.txt"]


def test_destructive_commands_hidden_in_wrappers_and_substitutions_are_found(tmp_path):
    scope = ["src/a.py"]
    hit = lambda cmd: [h["reason"] for h in destructive_commands([cmd], scope, tmp_path)]
    assert hit("bash -lc 'cd sub && git reset --hard'") == ["git reset"]
    assert hit('sh -c "rm -rf ../x; rm -rf other/"') == ["deletes files outside the scope"]
    assert hit('echo "$(cd x; git reset --hard)"') == ["git reset"]
    assert hit("zsh -c 'echo ok; git clean -fd'") == ["git clean"]
    assert hit('powershell -NoProfile -Command "Set-Location sub; git checkout -- ."') == ["git checkout"]
    assert hit("pwsh -c 'Remove-Item -Recurse other'") == ["deletes files outside the scope"]
    assert hit("cmd /c git stash") == ["git stash"]
    assert hit("eval 'git restore .'") == ["git restore"]
    assert hit("bash -c \"bash -c 'git reset --hard'\"") == ["git reset"]  # wrappers nest
    assert hit("echo `git reset --hard`") == ["git reset"]  # bash backtick substitution


def test_escaped_quotes_do_not_hide_a_destructive_command(tmp_path):
    scope = ["src/a.py"]
    hit = lambda cmd: [h["reason"] for h in destructive_commands([cmd], scope, tmp_path)]
    assert hit('echo "x\\"" ; git reset --hard ; echo "\\""') == ["git reset"]  # bash: \" is a literal quote
    assert hit('Write-Output "a`""; git reset --hard; Write-Output "b`""') == ["git reset"]  # PowerShell
    assert hit('echo "dir\\" ; git reset --hard ; echo "x"') == ["git reset"]  # a Windows path ending in a backslash


def test_harmless_wrapped_and_quoted_commands_stay_unflagged(tmp_path):
    scope = ["src/a.py"]
    hit = lambda cmd: destructive_commands([cmd], scope, tmp_path)
    assert hit("bash -lc 'grep -rn move src | head'") == []
    assert hit('echo "$(date)" && ls') == []
    assert hit("sh -c 'git status && git diff'") == []
    assert hit("bash -c 'rm src/a.py'") == []  # inside the scope
    assert hit('Get-Content f | Select-String -Pattern "stairs|move" -Context 3') == []


from test_e2e import project  # noqa: E402,F401  (fixture)


def test_overlay_tree_handles_files_directories_deletions_and_odd_names(project):
    from agent_board.project import load
    from agent_board.store import Store

    root = project
    store = Store(load(root))
    names = ["dữliệu/tệp.txt", "a[1].txt", "plain.txt"]
    for n in names:
        (root / n).parent.mkdir(parents=True, exist_ok=True)
        (root / n).write_text("base\n", encoding="utf-8")
    base = store.snapshot()
    ls = lambda tree: sorted(store.git("ls-tree", "-r", "--name-only", "-z", tree).split("\0"))[1:]

    (root / "dữliệu" / "tệp.txt").write_text("lead\n", encoding="utf-8")
    (root / "a[1].txt").unlink()
    source = store.snapshot()
    out = store.overlay_tree(base, source, ["dữliệu/tệp.txt", "a[1].txt"])
    assert store.git("show", f"{out}:dữliệu/tệp.txt").strip() == "lead"  # content taken from the source
    assert "a[1].txt" not in ls(out) and "plain.txt" in ls(out)  # deleted in the source, untouched path kept

    # a file replaced by a directory, and a directory replaced by a file
    (root / "plain.txt").unlink()
    (root / "plain.txt").mkdir()
    (root / "plain.txt" / "inner.txt").write_text("inner\n")
    (root / "dữliệu" / "tệp.txt").unlink()
    (root / "dữliệu").rmdir()
    (root / "dữliệu").write_text("now a file\n", encoding="utf-8")
    source2 = store.snapshot()
    out2 = store.overlay_tree(base, source2, ["plain.txt", "dữliệu"])
    assert "plain.txt/inner.txt" in ls(out2) and "plain.txt" not in [p for p in ls(out2) if "/" not in p]
    assert "dữliệu" in ls(out2) and "dữliệu/tệp.txt" not in ls(out2)
    assert store.overlay_tree(base, base, ["plain.txt"]) == base  # nothing to change: same tree


def test_powershell_comma_lists_are_split_into_paths(tmp_path):
    scope = ["apps/match-server/src", "packages/sim/test/support"]
    cmd = ("Remove-Item -LiteralPath 'apps/match-server/src/bot/index.ts',"
           "'packages/sim/test/support/ks.ts'")
    assert destructive_commands([cmd], scope, tmp_path) == []
    out = destructive_commands([cmd.replace("packages/sim/test/support/ks.ts", "other/ks.ts")], scope, tmp_path)
    assert [h["paths"] for h in out] == [["other/ks.ts"]]
    bare = destructive_commands(["rm other/a.ts,apps/match-server/src/b.ts"], scope, tmp_path)
    assert [h["paths"] for h in bare] == [["other/a.ts"]]
    # a comma inside one quoted bash filename is a single path
    assert [h["paths"] for h in destructive_commands(["rm 'other/a,b.ts'"], scope, tmp_path)] == [["other/a,b.ts"]]
