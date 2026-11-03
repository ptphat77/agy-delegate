"""Shared working tree safety: tasks that damage other tasks' files, restore."""

import textwrap

import pytest

from test_e2e import PY, board, make_project, project, task  # noqa: F401  (fixture)

# Worker that applies the `WRITE: <path> <text>` / `DELETE: <path>` lines of its brief (spec and
# feedback alike) and reports the files it touched.
FAKE_EDIT = """
import os, re, sys
sys.stdout.reconfigure(encoding="utf-8")
brief = sys.stdin.buffer.read().decode("utf-8")
task = re.search(r"# Task id: (T\\d+)", brief).group(1)
files = []
for op, path, text in re.findall(r"^(WRITE|DELETE): (\\S+) ?(.*)$", brief, re.M):
    if op == "WRITE":
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        open(path, "w", encoding="utf-8").write(text + "\\n")
    elif os.path.exists(path):
        os.remove(path)
    files.append(path)
print(f"WORKER REPORT {task}\\nFiles: {', '.join(dict.fromkeys(files)) or 'none'}\\nVerify: none\\nok\\n"
      "Behaviour changes: none\\nNotes: none")
"""


def add_edit_worker(root, default=True):
    (root / "fake_edit.py").write_text(FAKE_EDIT)
    config = root / ".delegate" / "config.toml"
    text = config.read_text()
    if default:
        text = text.replace('default_worker = "fake"', 'default_worker = "edit"', 1)
    config.write_text(text + textwrap.dedent(f"""
        [workers.edit]
        driver = "generic"
        command = ["{PY}", "fake_edit.py"]
        """))
    (root / ".gitignore").write_text((root / ".gitignore").read_text() + "fake_edit.py\n")


def edit_spec(root, name, scope, ops, extra=""):
    spec = root / ".plan" / f"{name}.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text(f"# {name}\n\n## Scope\n" + "".join(f"- `{p}`\n" for p in scope)
                    + "\n## Out of scope\n- rest\n\n## Spec\n" + "\n".join(ops) + f"\n\n{extra}## Verify\nnone\n",
                    encoding="utf-8")
    return spec


@pytest.fixture
def edit_project(project):
    add_edit_worker(project)
    return project


def flags(root, task_id, kind=None):
    return [f for f in task(root, task_id).get("flags", []) if kind is None or f["kind"] == kind]


def test_task_that_deletes_another_tasks_file_is_flagged_and_restore_fixes_it(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["src/a.txt"], ["WRITE: src/a.txt one"])))
    board(root, "dispatch")
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["WRITE: b.txt two", "DELETE: src/a.txt"])))
    board(root, "dispatch")
    [damage] = flags(root, "T001", "damaged")
    assert damage["severity"] == "danger" and damage["files"] == ["src/a.txt"]
    assert damage["suspects"] == ["T002"] and "during T002" in damage["message"]
    assert "DANGER:damaged" in board(root, "list").stdout
    assert "board restore T001" in board(root, "show", "T001").stdout

    refused = board(root, "accept", "T001", check=False)
    assert refused.returncode and "board restore T001" in refused.stderr
    assert "T001 restored" in board(root, "restore", "T001").stdout
    assert (root / "src" / "a.txt").read_text() == "one\n"
    assert flags(root, "T001", "damaged") == []
    board(root, "accept", "T001")
    assert task(root, "T001")["status"] == "accepted"


def test_follow_up_task_in_the_same_scope_is_not_damage(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    board(root, "add", str(edit_spec(root, "a2", ["a.txt"], ["WRITE: a.txt two"])), "--after", "T001")
    board(root, "dispatch")
    assert (root / "a.txt").read_text() == "two\n"
    assert flags(root, "T001") == [] and flags(root, "T002") == []
    board(root, "accept", "T001")


def test_lead_edit_is_flagged_and_restore_needs_overwrite_when_patch_conflicts(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    board(root, "dispatch")
    (root / "a.txt").write_text("lead\n")  # not a deletion: a warning, attributed to nobody
    board(root, "accept", "T001", check=False)  # runs the check
    [damage] = flags(root, "T001", "damaged")
    assert damage["severity"] == "warn" and "lead or an unknown process" in damage["message"]
    conflict = board(root, "restore", "T001", check=False)
    assert conflict.returncode and "--overwrite" in conflict.stderr
    assert (root / "a.txt").read_text() == "lead\n"  # nothing changed
    board(root, "restore", "T001", "--overwrite")
    assert (root / "a.txt").read_text() == "one\n"
    board(root, "accept", "T001")


def test_accept_force_takes_the_current_state(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    board(root, "dispatch")
    (root / "a.txt").unlink()
    board(root, "accept", "T001", "--force")
    t = task(root, "T001")
    assert t["status"] == "accepted" and not flags(root, "T001")
    (root / "a.txt").write_text("again\n")  # after accept, compared with the accepted state
    board(root, "add", str(edit_spec(root, "c", ["c.txt"], ["WRITE: c.txt x"])))
    board(root, "dispatch")
    assert "after accept" in flags(root, "T001", "damaged")[0]["message"]


def test_board_works_in_a_path_with_vietnamese_letters_and_spaces(tmp_path):
    root = make_project(tmp_path / "dự án thử" / "mã nguồn")
    add_edit_worker(root)
    board(root, "add", str(edit_spec(root, "a", ["thư_mục/a.txt"], ["WRITE: thư_mục/a.txt một"])))
    board(root, "dispatch")
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["WRITE: b.txt hai", "DELETE: thư_mục/a.txt"])))
    board(root, "dispatch")
    assert flags(root, "T001", "damaged")[0]["files"] == ["thư_mục/a.txt"]
    assert "report ok" in board(root, "list").stdout
    board(root, "restore", "T001")
    assert (root / "thư_mục" / "a.txt").read_text(encoding="utf-8") == "một\n"
