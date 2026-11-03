import json

from agent_board import drivers
from agent_board.drivers import RunState


def feed(driver, events):
    st = RunState()
    for event in events:
        driver.feed(event if isinstance(event, str) else json.dumps(event), st)
    return st


def test_agy_tool_step_and_result():
    d = drivers.make("agy", {"driver": "agy"})
    st = feed(d, [
        {"step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": "run_command",
                         "tool_info": {"parameters": {"CommandLine": "pytest -q"}}}},
    ])
    assert st.tool_running and st.step == "running run_command pytest -q"
    st2 = feed(d, [{"event": "result", "result": {"response": "WORKER REPORT T001", "usage": {"total_tokens": 10, "x": "y"}}}])
    assert st2.response == "WORKER REPORT T001" and st2.usage == {"total_tokens": 10}


def test_claude_stream():
    d = drivers.make("claude", {"driver": "claude"})
    st = RunState()
    d.feed(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": "uv run pytest -q"}}]}}), st)
    assert st.tool_running and st.step == "running Bash uv run pytest -q"
    d.feed(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result"}]}}), st)
    assert not st.tool_running and st.step.startswith("done Bash")
    d.feed(json.dumps({"type": "result", "subtype": "success", "result": "WORKER REPORT T002\nok",
                       "usage": {"input_tokens": 5, "output_tokens": 3, "cache_read_input_tokens": 100}}), st)
    assert st.response.startswith("WORKER REPORT") and st.usage["total_tokens"] == 108


def test_codex_stream():
    d = drivers.make("codex", {"driver": "codex"})
    st = feed(d, [
        {"type": "item.started", "item": {"type": "command_execution", "command": "pytest -q"}},
    ])
    assert st.tool_running
    for e in [{"type": "item.completed", "item": {"type": "command_execution", "command": "pytest -q"}},
              {"type": "item.completed", "item": {"type": "agent_message", "text": "WORKER REPORT T003"}},
              {"type": "turn.completed", "usage": {"input_tokens": 7, "cached_input_tokens": 2, "output_tokens": 1}}]:
        d.feed(json.dumps(e), st)
    assert not st.tool_running and st.response == "WORKER REPORT T003" and st.usage["total_tokens"] == 8
    cmd = d.build(["codex"], "gpt-x", 45, None)
    assert cmd[-1] == "-" and cmd[cmd.index("-m") + 1] == "gpt-x"


def test_gemini_stream_keeps_text_after_last_tool():
    d = drivers.make("gemini", {"driver": "gemini"})
    st = feed(d, [
        {"type": "message", "role": "assistant", "content": "Let me look", "delta": True},
        {"type": "tool_use", "tool_name": "run_shell_command", "parameters": {"command": "ls"}},
        {"type": "tool_result", "status": "success"},
        {"type": "message", "role": "assistant", "content": "WORKER REPORT ", "delta": True},
        {"type": "message", "role": "assistant", "content": "T004", "delta": True},
        {"type": "result", "status": "success", "stats": {"total_tokens": 42}},
    ])
    assert st.response == "WORKER REPORT T004" and st.usage == {"total_tokens": 42}


def test_generic_brief_file_and_model():
    d = drivers.make("x", {"driver": "generic", "command": ["tool", "--msg", "{brief_file}"],
                           "model_args": ["--model", "{model}"]})
    assert not d.reads_stdin()
    assert d.build(d.executable(), "m1", 45, "b.md") == ["tool", "--msg", "b.md", "--model", "m1"]
    st = feed(d, ["working...", "WORKER REPORT T005", "Notes: none"])
    assert st.response.endswith("Notes: none")


def test_model_alias():
    conf = {"models": {"small": "haiku", "default": "sonnet"}}
    assert drivers.resolve_model(conf, "small") == "haiku"
    assert drivers.resolve_model(conf, None) == "sonnet"
    assert drivers.resolve_model(conf, "opus") == "opus"
    assert drivers.resolve_model({}, None) is None


def test_drivers_record_shell_commands():
    st = feed(drivers.make("claude", {"driver": "claude"}), [
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash",
                                                       "input": {"command": "git checkout -- x"}}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read",
                                                       "input": {"file_path": "a.py"}}]}},
    ])
    assert st.commands == ["git checkout -- x"]
    active = {"step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": "run_command",
                              "tool_info": {"parameters": {"CommandLine": "rm a.txt"}}}}
    assert feed(drivers.make("agy", {"driver": "agy"}), [active, active]).commands == ["rm a.txt"]
