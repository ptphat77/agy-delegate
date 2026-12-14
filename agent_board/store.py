"""Task files, working-tree snapshots, and the brief a worker receives."""

from __future__ import annotations

import json
import os
import posixpath
import re
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from .project import KIT_DIR, Project

PENDING, IN_PROGRESS, SUBMITTED = "pending", "in_progress", "submitted"
CHANGES_REQUESTED, ACCEPTED, WORKER_FAILED, REVERTED = "changes_requested", "accepted", "worker_failed", "reverted"
NEEDS_ANSWER = "needs_answer"  # the worker stopped with a question for the lead
DAMAGE_CHECKED = (SUBMITTED, ACCEPTED, NEEDS_ANSWER)  # finished tasks whose files later tasks must not touch
ORPHANED = "orphaned"  # in_progress, but its dispatcher died (lease expired); the next dispatch resumes it
CLAIMABLE = (CHANGES_REQUESTED, PENDING)  # fixes are picked up before new work
OPEN = (PENDING, IN_PROGRESS, CHANGES_REQUESTED)
LOCKING = (IN_PROGRESS, NEEDS_ANSWER, ORPHANED)  # tasks whose scope the lead must not edit
REPORT_FIELDS = ("Files", "Verify", "Behaviour changes", "Notes")

CORE_RULES = KIT_DIR / "kit" / "worker-rules.md"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def retry(action, attempts: int = 20, delay: float = 0.05):
    """Run `action`, retrying while Windows reports the file as in use by another process.

    Windows refuses to replace or delete a file that another process has open (WinError 5/32),
    so a `status` or `wait` reading a board file can briefly block the dispatcher's write.
    """
    for i in range(attempts):
        try:
            return action()
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(delay * (i + 1))


def read_json(path: Path) -> dict:
    return json.loads(retry(lambda: path.read_text(encoding="utf-8")))


# ---------------------------------------------------------------- spec sections

def section(spec: str, name: str) -> str:
    """The body of the spec's `## <name>` section ('' if missing)."""
    match = re.search(rf"^##\s+{re.escape(name)}\b[^\n]*\n(.*?)(?=^##\s|\Z)", spec, re.M | re.S)
    return match.group(1) if match else ""


def replace_sections(spec: str, update: str, names: tuple[str, ...] = ("Scope", "Verify")) -> tuple[str, list[str]]:
    """Replace (or append) the spec's `## <name>` sections with the ones present in `update`.

    Lets an answer or feedback file correct the spec it answers (a wider Scope, a Verify
    command that does not exist); returns the new spec and the names of the sections replaced.
    """
    replaced: list[str] = []
    for name in names:
        pattern = re.compile(rf"^##\s+{re.escape(name)}\b[^\n]*\n.*?(?=^##\s|\Z)", re.M | re.S)
        match = pattern.search(update)
        if not match:
            continue
        block = match.group(0).rstrip() + "\n\n"
        spec = pattern.sub(lambda _: block, spec, count=1) if pattern.search(spec) else spec.rstrip() + "\n\n" + block
        replaced.append(name)
    return spec, replaced


def section_commands(spec: str, name: str) -> list[str]:
    """The command lines in the fenced block(s) of a spec section such as `## Verify`."""
    blocks = re.findall(r"^```[^\n]*\n(.*?)^```", section(spec, name), re.M | re.S)
    lines = [line.strip() for block in blocks for line in block.splitlines()]
    return [line for line in lines if line and not line.startswith(("#", "<"))]


def scope_paths(spec: str) -> list[str]:
    """Paths the worker may modify: the backticked paths in the first bullet list of `## Scope`
    (the read-only references that follow form a separate list).

    A stray non-path token only makes the scope wider (more conservative). Empty when the spec
    names no paths; such a task never runs in parallel with another.
    """
    paths: list[str] = []
    for line in section(spec, "Scope").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.startswith(("- ", "* ")):
            if paths:
                break  # end of the first list
            continue
        for token in re.findall(r"`([^`\s]+)`", stripped):
            path = token.removeprefix("./").rstrip("/")
            if re.fullmatch(r"[\w.\-/*?\[\]]+", path) and ("/" in path or "." in path) and path not in paths:
                paths.append(path)
    return paths


def context_files(spec: str) -> list[tuple[str, int | None, int | None]]:
    """The `## Context files` list: (path, first line, last line) per backticked `path` or
    `path:L10-L40` (also `path:10-40`, `path:L7`); lines are None for the whole file."""
    items = []
    for line in section(spec, "Context files").splitlines():
        stripped = line.strip()
        if not stripped.startswith(("- ", "* ")):
            continue
        match = re.search(r"`([^`\s]+?)(?::L?(\d+)(?:-L?(\d+))?)?`", stripped)
        if match:
            start = int(match.group(2)) if match.group(2) else None
            end = int(match.group(3)) if match.group(3) else start
            items.append((match.group(1).removeprefix("./"), start, end))
    return items


def render_context(root: Path, items: list[tuple[str, int | None, int | None]],
                   max_kb: float) -> tuple[str, list[str]]:
    """The context files' current content, numbered, as brief text; and what went wrong (missing
    file, range past its end, over `max_kb` in total: the rest is cut)."""
    blocks, problems, used, limit = [], [], 0, int(max_kb * 1024)
    for path, start, end in items:
        file = root / path
        if not file.is_file():
            problems.append(f"context file `{path}` does not exist")
            continue
        lines = file.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        first, last = (start or 1), (end or len(lines))
        if start and (start < 1 or first > last or first > len(lines)):
            problems.append(f"context `{path}:L{start}-L{end}`: the file has {len(lines)} lines")
            continue
        if last > len(lines):
            problems.append(f"context `{path}:L{start}-L{end}`: the file has only {len(lines)} lines")
            last = len(lines)
        body = "\n".join(f"{n:>5}  {text}" for n, text in enumerate(lines[first - 1:last], first))
        span = f"lines {first}-{last} of {len(lines)}" if start else f"{len(lines)} lines"
        block = f"### `{path}` ({span})\n```\n{body}\n```"
        size = len(block.encode("utf-8"))
        if used + size > limit:
            problems.append(f"context files exceed board.context_max_kb = {max_kb:g} KB; `{path}` and the rest "
                            "are cut (name line ranges instead of whole files)")
            room = max(0, limit - used)
            if room > 200:
                blocks.append(block.encode("utf-8")[:room].decode("utf-8", errors="ignore")
                              + "\n```\n[cut: context size limit reached; open the file yourself if you need more]")
            break
        blocks.append(block)
        used += size
    return "\n\n".join(blocks), problems


def smoke_after(spec: str) -> list[str] | None:
    """Task ids in a `## Smoke (after: T001,T002)` header: the board runs that Smoke block once
    those tasks (and the task itself) are accepted. None for a plain `## Smoke` (the lead runs it)."""
    match = re.search(r"^##\s+Smoke\s*\(\s*after:\s*([^)]*)\)", spec, re.M | re.I)
    if not match:
        return None
    return [t.strip().upper() for t in match.group(1).split(",") if t.strip()]


def review_checklist(spec: str) -> str:
    """The `## Review` section without HTML comments ('' when absent or empty)."""
    return re.sub(r"<!--.*?-->", "", section(spec, "Review"), flags=re.S).strip()


def review_items(spec: str) -> list[str]:
    """The lead's `## Review` checklist as numbered items (1-based by position): its `- [ ]` /
    `- [x]` lines, or the whole text as the single item when it has no checkbox lines; [] when
    the spec has no checklist."""
    text = review_checklist(spec)
    if not text:
        return []
    boxes = [m.group(1).strip() for m in re.finditer(r"^\s*[-*]\s*\[[ xX]?\]\s*(.*)$", text, re.M)]
    return boxes or [text]


def parse_indexes(value: str | None, count: int, option: str) -> list[int]:
    """`"1,3"` -> [1, 3]; `"all"` -> every index 1..count. Raises SystemExit on a bad or out-of-range index."""
    if not value:
        return []
    if value == "all":
        return list(range(1, count + 1))
    out: list[int] = []
    for part in value.split(","):
        part = part.strip()
        if not part.isdigit() or not 1 <= int(part) <= count:
            raise SystemExit(f"{option}: '{part}' is not an item number (the checklist has {count}: 1-{count})")
        out.append(int(part))
    return out


def parse_report(report: str) -> dict[str, str]:
    """The fields of a `WORKER REPORT` (see kit/worker-rules.md): `Verify` holds the command
    line followed by its pasted output."""
    fields: dict[str, list[str]] = {}
    current = None
    pattern = re.compile(rf"^({'|'.join(map(re.escape, REPORT_FIELDS))}):\s*(.*)$")
    for line in report.splitlines()[1:]:
        match = pattern.match(line.strip())
        if match:
            current = match.group(1)
            fields[current] = [match.group(2).strip()]
        elif current:
            fields[current].append(line.rstrip())
    return {name: "\n".join(lines).strip() for name, lines in fields.items()}


def report_paths(files: str) -> list[str]:
    """The paths named on a report's `Files:` line ([] for "none")."""
    items = [item.strip().strip("`").removeprefix("./").rstrip("/") for item in re.split(r"[,\n]", files)]
    return [item for item in items if item and item.lower() not in ("none", "-", "n/a")]


def report_issues(fields: dict[str, str], changed_in_scope: list[str], changed: list[str]) -> list[str]:
    """What is missing or does not match the diff in a parsed report. `changed_in_scope` are the
    files the task changed in its scope, `changed` every file changed while it ran."""
    issues = [f"report has no '{name}:' line" for name in REPORT_FIELDS if name not in fields]
    if "Verify" in fields and len(fields["Verify"].splitlines()) < 2:
        issues.append("report has no Verify output under the command")
    if "Files" in fields:
        reported = report_paths(fields["Files"])
        covers = lambda path: any(path == r or path.startswith(r + "/") for r in reported)
        if missing := [path for path in changed_in_scope if not covers(path)]:
            issues.append(f"changed but not in 'Files:': {', '.join(missing)}")
        if extra := [r for r in reported if not any(c == r or c.startswith(r + "/") for c in changed)]:
            issues.append(f"in 'Files:' but unchanged: {', '.join(extra)}")
    return issues


def _literal_prefix(path: str) -> str:
    """The part of a path before any glob character."""
    return re.split(r"[*?\[]", path, maxsplit=1)[0].rstrip("/")


def scopes_overlap(a: list[str], b: list[str]) -> bool:
    """True if a path of one scope equals or contains a path of the other. An unknown scope overlaps all."""
    if not a or not b:
        return True
    for x in map(_literal_prefix, a):
        for y in map(_literal_prefix, b):
            if not x or not y or x == y or y.startswith(x + "/") or x.startswith(y + "/"):
                return True
    return False


def scope_pathspec(paths: list[str]) -> list[str]:
    return [f":(glob){p}" if any(c in p for c in "*?[") else p for p in paths]


def glob_match(path: str, pattern: str) -> bool:
    """gitignore-style match: a pattern without '/' matches the file name in any directory,
    `dir/**` everything below dir (at any depth), `**/` any number of directories."""
    pattern = pattern.strip().removeprefix("./")
    if not pattern:
        return False
    if "/" not in pattern:
        target = path.rsplit("/", 1)[-1]
    else:
        target = path
        if pattern.endswith("/**"):
            pattern = pattern[:-3] + "/**/*"
        if not pattern.startswith(("**/", "/")):
            pattern = "**/" + pattern  # `tests/**` matches a tests/ folder at any depth
        pattern = pattern.lstrip("/")
    return re.fullmatch(_glob_regex(pattern), target) is not None


def in_scope(path: str, scope: list[str]) -> bool:
    """True if a file lies inside one of the scope paths (a scope path may be a glob)."""
    for s in scope:
        prefix = _literal_prefix(s)
        if s != prefix and re.fullmatch(_glob_regex(s) + "(?:/.*)?", path):
            return True
        if prefix and s == prefix and (path == prefix or path.startswith(prefix + "/")):
            return True
    return False


def _glob_regex(pattern: str) -> str:
    """Regex for a glob: `*` and `?` stay in one directory, `**` crosses them."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return out


_SEGMENTS = re.compile(r"\s*(?:&&|\|\||;|\||\r?\n)\s*")
_TOKENS = re.compile(r'"[^"]*"|\'[^\']*\'|\S+')
_SEPARATORS = ("&&", "||", ";", "|", "\r\n", "\n")


GIT_DESTRUCTIVE = {"checkout", "restore", "reset", "stash", "clean", "rm", "switch"}
DELETERS = {"rm", "del", "erase", "rd", "rmdir", "remove-item", "ri", "unlink", "rimraf",
            "mv", "move", "move-item", "mi"}
MOVERS = {"mv", "move", "move-item", "mi"}


def _repo_path(root: Path, cwd: str, arg: str) -> str | None:
    """`arg` as a path relative to the repo root ('.' for the root), or None when it points
    outside the repo or cannot be resolved statically (variables, ~)."""
    arg = arg.replace("\\", "/")
    if not arg or arg[0] in "$~%":
        return None
    if re.match(r"^[A-Za-z]:/", arg) or arg.startswith("/"):
        try:
            rel = Path(arg).resolve().relative_to(root.resolve()).as_posix()
        except (ValueError, OSError):
            return None
    else:
        rel = posixpath.normpath(posixpath.join(cwd or ".", arg))
    if rel == ".." or rel.startswith("../"):
        return None
    return rel


def split_segments(command: str, escape: str = "") -> list[str]:
    """Split a shell command line into its simple commands on `&&`, `||`, `;`, `|` and newlines,
    but not inside single or double quotes: `Select-String -Pattern "a|move"` is ONE command.
    Splitting inside the quotes made the quoted word look like a command of its own and flagged a
    read-only command as destructive.

    `escape` is the escape character of the shell the line is written for: "\\" (bash: `\\"` does not
    close a double-quoted string and outside quotes `\\` takes the next character literally), "`"
    (PowerShell, the same with a backtick), or "" for none. Single quotes never process escapes.
    The shell is unknown, so callers try each and merge what they find.

    A quote still open at the end means the line is not valid shell as written: fall back to the
    naive split, so that nothing after a stray quote can hide a destructive command."""
    segments: list[str] = []
    start, quote, i = 0, "", 0
    while i < len(command):
        ch = command[i]
        if escape and ch == escape and quote != "'" and i + 1 < len(command):
            i += 2  # the next character is literal (it cannot close a quote or separate commands)
        elif quote:
            if ch == quote:
                quote = ""
            i += 1
        elif ch in "\"'":
            quote = ch
            i += 1
        else:
            sep = next((s for s in _SEPARATORS if command.startswith(s, i)), None)
            if sep is None:
                i += 1
            else:
                segments.append(command[start:i].strip())
                i += len(sep)
                start = i
    if quote:
        return _SEGMENTS.split(command)
    segments.append(command[start:].strip())
    return segments


def _substitutions(text: str, backticks: bool) -> list[str]:
    """Commands run by command substitution inside `text`: the inside of each `$( ... )` (nested ones
    included, in quotes or not) and, when `backticks`, of each pair of backticks (bash)."""
    found: list[str] = []
    i = 0
    while (i := text.find("$(", i)) != -1:
        depth, j = 1, i + 2
        while j < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[j], 0)
            j += 1
        found.append(text[i + 2:j - 1] if depth == 0 else text[i + 2:])
        i += 2
    if backticks:
        found += re.findall(r"`([^`]+)`", text)
    return found


_POSIX_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "ash"}
_POWERSHELLS = {"pwsh", "powershell"}


def _unquote(word: str) -> str:
    """`word` without ONE pair of enclosing quotes (so `"bash -c 'x'"` keeps the inner quotes)."""
    return word[1:-1] if len(word) >= 2 and word[0] == word[-1] and word[0] in "\"'" else word


def _split_commas(token: str) -> list[str]:
    """`token` split on commas outside quotes (PowerShell array arguments: `'a','b'`, `a,b`); a comma
    inside quotes (a legal bash filename) stays. Empty parts are dropped."""
    parts, cur, quote = [], "", ""
    for ch in token:
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == ",":
            parts.append(cur)
            cur = ""
            continue
        cur += ch
    return [p for p in [*parts, cur] if p]


def _inner_script(head: str, words: list[str]) -> str | None:
    """The script a shell wrapper runs (`bash -lc 'a && b'`, `powershell -Command "..."`, `cmd /c ...`,
    `eval ...`), which is a command line of its own, or None."""
    if head in _POSIX_SHELLS:
        for i, word in enumerate(words[1:], 1):
            if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", word) and i + 1 < len(words):
                return words[i + 1]
    elif head in _POWERSHELLS:
        for i, word in enumerate(words[1:], 1):
            if word.lower() in ("-command", "-c", "-cmd"):
                return " ".join(words[i + 1:])
    elif head == "cmd":
        for i, word in enumerate(words[1:], 1):
            if word.lower() in ("/c", "/k", "/r"):
                return " ".join(words[i + 1:])
    elif head == "eval":
        return " ".join(words[1:])
    return None


def _scan(command: str, shown: str, scope: list[str], root: Path, escape: str, hits: list[dict],
          cwd: str = "", depth: int = 0) -> None:
    """Add to `hits` the destructive commands in `command` (reported as `shown`): the ones on its
    command line, in command substitutions and in the script of a shell wrapper, recursively."""
    if depth > 4:
        return
    for segment in split_segments(command, escape):
        for inner in _substitutions(segment, backticks=escape == "\\"):
            _scan(inner, shown, scope, root, escape, hits, cwd, depth + 1)
        raw = _TOKENS.findall(segment)
        words = [_unquote(w) for w in raw]
        while words and words[0] in ("&", "sudo", "command", "exec"):
            words = words[1:]
        if not words:
            continue
        head = words[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
        if script := _inner_script(head, words):
            _scan(script, shown, scope, root, escape, hits, cwd, depth + 1)
            continue
        if head in ("cd", "set-location", "sl", "pushd", "chdir") and len(words) > 1:
            cwd = _repo_path(root, cwd, words[-1]) or cwd
            continue
        if head == "git":
            rest, git_cwd = words[1:], cwd
            while len(rest) > 1 and rest[0] in ("-C", "-c"):
                if rest[0] == "-C":
                    git_cwd = _repo_path(root, cwd, rest[1]) or cwd
                rest = rest[2:]
            sub = rest[0] if rest else ""
            if sub not in GIT_DESTRUCTIVE or (sub == "stash" and rest[1:2] in (["list"], ["show"])):
                continue
            args = rest[rest.index("--") + 1:] if "--" in rest else [a for a in rest[1:] if not a.startswith("-")]
            paths = [p for p in (_repo_path(root, git_cwd, a) for a in args) if p]
            hits.append({"command": shown, "reason": f"git {sub}", "paths": paths or ["."]})
            continue
        if head in DELETERS and scope:
            args = [a for a in words[1:] if not a.startswith("-")]
            tail = raw[len(raw) - len(words) + 1:]
            if any("," in w for w in tail):  # PowerShell comma lists: `Remove-Item 'a','b'`
                args = [_unquote(p) for w in tail for p in _split_commas(w) if not _unquote(p).startswith("-")]
            if head in MOVERS and len(args) > 1:
                args = args[:-1]  # the destination
            paths = [p for p in (_repo_path(root, cwd, a) for a in args) if p]
            outside = [p for p in paths if p == "." or not in_scope(_literal_prefix(p) or ".", scope)]
            if outside:
                verb = "moves" if head in MOVERS else "deletes"
                hits.append({"command": shown, "reason": f"{verb} files outside the scope", "paths": outside})


def destructive_commands(commands: list[str], scope: list[str], root: Path) -> list[dict]:
    """Commands that can destroy work in a shared working tree: git checkout / restore / reset /
    stash / clean / rm / switch (banned for workers whatever their arguments), and deleting or
    moving files outside the task's scope (rm, del, Remove-Item, mv...). Heuristic, from the
    command text: `cd` inside the command is followed, paths outside the repo are ignored, quoted
    text is not split on separators, and commands hidden in a shell wrapper (`bash -lc '...'`,
    `powershell -Command ...`, `cmd /c ...`, `eval`) or in `$( ... )` are looked at too. The shell a
    line is for is unknown, so it is read with each escape convention (bash `\\`, PowerShell backtick,
    none) and the hits merged. Commands inside other interpreters' strings (`python -c`) are not seen.
    Returns [{command, reason, paths}], paths relative to the repo root ('.' = whole tree)."""
    hits: list[dict] = []
    for command in commands:
        found: list[dict] = []
        for escape in ("\\", "`", ""):
            _scan(command, command, scope, root, escape, found)
        for hit in found:
            if hit not in hits:
                hits.append(hit)
    return hits


def set_flags(task: dict, kind: str, flags: list[dict]) -> bool:
    """Replace the task's flags of one kind; returns False when nothing changed."""
    key = lambda fs: [(f.get("severity"), f.get("message"), f.get("files")) for f in fs]
    old = [f for f in task.get("flags", []) if f["kind"] == kind]
    if key(old) == key(flags):
        return False
    task["flags"] = ([f for f in task.get("flags", []) if f["kind"] != kind]
                     + [{"kind": kind, "at": now(), **f} for f in flags])
    return True


def flag(severity: str, message: str, files: list[str] | None = None, **extra) -> dict:
    """A flag shown by `list` / `show`; severity is `danger` (lost or destroyed work) or `warn`."""
    return {"severity": severity, "message": message, "files": files or [], **extra}


def check_damage(store: "Store", current: str | None = None, skip: set[str] | frozenset = frozenset()) -> dict[str, list[str]]:
    """Flag finished tasks whose scope files changed after they finished.

    A submitted / accepted / needs_answer task owns the state of its scope files at that moment
    (`result_tree`, or `accepted_tree` once accepted). A later difference is legitimate only when
    it lies in the scope of a task claimed afterwards (follow-up work, e.g. `--after`). Anything
    else gets a `damaged` flag naming the files and the tasks that ran meanwhile (first the ones
    whose own diff touched the file). Returns {task id: damaged files}. Flags are recomputed each
    time, so a file restored to its state clears the flag. Tasks without a scope are not checked.
    """
    tasks = store.all()
    current = current or store.snapshot()
    touched_cache: dict[str, set[str]] = {}

    def touched(x: dict) -> set[str]:
        if x["id"] not in touched_cache:
            base, result = x.get("base_tree"), x.get("result_tree")
            touched_cache[x["id"]] = set(store.changed_files(base, result)) if base and result else set()
        return touched_cache[x["id"]]

    found: dict[str, list[str]] = {}
    for t in tasks:
        if t["id"] in skip or t["status"] not in DAMAGE_CHECKED or not t.get("result_tree"):
            continue
        scope = scope_paths(t["spec"])
        if not scope:
            continue
        accepted = t["status"] == ACCEPTED and t.get("accepted_tree")
        since = t["accepted_tree"] if accepted else t["result_tree"]
        mark = (t.get("accepted_at") if accepted else t.get("submitted_at")) or t.get("updated", "")
        others = [x for x in tasks if x["id"] != t["id"]]
        later = [x for x in others if (x.get("claimed") or "") >= mark and scope_paths(x["spec"])]
        hits = [(s, p) for s, p in store.changes(since, current, scope_pathspec(scope))
                if not any(in_scope(p, scope_paths(x["spec"])) for x in later)]
        flags = []
        if hits:
            files = [p for _, p in hits]
            ran = [x for x in others if x["status"] == IN_PROGRESS or (x.get("claimed") or "") >= mark
                   or (x.get("submitted_at") or "") >= mark]
            strong = [x["id"] for x in ran if touched(x) & set(files)]
            strong += [x["id"] for x in others if x["id"] not in strong and any(
                t["id"] in h.get("affects", []) for h in x.get("destructive", []))]
            weak = [x["id"] for x in ran if x["id"] not in strong]
            suspects = strong or weak
            detail = ", ".join(p + (" (deleted)" if s == "D" else "") for s, p in hits)
            during = f"during {', '.join(suspects)}" if suspects else "by the lead or an unknown process"
            # the files a worker task's own diff touched: the only ones that are provably its doing (the
            # lead may have edited the others meanwhile), so the only ones `auto_restore_victims` puts back
            culprit_files = [p for p in files if any(p in touched(x) for x in ran if x["id"] in strong)]
            flags.append(flag("danger" if any(s == "D" for s, _ in hits) else "warn",
                              f"files changed after {'accept' if accepted else 'submit'}, {during}: {detail}",
                              files, suspects=suspects, culprits=strong, culprit_files=culprit_files))
            found[t["id"]] = files
        if set_flags(dict(t), "damaged", flags):
            store.update(t["id"], lambda fresh, flags=flags: set_flags(fresh, "damaged", flags))
    return found


class Store:
    def __init__(self, project: Project):
        self.project = project
        self.dir = project.board_dir

    # -- git

    def git(self, *args: str, env: dict[str, str] | None = None) -> str:
        result = subprocess.run(
            ["git", "-C", str(self.project.root), "-c", "core.safecrlf=false", "-c", "core.quotepath=false", *args],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
            env=env, check=True,
        )
        return result.stdout

    def snapshot(self) -> str:
        """Write the working tree (tracked + untracked, honouring .gitignore) to a git tree object.

        Uses a temporary index so the user's real index is never touched.
        """
        fd, index = tempfile.mkstemp(prefix="board-index-")
        os.close(fd)
        os.unlink(index)
        env = {**os.environ, "GIT_INDEX_FILE": index}
        try:
            try:
                self.git("read-tree", "HEAD", env=env)
            except subprocess.CalledProcessError:  # no commit yet
                self.git("read-tree", "--empty", env=env)
            self.git("add", "-A", env=env)
            return self.git("write-tree", env=env).strip()
        finally:
            Path(index).unlink(missing_ok=True)

    def overlay_tree(self, base: str, source: str, paths: list[str]) -> str:
        """A tree equal to `base` except that `paths` (literal file paths) take their state from
        `source`: content and mode when `source` has the file, removed when it does not."""
        fd, index = tempfile.mkstemp(prefix="board-index-")
        os.close(fd)
        os.unlink(index)
        env = {**os.environ, "GIT_INDEX_FILE": index}
        try:
            self.git("read-tree", base, env=env)
            for path in paths:
                # drop whatever `base` has at or under the path (a file there, or a directory when the file
                # was replaced by one), then add what `source` has: a file, several when it became a directory,
                # or nothing when it is gone. Doing both avoids file/directory conflicts in the index.
                present = self.git("ls-files", "-z", "--", f":(literal){path}", env=env).split("\0")
                for name in filter(None, present):
                    self.git("update-index", "--force-remove", "--", name, env=env)
                for entry in filter(None, self.git("ls-tree", "-r", "-z", source, "--", path).split("\0")):
                    meta, _, name = entry.partition("\t")
                    mode, _, sha = meta.split(" ", 2)
                    self.git("update-index", "--add", "--cacheinfo", f"{mode},{sha},{name}", env=env)
            return self.git("write-tree", env=env).strip()
        finally:
            Path(index).unlink(missing_ok=True)

    def restore_task_files(self, task: dict, pathspec: list[str], overwrite: bool = False) -> tuple[str, str]:
        """Re-apply a finished task's saved changes to `pathspec` in the working tree.

        The patch from the task's base to its result (or accepted state) is applied only when it
        applies cleanly; `overwrite` instead writes those files exactly as the task left them.
        Returns ("restored" | "nothing" | "conflict", git's message for a conflict)."""
        target = (task.get("accepted_tree") if task["status"] == ACCEPTED else None) or task["result_tree"]
        source = self.snapshot() if overwrite else (task.get("first_base_tree") or task["base_tree"])
        patch = self.dir / f"{task['id']}.restore.patch"
        self.git("diff", "--binary", f"--output={patch}", source, target, "--", *pathspec)
        try:
            if not patch.stat().st_size:
                return "nothing", ""
            try:
                self.git("apply", "--check", str(patch))
            except subprocess.CalledProcessError as exc:
                return "conflict", exc.stderr.strip()
            self.git("apply", str(patch))
            return "restored", ""
        finally:
            patch.unlink(missing_ok=True)

    def changed_files(self, a: str, b: str, pathspec: list[str] | None = None) -> list[str]:
        return self.git("diff", "--name-only", a, b, *(["--", *pathspec] if pathspec else [])).splitlines()

    def line_changes(self, a: str, b: str, pathspec: list[str] | None = None) -> tuple[int, int]:
        """(lines added, lines deleted) between two trees; binary files count as 0."""
        out = self.git("diff", "--numstat", a, b, *(["--", *pathspec] if pathspec else []))
        added = deleted = 0
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                added, deleted = added + int(parts[0]), deleted + int(parts[1])
        return added, deleted

    def changes(self, a: str, b: str, pathspec: list[str] | None = None) -> list[tuple[str, str]]:
        """(status letter, path) of each file that differs between two trees; D = deleted in `b`."""
        out = self.git("diff", "--name-status", "-z", "--no-renames", a, b, *(["--", *pathspec] if pathspec else []))
        parts = out.split("\0")
        return [(parts[i][:1], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]

    def board_ignored(self) -> bool:
        probe = self.dir / "T000.json"
        result = subprocess.run(["git", "-C", str(self.project.root), "check-ignore", "-q", str(probe)],
                                stdin=subprocess.DEVNULL, capture_output=True)
        return result.returncode == 0

    # -- tasks

    def path(self, task_id: str) -> Path:
        return self.dir / f"{task_id}.json"

    def load(self, task_id: str) -> dict:
        path = self.path(task_id.upper())
        if not path.exists():
            raise SystemExit(f"No task {task_id}")
        return read_json(path)

    def write_json(self, path: Path, data: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")  # per process: the lead and the dispatcher both write
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            retry(lambda: tmp.replace(path))
        finally:
            tmp.unlink(missing_ok=True)

    def save(self, task: dict) -> None:
        task["updated"] = now()
        self.write_json(self.path(task["id"]), task)

    def update(self, task_id: str, change) -> dict:
        """Re-read a task, apply `change(task)` and save it unless it returns False. Keeps the
        window in which another process (lead or dispatcher) could write the same file short."""
        task = self.load(task_id)
        if change(task) is not False:
            self.save(task)
        return task

    def all(self) -> list[dict]:
        if not self.dir.exists():
            return []
        tasks = [read_json(p) for p in self.dir.glob("T[0-9][0-9][0-9].json")]
        return sorted(tasks, key=lambda t: t["id"])

    def run_stem(self, task: dict) -> Path:
        """Log file stem of the task's current worker run."""
        asked = f"-q{len(task['answers'])}" if task.get("answers") else ""
        return self.dir / f"{task['id']}-r{len(task['feedback']) + 1}{asked}-a{task['attempt']}"

    def worker_of(self, task: dict) -> str:
        return task.get("worker") or self.project.board["default_worker"]

    # -- brief

    def rules(self) -> str:
        parts = [CORE_RULES.read_text(encoding="utf-8")]
        project_rules = self.project.delegate_dir / "worker-rules.md"
        if project_rules.exists():
            parts.append(project_rules.read_text(encoding="utf-8-sig"))
        return "\n\n".join(parts)

    def brief(self, task: dict) -> str:
        """Everything the worker needs: rules, spec, and any review feedback."""
        parts = [self.rules(), "---", f"# Task id: {task['id']}", task["spec"]]
        if items := context_files(task["spec"]):
            text, _ = render_context(self.project.root, items, self.project.board.get("context_max_kb", 64))
            if text:
                parts += ["---", "# Context files (pasted from the current tree for you: do not open them again)",
                          text]
        for question, answer in zip(task.get("questions", []), task.get("answers", [])):
            parts += ["---", "# Your earlier question, and the lead's answer (follow it)", question,
                      "## Answer", answer]
        for i, feedback in enumerate(task["feedback"], 1):
            parts += ["---", f"# Review feedback, round {i} (fix this first)", feedback]
        if task.get("attempt", 1) > 1 or task.get("resumed"):
            parts += ["---", "# Note: a previous worker stopped mid-task. Its edits may already be in the "
                      "working tree; check them and finish the task."]
        if task.get("hung_commands"):
            parts += ["---", "# Commands that hung in earlier runs (killed after producing no output)",
                      "\n".join(f"- `{c}`" for c in task["hung_commands"]),
                      "Do not run these again as they are: add a timeout, narrow them, or report the problem."]
        return "\n\n".join(parts)
