"""Spec features: context files pasted into the brief, change metrics, review checklist, board-run smoke."""

from test_e2e import board, project, task  # noqa: F401  (fixture)
from test_safety import edit_project, edit_spec  # noqa: F401  (fixture)


def test_context_files_are_pasted_into_the_brief(edit_project):
    root = edit_project
    (root / "ctx.py").write_text("".join(f"line{i}\n" for i in range(1, 11)))
    (root / "whole.txt").write_text("all of it\n")
    extra = "## Context files\n- `ctx.py:L2-L3`: the function to copy\n- `whole.txt`\n\n"
    added = board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"], extra=extra)))
    assert "context" not in added.stderr
    board(root, "dispatch")
    brief = (root / ".plan" / "board" / "T001-r1-a1.brief.md").read_text(encoding="utf-8")
    context = brief.split("# Context files (pasted")[1]
    assert "    2  line2\n    3  line3" in context and "line4" not in context and "line1\n" not in context
    assert "`ctx.py` (lines 2-3 of 10)" in context and "    1  all of it" in context


def test_add_warns_about_bad_context_files(edit_project):
    root = edit_project
    (root / "big.txt").write_text("x" * 4000 + "\n")
    config = root / ".delegate" / "config.toml"
    config.write_text(config.read_text().replace("[board]", "[board]\ncontext_max_kb = 1", 1))
    extra = "## Context files\n- `missing.py`\n- `big.txt:L1-L5`\n- `big.txt`\n\n"
    err = board(root, "add", str(edit_spec(root, "a", ["a.txt"], [], extra=extra))).stderr
    assert "context file `missing.py` does not exist" in err
    assert "the file has only 1 lines" in err
    assert "exceed board.context_max_kb = 1 KB" in err


def test_list_and_show_report_changed_lines_and_tokens(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    board(root, "dispatch")
    assert "+1/-0" in board(root, "list").stdout
    assert "changed lines +1/-0" in board(root, "show", "T001").stdout


def test_review_checklist_must_be_checked(edit_project):
    root = edit_project
    extra = "## Review\n- [ ] the handler keeps the old status codes\n\n"
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"], extra=extra)))
    board(root, "dispatch")
    assert "keeps the old status codes" in board(root, "show", "T001").stdout
    refused = board(root, "accept", "T001", check=False)
    assert refused.returncode and "--checked" in refused.stderr
    board(root, "accept", "T001", "--checked")
    assert task(root, "T001")["status"] == "accepted"


def test_smoke_after_runs_once_its_tasks_are_accepted(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    smoke = "## Smoke (after: T001)\n```\ngit --version\n```\n\n"
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["WRITE: b.txt two"], extra=smoke)))
    plain = "## Smoke\n```\ngit no-such-command\n```\n\n"
    board(root, "add", str(edit_spec(root, "c", ["c.txt"], ["WRITE: c.txt three"], extra=plain)))
    board(root, "dispatch")
    assert "board runs it once T001, T002 are accepted" in board(root, "show", "T002").stdout
    assert "Smoke" not in board(root, "accept", "T002").stdout  # T001 not accepted yet
    out = board(root, "accept", "T001").stdout
    assert "=== Smoke of T002: PASSED" in out
    assert task(root, "T002")["smoke"]["passed"]
    assert "smoke ok" in board(root, "list").stdout
    assert "Smoke" not in board(root, "accept", "T003").stdout  # a plain Smoke stays the lead's job
    assert "T003" not in board(root, "smoke", "T003", check=False).stdout
    assert board(root, "smoke", "T002").returncode == 0
