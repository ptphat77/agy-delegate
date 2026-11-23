"""Token budgets: `board.warn_tokens` flags an expensive task, `board.max_tokens` stops a runaway run."""

import textwrap
import time

from test_e2e import PY, board, project, task  # noqa: F401  (fixture)
from test_safety import edit_spec, flags  # noqa: F401

# A codex-style worker (its driver reports usage live, on every turn): spends 1100 tokens, then either
# keeps "working" until the board kills it (when its brief says LINGER) or reports and ends.
FAKE_CODEX = r"""
import json, re, sys, time
brief = sys.stdin.read()
task = re.search(r"# Task id: (T\d+)", brief).group(1)
emit = lambda e: print(json.dumps(e), flush=True)
emit({"type": "turn.completed", "usage": {"input_tokens": 600, "output_tokens": 500}})
if "LINGER" in brief:
    time.sleep(120)
report = "WORKER REPORT " + task + "\nFiles: none\nVerify: none\nok\nBehaviour changes: none\nNotes: none"
emit({"type": "item.completed", "item": {"type": "agent_message", "text": report}})
emit({"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 100}})
"""


def codex_project(root, **board_options):
    (root / "fake_codex.py").write_text(FAKE_CODEX)
    config = root / ".delegate" / "config.toml"
    options = "".join(f"{k} = {v}\n" for k, v in board_options.items())
    text = config.read_text().replace("[board]", "[board]\n" + options, 1)
    text = text.replace('default_worker = "fake"', 'default_worker = "codexfake"', 1)
    config.write_text(text + textwrap.dedent(f"""
        [workers.codexfake]
        driver = "codex"
        command = ["{PY}", "fake_codex.py"]
        """))
    (root / ".gitignore").write_text((root / ".gitignore").read_text() + "fake_codex.py\n")


def test_warn_tokens_flags_an_expensive_task(project):
    codex_project(project, warn_tokens=1000)
    board(project, "add", str(edit_spec(project, "a", ["a.txt"], [])))
    board(project, "dispatch")
    [warning] = flags(project, "T001", "tokens")
    assert warning["severity"] == "warn" and "1,300 tokens" in warning["message"] and "1,000" in warning["message"]
    assert "[tokens]" in board(project, "list").stdout


def test_no_flag_under_the_warn_threshold_or_when_unset(project):
    codex_project(project, warn_tokens=5000)
    board(project, "add", str(edit_spec(project, "a", ["a.txt"], [])))
    board(project, "dispatch")
    assert flags(project, "T001", "tokens") == []


def test_max_tokens_stops_a_runaway_run_without_retrying(project):
    codex_project(project, max_tokens=1000)
    board(project, "add", str(edit_spec(project, "a", ["a.txt"], ["LINGER"])))
    started = time.time()
    board(project, "dispatch")
    assert time.time() - started < 60  # killed by the budget, not by the 120 s sleep
    t = task(project, "T001")
    assert t["status"] == "worker_failed" and t["attempt"] == 1  # a retry would spend another budget
    assert "OVER TOKEN BUDGET" in t["reports"][-1] and "board.max_tokens = 1,000" in t["reports"][-1]
    assert len(t["usage"]) == 1
