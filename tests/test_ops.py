"""Operations: orphaned tasks, detached dispatcher, accepted dependencies, handoff."""

import json
import subprocess
import sys
import time

import psutil

from test_e2e import _enable_guard_baseline, board, project, task  # noqa: F401  (fixture)
from test_safety import add_edit_worker, edit_spec, flags, edit_project  # noqa: F401  (fixture)


def board_file(root, task_id):
    return root / ".plan" / "board" / f"{task_id}.json"


def fake_orphan(root, task_id, worker=None):
    """Make a pending task look like one a dead dispatcher left in progress."""
    tree = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=root, capture_output=True, text=True,
                          check=True).stdout.strip()
    data = task(root, task_id)
    lease = {"dispatcher_pid": 999999, "until": time.time() - 5}
    if worker:
        lease.update(worker_pid=worker.pid, worker_ctime=psutil.Process(worker.pid).create_time())
    data.update(status="in_progress", claimed="2026-01-01T00:00:00", base_tree=tree, attempt=1, lease=lease)
    board_file(root, task_id).write_text(json.dumps(data), encoding="utf-8")


def test_orphaned_task_is_detected_its_worker_killed_and_resumed(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        fake_orphan(root, "T001", worker)
        assert "orphaned" in board(root, "status").stdout
        worker.wait(timeout=10)  # the left-over worker was killed
        t = task(root, "T001")
        assert t["status"] == "orphaned" and t["orphaned_runs"][0]["worker_killed"]
        assert board(root, "wait", "--timeout", "5", check=False).returncode == 3
        assert board(root, "locked", "a.txt", check=False).returncode == 1  # still owned by the task
        out = board(root, "dispatch").stdout
        assert "resuming orphaned task(s) T001" in out
        t = task(root, "T001")
        assert t["status"] == "submitted" and t["resumed"] and t["base_tree"]
        brief = (root / ".plan" / "board" / "T001-r1-a1.brief.md").read_text(encoding="utf-8")
        assert "a previous worker stopped mid-task" in brief
    finally:
        worker.kill()


def test_live_lease_is_not_orphaned(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    fake_orphan(root, "T001")
    data = task(root, "T001")
    data["lease"]["until"] = time.time() + 600
    board_file(root, "T001").write_text(json.dumps(data), encoding="utf-8")
    board(root, "list")
    assert task(root, "T001")["status"] == "in_progress"


def test_detached_dispatcher_outlives_the_command(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    out = board(root, "dispatch", "--detach").stdout
    assert "Dispatcher started in the background" in out and "dispatch.log" in out
    assert board(root, "wait", "--timeout", "90").returncode == 0
    assert task(root, "T001")["status"] == "submitted"
    assert "T001" in (root / ".plan" / "board" / "dispatch.log").read_text(encoding="utf-8", errors="replace")


def test_after_accepted_waits_for_accept(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["WRITE: b.txt two"])), "--after-accepted", "T001")
    assert board(root, "add", str(edit_spec(root, "c", ["c.txt"], [])), "--after-accepted", "T009",
                 check=False).returncode
    board(root, "dispatch")
    assert task(root, "T001")["status"] == "submitted" and task(root, "T002")["status"] == "pending"
    board(root, "accept", "T001")
    board(root, "dispatch")
    assert task(root, "T002")["status"] == "submitted"


def test_after_accepted_on_a_reverted_task_is_flagged_blocked(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["WRITE: b.txt two"])), "--after-accepted", "T001")
    board(root, "dispatch")
    board(root, "revert", "T001")
    assert "[blocked]" in board(root, "list").stdout


def test_rejecting_an_upstream_task_flags_tasks_that_ran_on_it(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["WRITE: b.txt two"])), "--after", "T001")
    board(root, "dispatch")
    fb = root / ".plan" / "fb.md"
    fb.write_text("WRITE: a.txt fixed\n")
    rejected = board(root, "reject", "T001", str(fb))
    assert "T002 already ran on top of T001" in rejected.stderr
    assert "[upstream]" in board(root, "list").stdout
    assert "upstream T001 was rejected" in board(root, "show", "T002").stdout
    assert "upstream T001" in board(root, "accept", "T002").stderr  # a warning, not a refusal


def test_handoff_tells_the_next_lead_what_to_do(edit_project):
    root = edit_project
    assert "the board is empty" in board(root, "handoff").stdout
    spec = edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])
    (spec.parent / "plan.md").write_text("| # | task | status |\n|---|---|---|\n| 1 | a | open |\n| 2 | b | done |\n")
    board(root, "add", str(spec))
    out = board(root, "handoff").stdout
    assert "plan.md: 1 table row(s) not marked done" in out
    assert "dispatcher: not running" in out and "`board dispatch --detach`" in out
    board(root, "dispatch")
    assert "review T001" in board(root, "handoff").stdout
    board(root, "accept", "T001")
    out = board(root, "handoff").stdout
    assert "board final-guard" in out and "board archive .plan" in out


def test_linked_worktree_without_its_own_delegate_dir_shares_the_main_config(edit_project):
    from test_e2e import run

    root = edit_project
    worktree = root.parent / "wt"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "feat", str(worktree)], cwd=root, check=True)
    import shutil

    for fake in ("fake_generic.py", "fake_claude.py", "fake_edit.py"):  # untracked fixture workers: copy them to the worktree
        shutil.copy(root / fake, worktree / fake)
    shutil.rmtree(worktree / ".delegate")  # as in a project that git-ignores .delegate: a new worktree lacks it
    script = str(root / ".delegate" / "kit" / "board.py")
    assert "shared from the main worktree" in run(worktree, script, "doctor").stdout
    (worktree / "w.txt").write_text("x\n")
    spec = edit_spec(worktree, "w", ["w.txt"], ["WRITE: w.txt one"])
    assert run(worktree, script, "add", str(spec)).stdout.strip() == "T001"
    assert (worktree / ".plan" / "board" / "T001.json").exists()  # the board stays in the worktree
    assert not (root / ".plan" / "board" / "T001.json").exists()
    out = run(worktree, script, "dispatch").stdout
    assert "T001" in out
    assert (worktree / "w.txt").read_text() == "one\n"  # the worker edited this worktree, not the main one
    assert not (root / "w.txt").exists()


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def test_main_worktree_root_for_linked_normal_bare_and_separate_git_dir_repos(tmp_path):
    from pathlib import Path

    from agent_board.project import main_worktree_root

    def make(path):
        path.mkdir(parents=True)
        git(path, "init", "-q", "-b", "main")
        git(path, "config", "user.email", "t@t")
        git(path, "config", "user.name", "t")
        (path / "f.txt").write_text("x\n")
        git(path, "add", "-A")
        git(path, "commit", "-qm", "init")
        return path

    main = make(tmp_path / "main")
    git(main, "worktree", "add", "-q", "-b", "b1", str(tmp_path / "wt"))
    assert main_worktree_root(tmp_path / "wt") == main.resolve()  # a linked worktree finds the main one
    assert main_worktree_root(main) is None  # the main worktree is not a linked one

    # a bare repository has no main worktree: its parent folder must not be mistaken for one
    (tmp_path / ".delegate").mkdir()
    (tmp_path / ".delegate" / "config.toml").write_text("[board]\n")  # an unrelated config next to it
    bare = tmp_path / "repo.git"
    git(tmp_path, "clone", "-q", "--bare", str(main), str(bare))
    git(bare, "worktree", "add", "-q", "-b", "b2", str(tmp_path / "wt2"))
    assert main_worktree_root(tmp_path / "wt2") is None

    # `--separate-git-dir`: git lists the git directory itself as the main worktree and records nowhere where
    # the real working tree is, so it cannot be found: no sharing, and never the git directory as a guess
    sep = tmp_path / "sep"
    sep.mkdir()
    git(sep, "init", "-q", "-b", "main", "--separate-git-dir", str(tmp_path / "elsewhere.git"))
    git(sep, "config", "user.email", "t@t")
    git(sep, "config", "user.name", "t")
    (sep / "f.txt").write_text("x\n")
    git(sep, "add", "-A")
    git(sep, "commit", "-qm", "init")
    git(sep, "worktree", "add", "-q", "-b", "b3", str(tmp_path / "wt3"))
    assert main_worktree_root(tmp_path / "wt3") is None


def test_shared_config_survives_a_board_dir_inside_delegate(edit_project):
    import shutil

    from test_e2e import run

    root = edit_project
    config = root / ".delegate" / "config.toml"
    config.write_text(config.read_text().replace('dir = ".plan/board"', 'dir = ".delegate/board"', 1))
    worktree = root.parent / "wt-inner"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "inner", str(worktree)], cwd=root, check=True)
    shutil.rmtree(worktree / ".delegate")
    script = str(root / ".delegate" / "kit" / "board.py")
    run(worktree, script, "add", str(edit_spec(worktree, "w", ["w.txt"], ["WRITE: w.txt one"])))
    assert (worktree / ".delegate" / "board" / "T001.json").exists()  # the board dir is created in the worktree
    # a board dir under .delegate/ must not make the worktree look like it has its own config
    for _ in range(2):
        assert "shared from the main worktree" in run(worktree, script, "doctor").stdout
    assert "T001" in run(worktree, script, "list").stdout


def test_a_bad_token_option_stops_with_a_clear_message(edit_project):
    from test_e2e import run

    root = edit_project
    config = root / ".delegate" / "config.toml"
    config.write_text(config.read_text().replace("[board]", '[board]\nmax_tokens = "lots"', 1))
    result = run(root, ".delegate/kit/board.py", "list", check=False)
    assert result.returncode and "board.max_tokens must be a whole number" in result.stderr
    assert "Traceback" not in result.stderr


def test_dispatcher_stays_alive_while_a_long_command_runs(tmp_path, monkeypatch):
    """A Verify/Guard/Baseline command longer than STALE_S must not make the task look orphaned."""
    import threading

    from agent_board import dispatch
    from agent_board.project import DEFAULTS, Project
    from agent_board.store import Store

    monkeypatch.setattr(dispatch, "STALE_S", 1.5)
    monkeypatch.setattr(dispatch, "LEASE_S", 1.5)
    store = Store(Project(root=tmp_path, config=DEFAULTS, has_config=False))
    monkeypatch.setitem(store.project.board, "verify_shell", [sys.executable, "-c"])  # the line is Python code
    disp = dispatch.Dispatcher(store.project, store, 10, 5)
    t = {"id": "T001", "status": "in_progress", "attempt": 1, "feedback": [], "spec": "", "title": "x",
         "lease": disp.new_lease()}
    store.save(t)
    seen, stop = [], threading.Event()

    def watcher():  # another shell running `board list` / `status`
        while not stop.is_set():
            seen.append((dispatch.reap_orphans(store), dispatch.dispatcher_state(store) is not None))
            time.sleep(0.2)

    thread = threading.Thread(target=watcher)
    thread.start()
    try:
        result = disp.run_commands(t, ["import time; time.sleep(4)"], "Baseline")
    finally:
        stop.set()
        thread.join()
    assert result["passed"], result
    assert all(r == [] for r, _ in seen) and all(alive for _, alive in seen[1:]), seen
    assert store.load("T001")["status"] == "in_progress"


def guard_task(root, guard_cmd, baseline=False):
    if baseline:
        _enable_guard_baseline(root)
    spec = root / ".plan" / "g.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text("# Task 1: guard\n\n## Scope\n- `hello.txt`\n\n## Out of scope\n- rest\n\n"
                    f"## Guard\n```\n{guard_cmd}\n```\n")
    board(root, "add", str(spec))
    board(root, "dispatch")


def test_accept_refuses_a_new_guard_failure_unless_forced(project):
    guard_task(project, "git no-such-command")
    refused = board(project, "accept", "T001", check=False)
    assert refused.returncode != 0
    assert "T001" in refused.stderr and "git no-such-command" in refused.stderr
    assert "guard.log" in refused.stderr and "other parallel work" in refused.stderr
    assert task(project, "T001")["status"] != "accepted"
    board(project, "accept", "T001", "--force")
    assert task(project, "T001")["status"] == "accepted"


def test_accept_passes_a_guard_failure_that_was_already_in_the_baseline(project):
    guard_task(project, "git no-such-command", baseline=True)
    accepted = board(project, "accept", "T001")
    assert task(project, "T001")["status"] == "accepted"
    assert "baseline" in accepted.stderr


def test_accept_passes_a_green_guard(project):
    guard_task(project, "git --version")
    board(project, "accept", "T001")
    assert task(project, "T001")["status"] == "accepted"


def test_accept_passes_a_new_guard_failure_when_the_project_turns_the_check_off(project):
    config = project / ".delegate" / "config.toml"
    config.write_text(config.read_text().replace(
        "# accept_requires_green_guard = true", "accept_requires_green_guard = false", 1))
    guard_task(project, "git no-such-command")
    board(project, "accept", "T001")
    assert task(project, "T001")["status"] == "accepted"
