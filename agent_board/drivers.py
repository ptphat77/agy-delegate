"""Worker drivers: how to start each agent CLI headless and read what it prints.

A driver builds the command line for one task and reads the agent's stdout line by line,
keeping a RunState current: the step the agent is on (shown by `status`, and used to spot
a hung command), its final message (the report) and its token usage. Supporting another
agent CLI means adding a driver class here and registering it in DRIVERS.

Drivers for CLIs that print one JSON event per line parse those events. `generic` runs any
command and treats its stdout as plain text.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RunState:
    step: str = "starting"
    tool_running: bool = False  # True while the agent waits on a tool (a shell command, usually)
    response: str = ""          # the agent's final message
    usage: dict = field(default_factory=dict)
    error: str = ""
    tail: list[str] = field(default_factory=list)  # last plain-text lines, for drivers without events
    commands: list[str] = field(default_factory=list)  # shell commands the agent ran, in order
    over_budget: str = ""       # set by the dispatcher when it killed the run for `board.max_tokens`

    def ran(self, params: dict | None) -> None:
        """Record the shell command of a tool call, if it has one (checked for destructive commands)."""
        command = (params or {}).get("command") or (params or {}).get("CommandLine")
        if isinstance(command, list):
            command = " ".join(map(str, command))
        if isinstance(command, str) and command.strip() and (not self.commands or self.commands[-1] != command):
            self.commands.append(command)


def ints(data: dict | None) -> dict:
    return {key: value for key, value in (data or {}).items() if isinstance(value, int)}


def short(name: str, params: dict | None) -> str:
    params = params or {}
    for key in ("command", "CommandLine", "file_path", "absolute_path", "AbsolutePath", "path", "pattern", "Query", "url"):
        if params.get(key):
            return f"{name} {params[key]}".strip()[:200]
    return name


class Driver:
    name = ""
    executables: tuple[str, ...] = ()
    install_hint = ""
    quota_markers: tuple[str, ...] = ("429", "quota", "rate limit", "usage limit")
    model_args: tuple[str, ...] = ("--model", "{model}")

    def __init__(self, conf: dict):
        self.conf = conf

    # -- launching

    def executable(self) -> list[str] | None:
        """The configured `command`, else the first known executable found on PATH."""
        command = self.conf.get("command")
        if command:
            return shlex.split(command) if isinstance(command, str) else list(command)
        for exe in self.executables:
            found = shutil.which(exe)
            if found:
                return [found]
        return None

    def base_args(self, timeout_min: int) -> list[str]:
        return []

    def build(self, exe: list[str], model: str | None, timeout_min: int, brief_file: Path) -> list[str]:
        cmd = [*exe, *self.base_args(timeout_min)]
        if model:
            cmd += [arg.replace("{model}", model) for arg in self.conf.get("model_args", self.model_args)]
        return cmd + list(self.conf.get("extra_args", []))

    def reads_stdin(self) -> bool:
        """Whether the brief goes on stdin (argv is length-limited on Windows)."""
        return True

    def markers(self) -> tuple[str, ...]:
        return tuple(self.conf.get("quota_markers", self.quota_markers))

    # -- reading

    def feed(self, line: str, st: RunState) -> None:
        try:
            event = json.loads(line)
        except ValueError:
            st.tail = (st.tail + [line])[-50:]
            return
        if isinstance(event, dict):
            self.event(event, st)

    def event(self, event: dict, st: RunState) -> None:
        raise NotImplementedError


class Agy(Driver):
    """Antigravity CLI: `agy --output-format stream-json`, brief on stdin."""

    name = "agy"
    executables = ("agy",)
    install_hint = "irm https://antigravity.google/cli/install.ps1 | iex"
    quota_markers = ("429", "RESOURCE_EXHAUSTED", "quota")

    def executable(self) -> list[str] | None:
        found = super().executable()
        default = Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"  # installer's location
        return found or ([str(default)] if default.exists() else None)

    def base_args(self, timeout_min: int) -> list[str]:
        return ["--output-format", "stream-json", "--dangerously-skip-permissions",
                "--print-timeout", f"{timeout_min}m"]

    def event(self, event: dict, st: RunState) -> None:
        if event.get("event") == "result":
            result = event.get("result") or {}
            st.response = result.get("response") or ""
            st.usage = ints(result.get("usage"))
            if result.get("error"):
                st.error = json.dumps(result["error"])
        step = event.get("step_update") or {}
        if step.get("step_type") == "tool":
            st.tool_running = step.get("state") == "ACTIVE"
            params = (step.get("tool_info") or {}).get("parameters")
            if st.tool_running:
                st.ran(params)
            st.step = ("running " if st.tool_running else "done ") + short(step.get("tool_name") or "tool", params)
        elif step:
            st.tool_running, st.step = False, step.get("step_type") or "working"


class Claude(Driver):
    """Claude Code: `claude -p --output-format stream-json --verbose`, brief on stdin."""

    name = "claude"
    executables = ("claude",)
    install_hint = "npm install -g @anthropic-ai/claude-code"
    quota_markers = ("usage limit", "rate_limit_error", "429", "credit balance is too low")

    def base_args(self, timeout_min: int) -> list[str]:
        return ["-p", "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions"]

    def event(self, event: dict, st: RunState) -> None:
        kind = event.get("type")
        if kind == "assistant":
            for block in (event.get("message") or {}).get("content") or []:
                if block.get("type") == "tool_use":
                    st.tool_running, st.step = True, "running " + short(block.get("name") or "tool", block.get("input"))
                    st.ran(block.get("input"))
                elif block.get("type") == "text":
                    st.tool_running, st.step = False, "writing"
        elif kind == "user":
            st.tool_running, st.step = False, st.step.replace("running ", "done ", 1)
        elif kind == "result":
            st.response = event.get("result") or ""
            usage = ints(event.get("usage"))
            usage["total_tokens"] = sum(usage.get(k, 0) for k in (
                "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            st.usage = usage
            if event.get("is_error"):
                st.error = st.response or event.get("subtype") or "error"


class Codex(Driver):
    """OpenAI Codex CLI: `codex exec --json -`, brief on stdin."""

    name = "codex"
    executables = ("codex",)
    install_hint = "npm install -g @openai/codex"
    quota_markers = ("usage limit", "rate limit", "429", "quota")
    model_args = ("-m", "{model}")

    def base_args(self, timeout_min: int) -> list[str]:
        return ["exec", "--json", "--dangerously-bypass-approvals-and-sandbox"]

    def build(self, exe: list[str], model: str | None, timeout_min: int, brief_file: Path) -> list[str]:
        return [*super().build(exe, model, timeout_min, brief_file), "-"]  # "-": read the prompt from stdin

    def event(self, event: dict, st: RunState) -> None:
        kind = event.get("type", "")
        item = event.get("item") or {}
        if kind == "item.started" and item.get("type") == "command_execution":
            st.tool_running, st.step = True, "running " + short("shell", {"command": item.get("command")})
            st.ran({"command": item.get("command")})
        elif kind == "item.completed":
            if item.get("type") == "agent_message":
                st.response = item.get("text") or ""
            if item.get("type") == "command_execution":
                st.tool_running, st.step = False, st.step.replace("running ", "done ", 1)
            elif not st.tool_running:
                st.step = item.get("type") or "working"
        elif kind == "turn.completed":
            usage = ints(event.get("usage"))
            for key, value in usage.items():
                st.usage[key] = st.usage.get(key, 0) + value
            st.usage["total_tokens"] = st.usage.get("input_tokens", 0) + st.usage.get("output_tokens", 0)
        elif kind in ("turn.failed", "error"):
            st.error = json.dumps(event.get("error") or event.get("message") or event)


class Gemini(Driver):
    """Gemini CLI: `gemini --output-format stream-json --yolo`, brief on stdin."""

    name = "gemini"
    executables = ("gemini",)
    install_hint = "npm install -g @google/gemini-cli"
    quota_markers = ("429", "RESOURCE_EXHAUSTED", "quota")
    model_args = ("-m", "{model}")

    def base_args(self, timeout_min: int) -> list[str]:
        return ["--output-format", "stream-json", "--yolo"]

    def event(self, event: dict, st: RunState) -> None:
        kind = event.get("type")
        if kind == "message" and event.get("role") == "assistant":
            # Assistant text streams in deltas; the text after the last tool call is the final message.
            st.response = (st.response if event.get("delta") else "") + (event.get("content") or "")
            st.step = "writing"
        elif kind == "tool_use":
            st.response = ""
            st.tool_running, st.step = True, "running " + short(event.get("tool_name") or "tool", event.get("parameters"))
            st.ran(event.get("parameters"))
        elif kind == "tool_result":
            st.tool_running, st.step = False, st.step.replace("running ", "done ", 1)
        elif kind == "result":
            stats = event.get("stats") or {}
            st.usage = ints(stats)
            if event.get("status") not in (None, "success"):
                st.error = json.dumps(event.get("error") or event)
        elif kind == "error":
            st.error = json.dumps(event)


class Generic(Driver):
    """Any command. `{brief_file}` in the command passes the brief as a file, otherwise it goes on stdin.

    stdout is plain text: every line counts as activity and the last lines are the final message.
    The board cannot tell when the agent runs a shell command, so a hang kills the whole worker.
    """

    name = "generic"
    install_hint = "set `command` for this worker in .delegate/config.toml"
    model_args = ()

    def build(self, exe: list[str], model: str | None, timeout_min: int, brief_file: Path) -> list[str]:
        cmd = [arg.replace("{brief_file}", str(brief_file)) for arg in exe]
        if model:
            cmd += [arg.replace("{model}", model) for arg in self.conf.get("model_args", self.model_args)]
        return cmd + list(self.conf.get("extra_args", []))

    def reads_stdin(self) -> bool:
        return not any("{brief_file}" in arg for arg in self.executable() or [])

    def feed(self, line: str, st: RunState) -> None:
        st.step = "output"
        st.tail = (st.tail + [line])[-400:]
        st.response = "\n".join(st.tail)


DRIVERS: dict[str, type[Driver]] = {d.name: d for d in (Agy, Claude, Codex, Gemini, Generic)}


def make(worker: str, conf: dict) -> Driver:
    name = conf.get("driver", worker)
    if name not in DRIVERS:
        raise SystemExit(f"Worker '{worker}': unknown driver '{name}' (known: {', '.join(DRIVERS)})")
    return DRIVERS[name](conf)


def resolve_model(conf: dict, model: str | None) -> str | None:
    """A model alias from the worker's `models` table (small/default/heavy...), or the model as given."""
    models = conf.get("models") or {}
    if model is None:
        return models.get("default")
    return models.get(model, model)
