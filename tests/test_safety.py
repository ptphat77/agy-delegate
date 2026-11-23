"""Shared working tree safety: tasks that damage other tasks' files, restore."""

import json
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


def enable_auto_restore(root):
    config = root / ".delegate" / "config.toml"
    config.write_text(config.read_text().replace("[board]", "[board]\nauto_restore_victims = true", 1))


def test_auto_restore_victims_puts_back_files_another_worker_deleted(edit_project):
    root = edit_project
    enable_auto_restore(root)
    board(root, "add", str(edit_spec(root, "a", ["src/a.txt"], ["WRITE: src/a.txt one"])))
    board(root, "dispatch")
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["WRITE: b.txt two", "DELETE: src/a.txt"])))
    out = board(root, "dispatch").stdout
    assert "T001: restored automatically after T002 changed them: src/a.txt" in out
    assert (root / "src" / "a.txt").read_text() == "one\n"  # put back without the lead doing anything
    assert flags(root, "T001", "damaged") == []
    [note] = flags(root, "T001", "auto_restored")
    assert note["severity"] == "warn" and note["suspects"] == ["T002"]
    assert task(root, "T001")["auto_restored"][0]["files"] == ["src/a.txt"]
    assert "auto_restored" in board(root, "list").stdout
    board(root, "accept", "T001")  # nothing left to restore by hand
    assert task(root, "T002")["status"] == "submitted"  # the culprit is still the lead's to review


def test_auto_restore_is_off_by_default(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["src/a.txt"], ["WRITE: src/a.txt one"])))
    board(root, "dispatch")
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["DELETE: src/a.txt"])))
    board(root, "dispatch")
    assert not (root / "src" / "a.txt").exists() and flags(root, "T001", "damaged")  # off: only flagged
    assert not flags(root, "T001", "auto_restored")


def test_auto_restore_never_undoes_the_leads_own_deletion(edit_project):
    root = edit_project
    enable_auto_restore(root)
    board(root, "add", str(edit_spec(root, "a", ["src/a.txt"], ["WRITE: src/a.txt one"])))
    board(root, "dispatch")
    (root / "src" / "a.txt").unlink()  # the lead removes the file on purpose
    board(root, "add", str(edit_spec(root, "c", ["c.txt"], ["WRITE: c.txt three"])))  # an unrelated task runs next
    out = board(root, "dispatch").stdout
    assert "restored automatically" not in out
    assert not (root / "src" / "a.txt").exists()  # not put back
    [damage] = flags(root, "T001", "damaged")
    assert damage["suspects"] == ["T002"] and damage["culprits"] == []  # T002 merely ran meanwhile
    assert not flags(root, "T001", "auto_restored")


def test_auto_restore_only_puts_back_the_files_the_worker_touched(edit_project):
    root = edit_project
    enable_auto_restore(root)
    board(root, "add", str(edit_spec(root, "a", ["src/a.txt", "src/lead.txt"],
                                      ["WRITE: src/a.txt one", "WRITE: src/lead.txt two"])))
    board(root, "dispatch")
    (root / "src" / "lead.txt").write_text("lead edit\n")  # the lead's own edit to another of its files
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["DELETE: src/a.txt"])))
    board(root, "dispatch")
    assert (root / "src" / "a.txt").read_text() == "one\n"  # the worker's deletion is undone
    assert (root / "src" / "lead.txt").read_text() == "lead edit\n"  # the lead's edit is not
    assert flags(root, "T001", "damaged")[0]["files"] == ["src/lead.txt"]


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


def test_adopt_takes_only_the_leads_own_edits_and_keeps_other_checks(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt", "b.txt"], ["WRITE: a.txt one", "WRITE: b.txt two"])))
    board(root, "dispatch")
    (root / "a.txt").write_text("lead fix\n")
    (root / "b.txt").write_text("lead other\n")
    refused = board(root, "accept", "T001", check=False)
    assert refused.returncode and "board adopt T001" in refused.stderr
    assert sorted(flags(root, "T001", "damaged")[0]["files"]) == ["a.txt", "b.txt"]
    bad = board(root, "adopt", "T001", "c.txt", check=False)
    assert bad.returncode and "not flagged" in bad.stderr
    out = board(root, "adopt", "T001", "a.txt").stdout
    assert "adopted the current state of a.txt" in out and "still flagged: b.txt" in out
    assert flags(root, "T001", "damaged")[0]["files"] == ["b.txt"]  # only the adopted file was re-baselined
    assert board(root, "accept", "T001", check=False).returncode  # b.txt is still damaged
    board(root, "adopt", "T001")  # no paths: every flagged file
    assert flags(root, "T001", "damaged") == []
    board(root, "accept", "T001")
    t = task(root, "T001")
    assert t["status"] == "accepted" and [a["files"] for a in t["adopted"]] == [["a.txt"], ["b.txt"]]
    assert (root / "a.txt").read_text() == "lead fix\n"  # the lead's edit is kept, not restored
    assert "adopted" in board(root, "show", "T001").stdout


def test_adopt_a_file_the_lead_deleted(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    board(root, "dispatch")
    (root / "a.txt").unlink()
    board(root, "adopt", "T001")
    assert flags(root, "T001", "damaged") == []
    board(root, "accept", "T001")
    assert board(root, "adopt", "T001").stdout.startswith("T001: no files changed")


def test_adopt_refuses_what_a_worker_did_unless_named_or_forced(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["src/a.txt"], ["WRITE: src/a.txt one"])))
    board(root, "dispatch")
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["DELETE: src/a.txt"])))
    board(root, "dispatch")
    [damage] = flags(root, "T001", "damaged")
    assert damage["culprits"] == ["T002"] and damage["culprit_files"] == ["src/a.txt"]
    refused = board(root, "adopt", "T001", check=False)
    assert refused.returncode and "T002" in refused.stderr and "not because of you" in refused.stderr
    assert flags(root, "T001", "damaged")  # nothing adopted
    named = board(root, "adopt", "T001", "src/a.txt")  # naming the path is a deliberate choice, with a warning
    assert "which task(s) T002 changed" in named.stderr and flags(root, "T001", "damaged") == []


def test_adopt_force_takes_a_workers_change(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["src/a.txt"], ["WRITE: src/a.txt one"])))
    board(root, "dispatch")
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["DELETE: src/a.txt"])))
    board(root, "dispatch")
    board(root, "adopt", "T001", "--force")
    assert flags(root, "T001", "damaged") == []


def test_adopt_normalizes_paths_and_handles_unicode_and_special_names(edit_project):
    root = edit_project
    names = ["dữliệu/tệp.txt", "a[1].txt"]
    board(root, "add", str(edit_spec(root, "a", names, [f"WRITE: {n} one" for n in names])))
    board(root, "dispatch")
    for n in names:
        (root / n).write_text("lead\n", encoding="utf-8")
    board(root, "adopt", "T001", "./a[1].txt")  # a leading ./ names the same file
    assert sorted(flags(root, "T001", "damaged")[0]["files"]) == ["dữliệu/tệp.txt"]
    board(root, "adopt", "T001")
    assert flags(root, "T001", "damaged") == []
    board(root, "accept", "T001")


def test_adopt_works_on_an_accepted_task_and_only_on_finished_ones(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["WRITE: b.txt two"])), "--after", "T001")
    board(root, "dispatch")
    board(root, "accept", "T001")
    (root / "a.txt").write_text("lead after accept\n")
    board(root, "add", str(edit_spec(root, "c", ["c.txt"], ["WRITE: c.txt x"])))
    board(root, "dispatch")
    assert "after accept" in flags(root, "T001", "damaged")[0]["message"]
    board(root, "adopt", "T001")  # re-baselines accepted_tree
    assert flags(root, "T001", "damaged") == [] and task(root, "T001")["status"] == "accepted"
    feedback = root / ".plan" / "fb.md"
    feedback.write_text("fix this first\n", encoding="utf-8")
    board(root, "reject", "T002", str(feedback))
    assert task(root, "T002")["status"] == "changes_requested"
    refused = board(root, "adopt", "T002", check=False)  # not a finished state: nothing to adopt edits into
    assert refused.returncode and "changes_requested" in refused.stderr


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


# stream-json worker in Claude Code's format that runs a destructive command and records its argv.
FAKE_CLAUDE_DESTRUCTIVE = """
import json, re, sys
brief = sys.stdin.buffer.read().decode("utf-8")
task = re.search(r"# Task id: (T\\d+)", brief).group(1)
open("argv.txt", "w").write(json.dumps(sys.argv))
emit = lambda e: print(json.dumps(e), flush=True)
emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash",
                                                   "input": {"command": "git checkout -- src/"}}]}})
emit({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}})
open("mine.txt", "w").write("x\\n")
emit({"type": "result", "subtype": "success", "usage": {"input_tokens": 1, "output_tokens": 1},
      "result": f"WORKER REPORT {task}\\nFiles: mine.txt\\nVerify: none\\nok\\nBehaviour changes: none\\nNotes: none"})
"""


def check_command(root, command, task_id="T001"):
    import json as _json, os as _os, subprocess as _sp, sys as _sys
    return _sp.run([_sys.executable, ".delegate/kit/board.py", "check-command"], cwd=root, text=True,
                   capture_output=True, input=_json.dumps({"tool_input": {"command": command}}),
                   env={**_os.environ, "BOARD_WORKER": "1", "BOARD_TASK": task_id}, check=False)


def test_destructive_command_is_flagged_and_claude_workers_get_the_blocking_hook(edit_project):
    import json as _json
    root = edit_project
    (root / "fake_cd.py").write_text(FAKE_CLAUDE_DESTRUCTIVE)
    config = root / ".delegate" / "config.toml"
    config.write_text(config.read_text() + textwrap.dedent(f"""
        [workers.cd]
        driver = "claude"
        command = ["{PY}", "fake_cd.py"]
        model_args = []
        """))
    (root / ".gitignore").write_text((root / ".gitignore").read_text() + "fake_cd.py\nargv.txt\n")
    board(root, "add", str(edit_spec(root, "a", ["src/a.txt"], ["WRITE: src/a.txt one"])))
    board(root, "dispatch")
    board(root, "add", str(edit_spec(root, "b", ["mine.txt"], [])), "--worker", "cd")
    board(root, "dispatch")
    [hit] = flags(root, "T002", "destructive")
    assert hit["severity"] == "danger" and "git checkout -- src/" in hit["message"] and hit["affects"] == ["T001"]
    assert "DANGER:destructive" in board(root, "list").stdout
    assert (root / ".plan" / "board" / "T002-r1-a1.commands.log").read_text().strip() == "git checkout -- src/"

    argv = _json.loads((root / "argv.txt").read_text())
    settings = _json.loads(open(argv[argv.index("--settings") + 1], encoding="utf-8").read())
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert hook.endswith('board.py" check-command')

    blocked = check_command(root, "git reset --hard", "T002")
    assert blocked.returncode == 2 and "git reset" in blocked.stderr
    assert check_command(root, "rm src/a.txt", "T002").returncode == 2  # T002's scope is mine.txt
    assert check_command(root, "rm mine.txt; go test ./...", "T002").returncode == 0
    assert check_command(root, "git status", "T002").returncode == 0


def test_deleting_files_and_tests_outside_the_scope_is_danger(edit_project):
    import subprocess as _sp
    root = edit_project
    (root / "pkg").mkdir()
    (root / "pkg" / "api_test.go").write_text("package pkg\n")
    (root / "pkg" / "api.go").write_text("package pkg\n")
    _sp.run(["git", "add", "-A"], cwd=root, check=True)
    _sp.run(["git", "commit", "-qm", "pkg"], cwd=root, check=True)
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one", "DELETE: pkg/api_test.go",
                                                            "DELETE: pkg/api.go"])))
    board(root, "dispatch")
    by_kind = {f["kind"]: f for f in flags(root, "T001")}
    assert by_kind["deleted"]["severity"] == "danger"
    assert by_kind["deleted"]["files"] == ["pkg/api.go", "pkg/api_test.go"]
    assert by_kind["tests"]["severity"] == "danger" and by_kind["tests"]["files"] == ["pkg/api_test.go"]
    shown = board(root, "show", "T001").stdout
    assert "DANGER (deleted): deleted outside its scope" in shown


def test_fewer_tests_than_the_baseline_is_flagged(edit_project):
    from test_e2e import CALL
    root = edit_project
    config = root / ".delegate" / "config.toml"
    config.write_text(config.read_text().replace("guard_baseline = false", "guard_baseline = true", 1)
                      .replace("[board]", '[board]\ntest_count_regex = "(\\\\d+) passed"', 1))
    guard = (f"## Guard\n```\n{CALL}\"{PY}\" -c \"import pathlib; "
             "print(('1' if pathlib.Path('a.txt').exists() else '3') + ' passed')\"\n```\n\n")
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"], extra=guard)))
    board(root, "dispatch")
    t = task(root, "T001")
    assert t["guard_baseline"]["commands"][0]["test_count"] == 3 and t["guard"]["commands"][0]["test_count"] == 1
    [count] = flags(root, "T001", "test_count")
    assert "3 -> 1" in count["message"]


def test_final_guard_runs_once_the_board_is_empty(edit_project):
    root = edit_project
    config = root / ".delegate" / "config.toml"
    config.write_text(config.read_text().replace("[board]", '[board]\nfinal_guard = ["git --version"]', 1))
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    board(root, "add", str(edit_spec(root, "b", ["b.txt"], ["WRITE: b.txt two"])))
    out = board(root, "dispatch", "--parallel", "2").stdout
    assert sum(line.endswith("final guard: ok") for line in out.splitlines()) == 1  # ran once
    final = json.loads((root / ".plan" / "board" / "_final_guard.json").read_text(encoding="utf-8"))
    assert final["passed"] and final["tasks"] == ["T001", "T002"]
    assert "final guard: ok at" in board(root, "list").stdout

    config.write_text(config.read_text().replace('final_guard = ["git --version"]',
                                                 'final_guard = ["git no-such-command"]', 1))
    failed = board(root, "final-guard", check=False)
    assert failed.returncode == 1 and "FAILED" in failed.stdout
    assert "final guard: FAIL (git no-such-command)" in board(root, "list").stdout


def test_no_final_guard_configured(edit_project):
    root = edit_project
    board(root, "add", str(edit_spec(root, "a", ["a.txt"], ["WRITE: a.txt one"])))
    assert "final guard" not in board(root, "dispatch").stdout
    assert "No final guard configured" in board(root, "final-guard", check=False).stderr


def test_verify_serial_never_overlaps_verify_runs(edit_project):
    from test_e2e import CALL
    root = edit_project
    config = root / ".delegate" / "config.toml"
    config.write_text(config.read_text().replace("[board]", "[board]\nverify_serial = true", 1))
    for name in ("a", "b"):
        verify = (f"{CALL}\"{PY}\" -c \"import time; s=time.time(); time.sleep(1.5); "
                  f"open('.plan/v_{name}','w').write(str(s)+' '+str(time.time()))\"")
        spec = edit_spec(root, name, [f"{name}.txt"], [f"WRITE: {name}.txt x"])
        spec.write_text(spec.read_text(encoding="utf-8").replace("## Verify\nnone\n", f"## Verify\n```\n{verify}\n```\n"),
                        encoding="utf-8")
        board(root, "add", str(spec))
    board(root, "dispatch", "--parallel", "2")
    (a0, a1), (b0, b1) = (map(float, (root / ".plan" / f"v_{n}").read_text().split()) for n in "ab")
    assert a1 <= b0 or b1 <= a0, "Verify runs overlapped despite verify_serial"
