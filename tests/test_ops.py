"""Operations: orphaned tasks, detached dispatcher, accepted dependencies, handoff."""

import json
import subprocess
import sys
import time

import psutil

from test_e2e import board, project, task  # noqa: F401  (fixture)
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
