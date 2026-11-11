"""`board init` layouts: native (one full skill per agent) and shared (one skill + thin pointers)."""

import subprocess
import sys
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
ROUTER = """# Router
| Khi người dùng muốn | Đọc và làm theo |
|---|---|
| commit | `.agents/skills/git-commit/SKILL.md` |
| viết test | `.agents/skills/write-test/SKILL.md` |

## 2. Kỷ luật
"""


def init(root, *extra):
    result = subprocess.run([sys.executable, str(KIT / "board.py"), "init", str(root), "--lead", "claude",
                             "--lead", "antigravity", "--worker", "agy", *extra],
                            capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def make(root, router=True):
    # a path with non-ASCII characters and spaces, like the real projects
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    if router:
        (root / ".agents" / "rules").mkdir(parents=True)
        (root / ".agents" / "rules" / "router.md").write_text(ROUTER, encoding="utf-8")
    return root


def test_shared_layout_one_skill_and_thin_pointers(tmp_path):
    root = make(tmp_path / "Phần mềm" / "proj")
    init(root)
    shared = (root / ".agents/skills/delegate/SKILL.md").read_text(encoding="utf-8")
    assert "## If you are Claude Code" in shared and "## If you are Antigravity" in shared
    assert "{{" not in shared
    claude = (root / ".claude/skills/delegate/SKILL.md").read_text(encoding="utf-8")
    assert ".agents/skills/delegate/SKILL.md" in claude and "$ARGUMENTS" in claude
    assert "board dispatch" not in claude            # no procedure duplicated in the pointer
    wf = (root / ".agents/workflows/delegate.md").read_text(encoding="utf-8")
    assert ".agents/skills/delegate/SKILL.md" in wf and "board dispatch" not in wf
    assert (root / ".agents/workflows/worker.md").is_file()
    assert not (root / "AGENTS.md").exists()


def test_shared_layout_adds_router_row_once(tmp_path):
    root = make(tmp_path / "proj")
    init(root)
    init(root)
    router = (root / ".agents/rules/router.md").read_text(encoding="utf-8")
    assert router.count(".agents/skills/delegate/SKILL.md") == 1
    rows = [line for line in router.splitlines() if line.startswith("|")]
    assert rows[-1].endswith("`.agents/skills/delegate/SKILL.md` |")   # appended to the Skill table


def test_claude_hook_still_set(tmp_path):
    root = make(tmp_path / "proj")
    init(root)
    assert "check-edit" in (root / ".claude/settings.json").read_text(encoding="utf-8")


def test_native_layout_when_no_router(tmp_path):
    root = make(tmp_path / "proj", router=False)
    init(root)
    assert (root / ".claude/skills/delegate/SKILL.md").is_file()
    assert "board dispatch" in (root / ".claude/skills/delegate/SKILL.md").read_text(encoding="utf-8")
    assert not (root / ".agents/skills/delegate").exists()


def test_layout_native_forced(tmp_path):
    root = make(tmp_path / "proj")
    init(root, "--layout", "native")
    assert not (root / ".agents/skills/delegate").exists()
    assert (root / ".agents/workflows/delegate.md").is_file()
