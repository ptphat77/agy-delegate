"""End to end: init a throwaway git project, then run the vendored board with fake workers."""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1]
PY = Path(sys.executable).as_posix()

# Plain-text worker: edits the file named in the brief, prints a report (generic driver).
FAKE_GENERIC = """
import re, sys
brief = sys.stdin.read()
task = re.search(r"# Task id: (T\\d+)", brief).group(1)
if "fix this first" in brief:
    open("hello.txt", "a").write("fixed\\n")
else:
    open("hello.txt", "w").write("hello\\n")
print("working")
print(f"WORKER REPORT {task}\\nFiles: hello.txt\\nVerify: none\\nok\\nNotes: none")
"""

# stream-json worker in Claude Code's format whose shell command hangs until the board kills it.
FAKE_CLAUDE = """
import json, re, subprocess, sys, time
brief = sys.stdin.read()
task = re.search(r"# Task id: (T\\d+)", brief).group(1)
emit = lambda e: print(json.dumps(e), flush=True)
emit({"type": "system", "subtype": "init"})
time.sleep(2)
emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "sleep forever"}}]}})
code = subprocess.run([sys.executable, "-c", "import time; time.sleep(600)"]).returncode
emit({"type": "user", "message": {"content": [{"type": "tool_result", "content": f"exit {code}"}]}})
open("out.txt", "w").write(f"exit {code}\\n")
emit({"type": "result", "subtype": "success", "result": f"WORKER REPORT {task}\\nFiles: out.txt\\nNotes: none",
      "usage": {"input_tokens": 10, "output_tokens": 5}})
"""


def run(cwd, *args, check=True, env=None):
    result = subprocess.run([sys.executable, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                            env={**os.environ, "BOARD_POLL_S": "0.5", **(env or {})})
    if check and result.returncode:
        raise AssertionError(f"{args} failed:\n{result.stdout}\n{result.stderr}")
    return result


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path / "proj")


def make_project(root):
    root.mkdir(parents=True)
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", *args], cwd=root, check=True)
    (root / "README.md").write_text("x\n")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True)
    (root / "fake_generic.py").write_text(FAKE_GENERIC)
    (root / "fake_claude.py").write_text(FAKE_CLAUDE)
    out = run(root, str(KIT / "board.py"), "init", "--lead", "claude", "--lead", "antigravity", "--lead", "codex",
              "--worker", "fake").stdout
    assert ".delegate/kit/" in out
    config = root / ".delegate" / "config.toml"
    config.write_text(config.read_text() + textwrap.dedent(f"""
        [workers.fake]
        driver = "generic"
        command = ["{PY}", "fake_generic.py"]

        [workers.fakeclaude]
        driver = "claude"
        command = ["{PY}", "fake_claude.py"]
        model_args = []
        """))
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "board"], cwd=root, check=True)
    return root


def board(root, *args, **kw):
    return run(root, ".delegate/kit/board.py", *args, **kw)


def task(root, task_id):
    return json.loads((root / ".plan" / "board" / f"{task_id}.json").read_text(encoding="utf-8"))


def test_init_writes_lead_entry_points(project):
    skill = (project / ".claude/skills/delegate/SKILL.md").read_text()
    assert "uv run -q --script .delegate/kit/board.py" in skill and "agy-delegate:generated" in skill
    assert (project / ".agents/workflows/worker.md").exists()
    assert "agy-delegate:start" in (project / "AGENTS.md").read_text()
    assert "/.plan/" in (project / ".gitignore").read_text()
    # Re-running keeps project files and does not duplicate the AGENTS.md block.
    (project / ".delegate/lead-policy.md").write_text("mine")
    board(project, "init", "--lead", "codex")
    assert (project / ".delegate/lead-policy.md").read_text() == "mine"
    assert (project / "AGENTS.md").read_text().count("agy-delegate:start") == 1
    assert "fake" in board(project, "doctor").stdout


def test_dispatch_review_cycle(project):
    spec = project / ".plan" / "t1.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text("# Task 1: say hello\nWrite hello.txt\n")
    assert board(project, "add", str(spec)).stdout.strip() == "T001"
    board(project, "dispatch")
    t = task(project, "T001")
    assert t["status"] == "submitted" and t["worker"] == "fake"
    shown = board(project, "show", "T001").stdout
    assert "WORKER REPORT T001" in shown and "+hello" in shown and ".plan" not in shown.split("=== Changes")[1]

    fb = project / ".plan" / "fb.md"
    fb.write_text("add a line\n")
    board(project, "reject", "T001", str(fb))
    board(project, "dispatch")
    assert task(project, "T001")["status"] == "submitted"
    assert "+fixed" in board(project, "show", "T001").stdout

    board(project, "revert", "T001")
    assert not (project / "hello.txt").exists()
    assert board(project, "wait", "--timeout", "5").returncode == 0


def test_board_runs_verify_after_report(project):
    spec = project / ".plan" / "t3.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text("# Task 3: verify\n\n## Scope\n- `hello.txt`\n\n## Out of scope\n- rest\n\n"
                    "## Verify\n```\ngit --version\ngit no-such-command\n```\n\n## Done when\n- ok\n")
    added = board(project, "add", str(spec))
    assert "warning" not in added.stderr
    board(project, "dispatch")
    v = task(project, "T001")["verify"]
    assert [c["command"] for c in v["commands"]] == ["git --version", "git no-such-command"]
    assert v["commands"][0]["exit"] == 0 and "git version" in v["commands"][0]["output"]
    assert v["commands"][1]["exit"] != 0 and not v["passed"]
    assert "verify FAIL" in board(project, "list").stdout
    assert "=== Verify run by the board" in board(project, "show", "T001").stdout


def test_add_warns_on_missing_sections(project):
    spec = project / ".plan" / "t4.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text("# Task 4: bare\n")
    assert "## Scope, ## Out of scope, ## Verify" in board(project, "add", str(spec)).stderr


def test_hung_command_is_killed_and_worker_continues(project):
    spec = project / ".plan" / "t2.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text("# Task 2: hang\n")
    board(project, "add", str(spec), "--worker", "fakeclaude", "--idle-timeout", "0.05")
    board(project, "dispatch")
    t = task(project, "T001")
    assert t["status"] == "submitted", t
    assert t["hung_commands"] == ["Bash sleep forever"]
    assert t["usage"][0]["total_tokens"] == 15
    assert (project / "out.txt").exists()


def test_worker_cannot_use_board(project):
    r = board(project, "add", "x.md", check=False, env={"BOARD_WORKER": "1"})
    assert r.returncode and "for the lead" in r.stderr


# Worker that writes the files named on `WRITE:` lines of the brief, sleeping in between so that
# parallel runs overlap in time; it logs start/end times to <task>.times.
FAKE_SLOW = """
import re, sys, time
brief = sys.stdin.read()
task = re.search(r"# Task id: (T\\d+)", brief).group(1)
start = time.time()
for path, text in re.findall(r"^WRITE: (\\S+) (.*)$", brief, re.M):
    open(path, "w").write(text + "\\n")
time.sleep(2)
open(f"{task}.times", "w").write(f"{start} {time.time()}")
print(f"WORKER REPORT {task}\\nFiles: x\\nVerify: none\\nok\\nNotes: none")
"""


def add_slow_worker(root):
    (root / "fake_slow.py").write_text(FAKE_SLOW)
    config = root / ".delegate" / "config.toml"
    config.write_text(config.read_text() + textwrap.dedent(f"""
        [workers.slow]
        driver = "generic"
        command = ["{PY}", "fake_slow.py"]
        """))
    (root / ".gitignore").write_text((root / ".gitignore").read_text() + "*.times\nfake_slow.py\n")


def slow_spec(root, name, scope, writes):
    spec = root / ".plan" / f"{name}.md"
    spec.parent.mkdir(exist_ok=True)
    body = "\n".join(f"WRITE: {path} {text}" for path, text in writes)
    spec.write_text(f"# {name}\n\n## Scope\n" + "".join(f"- `{p}`\n" for p in scope)
                    + f"\n## Out of scope\n- rest\n\n## Spec\n{body}\n\n## Verify\nnone\n")
    return spec


def times(root, task_id):
    start, end = map(float, (root / f"{task_id}.times").read_text().split())
    return start, end


def test_parallel_runs_disjoint_scopes_together(project):
    add_slow_worker(project)
    board(project, "add", str(slow_spec(project, "a", ["a.txt"], [("a.txt", "a")])), "--worker", "slow")
    board(project, "add", str(slow_spec(project, "b", ["b.txt"], [("b.txt", "b")])), "--worker", "slow")
    board(project, "add", str(slow_spec(project, "a2", ["a.txt"], [("a.txt", "a2")])), "--worker", "slow")
    board(project, "dispatch", "--parallel", "3")
    a, b, a2 = (times(project, t) for t in ("T001", "T002", "T003"))
    assert b[0] < a[1] and a[0] < b[1], "disjoint scopes should overlap in time"
    assert a2[0] >= a[1], "a task sharing a scope must wait for the running one"
    assert all(task(project, t)["status"] == "submitted" for t in ("T001", "T002", "T003"))


def test_after_waits_for_dependency(project):
    add_slow_worker(project)
    board(project, "add", str(slow_spec(project, "a", ["a.txt"], [("a.txt", "a")])), "--worker", "slow")
    board(project, "add", str(slow_spec(project, "b", ["b.txt"], [("b.txt", "b")])), "--worker", "slow",
          "--after", "T001")
    assert board(project, "add", str(slow_spec(project, "c", ["c.txt"], [])), "--after", "T009",
                 check=False).returncode
    board(project, "dispatch", "--parallel", "2")
    assert times(project, "T002")[0] >= times(project, "T001")[1]


def test_show_and_revert_are_limited_to_scope(project):
    add_slow_worker(project)
    spec = slow_spec(project, "a", ["mod.py"], [("mod.py", "def run(db_url=None): pass"), ("extra.txt", "x")])
    board(project, "add", str(spec), "--worker", "slow")
    board(project, "dispatch")
    shown = board(project, "show", "T001").stdout
    in_scope, _, outside = shown.partition("=== Changes outside the task's scope")
    assert "+def run(db_url=None): pass" in in_scope and "extra.txt" not in in_scope
    assert "extra.txt" in outside
    assert "mod.py: + def run(db_url=None): pass" in shown  # signature lines section
    assert "no 'Behaviour changes:' line" in shown
    board(project, "revert", "T001")
    assert not (project / "mod.py").exists() and (project / "extra.txt").exists()


def test_board_runs_guard_after_verify(project):
    spec = project / ".plan" / "t5.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text("# Task 5: guard\n\n## Scope\n- `hello.txt`\n\n## Out of scope\n- rest\n\n"
                    "## Verify\n```\ngit --version\n```\n\n## Guard\n```\ngit no-such-command\n```\n")
    board(project, "add", str(spec))
    board(project, "dispatch")
    t = task(project, "T001")
    assert t["verify"]["passed"] and not t["guard"]["passed"]
    listed = board(project, "list").stdout
    assert "verify ok" in listed and "guard FAIL" in listed
    assert "=== Guard run by the board" in board(project, "show", "T001").stdout


CALL = "& " if os.name == "nt" else ""  # PowerShell needs the call operator to run a quoted path


def _enable_guard_baseline(project):
    config = project / ".delegate" / "config.toml"
    text = config.read_text()
    assert "guard_baseline = false" in text
    config.write_text(text.replace("guard_baseline = false", "guard_baseline = true", 1))


def test_guard_baseline_marks_failures_that_already_existed(project):
    _enable_guard_baseline(project)
    spec = project / ".plan" / "t6.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text("# Task 6: baseline\n\n## Scope\n- `hello.txt`\n\n## Out of scope\n- rest\n\n"
                    "## Verify\n```\ngit --version\n```\n\n## Guard\n```\ngit no-such-command\n```\n")
    board(project, "add", str(spec))
    board(project, "dispatch")
    t = task(project, "T001")
    assert not t["guard_baseline"]["passed"] and not t["guard"]["passed"]
    assert t["guard"]["preexisting"] == ["git no-such-command"]
    assert "guard FAIL (pre-existing)" in board(project, "list").stdout
    assert "had already failed before the worker started" in board(project, "show", "T001").stdout


def test_guard_baseline_does_not_excuse_new_failures(project):
    _enable_guard_baseline(project)
    spec = project / ".plan" / "t7.md"
    spec.parent.mkdir(exist_ok=True)
    # Passes before the worker runs (hello.txt absent), fails after it created hello.txt.
    spec.write_text("# Task 7: new failure\n\n## Scope\n- `hello.txt`\n\n## Out of scope\n- rest\n\n"
                    f"## Guard\n```\n{CALL}\"{PY}\" -c "
                    "\"import pathlib,sys; sys.exit(int(pathlib.Path('hello.txt').exists()))\"\n```\n")
    board(project, "add", str(spec))
    board(project, "dispatch")
    t = task(project, "T001")
    assert t["guard_baseline"]["passed"] and not t["guard"]["passed"]
    assert t["guard"]["preexisting"] == []
    listed = board(project, "list").stdout
    assert "guard FAIL" in listed and "pre-existing" not in listed


# Worker that asks first; once the brief carries the lead's answer it writes it to ask.txt and
# sends a complete report.
FAKE_ASK = """
import re, sys
brief = sys.stdin.read()
task = re.search(r"# Task id: (T\\d+)", brief).group(1)
answer = re.search(r"## Answer\\s+(.+)", brief)
if not answer:
    print(f"WORKER QUESTION {task}\\nQuestions:\\n1. Which greeting?; assume hello\\nFiles: none")
else:
    open("ask.txt", "w").write(answer.group(1).strip() + "\\n")
    print(f"WORKER REPORT {task}\\nFiles: ask.txt\\nVerify: none\\nok\\nBehaviour changes: none\\nNotes: none")
"""


def add_ask_worker(root):
    (root / "fake_ask.py").write_text(FAKE_ASK)
    config = root / ".delegate" / "config.toml"
    config.write_text(config.read_text() + textwrap.dedent(f"""
        [workers.ask]
        driver = "generic"
        command = ["{PY}", "fake_ask.py"]
        """))
    (root / ".gitignore").write_text((root / ".gitignore").read_text() + "fake_ask.py\n")


def check_edit(root, path, env=None):
    return subprocess.run([sys.executable, ".delegate/kit/board.py", "check-edit"], cwd=root, text=True,
                          capture_output=True, input=json.dumps({"tool_input": {"file_path": str(path)}}),
                          env={**os.environ, **(env or {})}, check=False)


def test_question_answer_cycle(project):
    add_ask_worker(project)
    spec = project / ".plan" / "ask.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text("# Task: greet\n\n## Scope\n- `ask.txt`\n\n## Out of scope\n- rest\n\n## Verify\nnone\n")
    board(project, "add", str(spec), "--worker", "ask")
    board(project, "dispatch")
    t = task(project, "T001")
    assert t["status"] == "needs_answer" and "Which greeting?" in t["questions"][0]
    assert "verify" not in t and not (project / "ask.txt").exists()
    assert board(project, "wait", "--timeout", "5").returncode == 0  # a question is not open work

    assert "`ask.txt`" in board(project, "locked").stdout
    assert board(project, "locked", "ask.txt", check=False).returncode == 1
    assert board(project, "locked", "README.md", check=False).returncode == 0
    blocked = check_edit(project, project / "ask.txt")
    assert blocked.returncode == 2 and "T001" in blocked.stderr
    assert check_edit(project, project / "README.md").returncode == 0
    assert check_edit(project, project / "ask.txt", env={"BOARD_WORKER": "1"}).returncode == 0
    assert "Not answered yet" in board(project, "show", "T001").stdout

    answer = project / ".plan" / "answer.md"
    answer.write_text("bonjour\n")
    board(project, "answer", "T001", str(answer))
    assert task(project, "T001")["status"] == "pending"
    board(project, "dispatch")
    t = task(project, "T001")
    assert t["status"] == "submitted" and t["feedback"] == []
    assert (project / "ask.txt").read_text() == "bonjour\n"
    assert t["report_issues"] == [] and "report ok" in board(project, "list").stdout
    shown = board(project, "show", "T001").stdout
    assert "=== Question 1 from the worker" in shown and "--- Answer\nbonjour" in shown
    assert check_edit(project, project / "ask.txt").returncode == 0  # submitted: no longer locked
    assert board(project, "answer", "T001", str(answer), check=False).returncode


def test_report_issues_compare_files_with_diff(project):
    add_slow_worker(project)
    spec = slow_spec(project, "a", ["mod.py"], [("mod.py", "x = 1")])
    board(project, "add", str(spec), "--worker", "slow")
    board(project, "dispatch")
    issues = task(project, "T001")["report_issues"]  # the slow worker reports `Files: x`
    assert "report has no 'Behaviour changes:' line" in issues
    assert "changed but not in 'Files:': mod.py" in issues
    assert "in 'Files:' but unchanged: x" in issues
    assert "report ?" in board(project, "list").stdout


def test_init_merges_claude_edit_hook(project):
    settings = project / ".claude" / "settings.json"
    data = json.loads(settings.read_text())
    data["permissions"] = {"allow": ["Bash(ls)"]}
    settings.write_text(json.dumps(data))
    board(project, "init", "--lead", "claude")
    data = json.loads(settings.read_text())
    assert data["permissions"] == {"allow": ["Bash(ls)"]}
    hooks = [h["command"] for e in data["hooks"]["PreToolUse"] for h in e["hooks"]]
    # anchored at the project dir: Claude Code runs hooks in the session's cwd, maybe a subfolder
    assert hooks == ['uv run -q --script "$CLAUDE_PROJECT_DIR/.delegate/kit/board.py" check-edit']


# Worker that runs out of quota on the model "spent" and works on any other model.
FAKE_QUOTA = """
import re, sys
brief = sys.stdin.read()
task = re.search(r"# Task id: (T\\d+)", brief).group(1)
model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else "none"
if model == "spent":
    print("RESOURCE_EXHAUSTED: Individual quota reached. Resets in 25h36m.", file=sys.stderr)
    sys.exit(1)
open(f"{task}.txt", "w").write(model + "\\n")
print(f"WORKER REPORT {task}\\nFiles: {task}.txt\\nVerify: none\\nBehaviour changes: none\\nNotes: none")
"""


def add_quota_worker(root, fallback=None):
    (root / "fake_quota.py").write_text(FAKE_QUOTA)
    config = root / ".delegate" / "config.toml"
    extra = f"quota_fallback = {fallback!r}\n".replace("'", '"') if fallback else ""
    config.write_text(config.read_text() + textwrap.dedent(f"""
        [workers.quota]
        driver = "generic"
        command = ["{PY}", "fake_quota.py"]
        model_args = ["--model", "{{model}}"]
        models = {{ default = "spent", ok = "fresh" }}
        """) + extra)
    (root / ".gitignore").write_text((root / ".gitignore").read_text() + "fake_quota.py\n")


def quota_spec(root, name):
    spec = root / ".plan" / f"{name}.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text(f"# Task: {name}\n\n## Scope\n- `{name}.txt`\n\n## Out of scope\n- rest\n\n## Verify\nnone\n")
    return spec


def test_quota_is_per_model_and_requeue_can_switch_model(project):
    add_quota_worker(project)
    board(project, "add", str(quota_spec(project, "a")), "--worker", "quota")         # default -> spent
    board(project, "add", str(quota_spec(project, "b")), "--worker", "quota", "--model", "ok")
    out = board(project, "dispatch", check=False)
    assert out.returncode  # something ran out of quota
    assert "quota (model spent)" in out.stderr and "Resets in 25h36m" in out.stdout
    assert task(project, "T001")["status"] == "pending"
    assert task(project, "T002")["status"] == "submitted"  # another model of the same worker kept going
    assert "Resets in 25h36m" in board(project, "show", "T001").stdout

    assert "model ok" in board(project, "requeue", "T001", "--model", "ok").stdout
    board(project, "dispatch")
    assert task(project, "T001")["status"] == "submitted"
    assert (project / "T001.txt").read_text() == "fresh\n"
    assert "quota:ok" in board(project, "list").stdout


def test_quota_fallback_moves_task_to_next_model(project):
    add_quota_worker(project, fallback=["ok"])
    board(project, "add", str(quota_spec(project, "a")), "--worker", "quota")
    out = board(project, "dispatch")
    assert "moves to model ok" in out.stdout
    t = task(project, "T001")
    assert t["status"] == "submitted" and t["model"] == "ok"
    assert t["model_history"][0]["to"] == "ok"
    assert (project / "T001.txt").read_text() == "fresh\n"


def test_add_warns_on_commands_that_cannot_run(project):
    (project / "web").mkdir()
    (project / "web" / "package.json").write_text('{"scripts": {"test": "vitest", "typecheck": "tsc"}}')
    spec = project / ".plan" / "cmds.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text("# Task: cmds\n\n## Scope\n- `web/x.ts`\n\n## Out of scope\n- rest\n\n"
                    "## Verify\n```\ncd web; npm run typecheck\ncd web; npm run lint\ncd nowhere; npm test\n```\n\n"
                    "## Guard\n```\ncd web && pnpm build\n```\n")
    err = board(project, "add", str(spec)).stderr
    assert "web/package.json has no script `lint`" in err
    assert "directory nowhere does not exist" in err
    assert "no script `build`" in err
    assert "typecheck" not in err.split("no script")[0].split("`")[1]  # existing script not flagged


def test_answer_can_replace_scope_and_verify(project):
    add_ask_worker(project)
    spec = project / ".plan" / "ask.md"
    spec.parent.mkdir(exist_ok=True)
    spec.write_text("# Task: greet\n\n## Scope\n- `ask.txt`\n\n## Out of scope\n- rest\n\n"
                    "## Verify\n```\ngit no-such-command\n```\n\n## Done when\n- ok\n")
    board(project, "add", str(spec), "--worker", "ask")
    board(project, "dispatch")
    answer = project / ".plan" / "answer.md"
    answer.write_text("bonjour\n\n## Scope\n- `ask.txt`\n- `tests/`\n\n## Verify\n```\ngit --version\n```\n")
    assert "spec ## Scope and ## Verify replaced" in board(project, "answer", "T001", str(answer)).stdout
    t = task(project, "T001")
    assert "`tests/`" in t["spec"] and "git --version" in t["spec"] and "no-such-command" not in t["spec"]
    assert t["spec"].rstrip().endswith("- ok")  # sections after the replaced ones are kept
    board(project, "dispatch")
    t = task(project, "T001")
    assert t["verify"]["passed"] and t["verify"]["commands"][0]["command"] == "git --version"
    assert "replaced by an answer/feedback" in board(project, "show", "T001").stdout


def test_add_suggests_archiving_a_finished_board(project):
    first = project / ".plan" / "feature-a" / "t.md"
    first.parent.mkdir(parents=True)
    first.write_text("# Task: a\nWrite hello.txt\n")
    board(project, "add", str(first))
    board(project, "dispatch")
    board(project, "accept", "T001")
    second = project / ".plan" / "feature-b" / "t.md"
    second.parent.mkdir(parents=True)
    second.write_text("# Task: b\nWrite hello.txt\n")
    assert "board archive" in board(project, "add", str(second)).stderr
    third = project / ".plan" / "feature-a" / "t2.md"
    third.write_text("# Task: a2\nWrite hello.txt\n")
    assert "board archive" not in board(project, "add", str(third)).stderr  # T002 is open now
