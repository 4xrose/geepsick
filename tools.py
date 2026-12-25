"""Workspace tools for the geepsick code agent. Standard library only."""
from __future__ import annotations

import difflib
import fnmatch
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

# Directories that are never worth scanning for find_files / grep.
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".idea", ".vscode", ".agent", ".next", ".cache", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", "dist", "build", "coverage",
}

# Files that write_file / edit_file refuse to touch without an explicit user OK.
# Extra patterns can be added per-workspace in <workspace>/.geepsickignore (one glob per line).
DEFAULT_IGNORE = [
    ".env", ".env.*", "*.env", "*.pem", "*.key", "*.pfx", "*.p12", "id_rsa", "id_ed25519",
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "Cargo.lock", "poetry.lock",
    "Pipfile.lock", "composer.lock", "Gemfile.lock", "bun.lockb",
    ".git", "node_modules", ".venv", "venv",
]

# Commands that need explicit confirmation before running.
_DESTRUCTIVE_PATTERNS = [
    r"\brm\s+-[a-z]*[rf][a-z]*\b",
    r"\brmdir\s+/s\b",
    r"\bdel\s+.*(/s\b|/q\b)",
    r"\bremove-item\b.*(-recurse\b|-r\b)",
    r"\bformat\s+[a-z]:",
    r"\b(shutdown|restart-computer|stop-computer)\b",
    r"\bgit\s+push\b.*(--force\b|--force-with-lease\b|\s-f\b)",
    r"\bgit\s+reset\s+--hard\b",
    r"\bgit\s+clean\s+-[a-z]*f",
    r"\bdiskpart\b",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r"\breg\s+delete\b",
    r"\bclear-disk\b",
    r"\bcipher\s+/w",
]
_DESTRUCTIVE_RE = [re.compile(p, re.IGNORECASE) for p in _DESTRUCTIVE_PATTERNS]


class ToolError(Exception):
    """An error the model should read and recover from."""


def make_diff(old: str, new: str, rel: str, existed: bool = True, limit: int = 9000) -> str:
    """Unified diff between old and new text. New files show a capped preview of added lines."""
    a = old.splitlines()
    b = new.splitlines()
    if existed and a == b:
        return ""
    if not existed:
        head = ["--- /dev/null", f"+++ b/{rel}", f"@@ new file, {len(b)} line(s) @@"]
        body = ["+" + ln for ln in b[:120]]
        if len(b) > 120:
            body.append(f"... [{len(b) - 120} more line(s)]")
        text = "\n".join(head + body)
    else:
        diff = list(difflib.unified_diff(a, b, fromfile=f"a/{rel}", tofile=f"b/{rel}", lineterm="", n=3))
        if not diff:
            return ""
        text = "\n".join(diff)
    if len(text) > limit:
        text = text[:limit] + "\n... [diff truncated]"
    return text


def truncate(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    head = max(0, int(limit * 0.65))
    tail = max(0, limit - head - 80)
    omitted = len(text) - head - tail
    marker = f"\n...[{omitted} chars omitted]...\n"
    return text[:head] + marker + (text[-tail:] if tail else "")


def tool_schemas(web_search: bool = True, plan_tool: bool = False) -> list[dict[str, Any]]:
    def fn(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
            },
        }

    schemas = [
        fn(
            "read_file",
            "Read a text file in the workspace. Output is numbered by line. "
            "Use start_line/end_line for large files.",
            {
                "path": {"type": "string", "description": "File path, relative to the workspace root."},
                "start_line": {"type": "integer", "description": "First line to read (1-based, optional)."},
                "end_line": {"type": "integer", "description": "Last line to read (inclusive, optional)."},
            },
            ["path"],
        ),
        fn(
            "write_file",
            "Create or overwrite a whole file. Parent folders are created. "
            "Prefer edit_file for small changes to existing files.",
            {
                "path": {"type": "string", "description": "File path, relative to the workspace root."},
                "content": {"type": "string", "description": "Full file content to write."},
            },
            ["path", "content"],
        ),
        fn(
            "edit_file",
            "Replace an exact piece of text in a file. old_string must match the file "
            "exactly, including indentation, and should be unique unless replace_all is true.",
            {
                "path": {"type": "string", "description": "File path, relative to the workspace root."},
                "old_string": {"type": "string", "description": "Exact text to replace."},
                "new_string": {"type": "string", "description": "Replacement text."},
                "replace_all": {"type": "boolean", "description": "Replace every occurrence (default false)."},
            },
            ["path", "old_string", "new_string"],
        ),
        fn(
            "list_dir",
            "List the files and folders in a directory of the workspace.",
            {"path": {"type": "string", "description": "Directory path (default '.')."}},
            [],
        ),
        fn(
            "find_files",
            "Find files by glob pattern, e.g. '**/*.py' or 'src/**/*.ts'.",
            {"pattern": {"type": "string", "description": "Glob pattern relative to the workspace root."}},
            ["pattern"],
        ),
        fn(
            "grep",
            "Search text files with a regular expression. Returns path:line: text matches.",
            {
                "pattern": {"type": "string", "description": "Python regular expression."},
                "path": {"type": "string", "description": "File or directory to search (default '.')."},
                "include": {"type": "string", "description": "Optional filename glob filter, e.g. '*.py'."},
                "max_results": {"type": "integer", "description": "Maximum matches to return (default 50)."},
            },
            ["pattern"],
        ),
        fn(
            "run_shell",
            "Run a shell command in the workspace root and return its combined output. "
            "On Windows this runs in PowerShell. Destructive commands need the user's confirmation.",
            {
                "command": {"type": "string", "description": "Command line to execute."},
                "timeout": {"type": "integer", "description": "Timeout in seconds (optional)."},
            },
            ["command"],
        ),
        fn(
            "fetch_url",
            "Download a file from the internet into the workspace (image, font, CSS, JS, JSON, data...). "
            "Give 'path' to save the bytes there, or omit it to get a small text response back directly.",
            {
                "url": {"type": "string", "description": "http:// or https:// URL to download."},
                "path": {"type": "string", "description": "Where to save it, relative to the workspace root (optional; recommended)."},
            },
            ["url"],
        ),
    ]

    if plan_tool:
        schemas.append(
            fn(
                "write_plan",
                "Save the build plan (spec + milestones) into .geepsick/. Call this FIRST in Build mode, "
                "before writing any code. Each milestone is a small, verifiable chunk of work.",
                {
                    "title": {"type": "string", "description": "Short project title."},
                    "spec": {"type": "string", "description": "Markdown spec: goal, pages/screens, data, design direction, acceptance criteria."},
                    "milestones": {
                        "type": "array",
                        "description": "Ordered milestones (3-8 items), each small enough to finish in one focused session.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "description": "What this milestone builds."},
                                "details": {"type": "string", "description": "How / which files / key details."},
                                "acceptance": {"type": "string", "description": "Concrete checks that prove it is done."},
                            },
                            "required": ["title", "acceptance"],
                            "additionalProperties": False,
                        },
                    },
                },
                ["title", "spec", "milestones"],
            )
        )

    if web_search:
        schemas.append(
            fn(
                "web_search",
                "Search the web for current information (docs, errors, APIs). Returns top results.",
                {
                    "query": {"type": "string", "description": "Search query."},
                    "max_results": {"type": "integer", "description": "Number of results (1-10, default 5)."},
                },
                ["query"],
            )
        )
    return schemas


class Workspace:
    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        shell_timeout: int = 60,
        max_output_chars: int = 12000,
        confirm: Callable[[str], bool] | None = None,
        api_key: str | None = None,
        search_url: str | None = None,
        guard_ignore: bool = False,
        capture_diff: bool = False,
        cancel_check: Callable[[], bool] | None = None,
    ):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise ToolError(f"workspace is not a directory: {self.root}")
        self.shell_timeout = int(shell_timeout)
        self.max_output_chars = int(max_output_chars)
        self.confirm = confirm
        self.api_key = api_key
        self.search_url = search_url
        self.guard_ignore = bool(guard_ignore)
        self.capture_diff = bool(capture_diff)
        self.cancel_check = cancel_check or (lambda: False)
        self.last_diff = ""

    # ---------------------------------------------------------------- paths
    def resolve(self, path: str | None) -> Path:
        raw = (path or ".").strip()
        p = Path(raw)
        if not p.is_absolute():
            p = self.root / p
        try:
            p = p.resolve()
        except OSError as exc:
            raise ToolError(f"bad path {path!r}: {exc}")
        if p != self.root and self.root not in p.parents:
            raise ToolError(f"path escapes the workspace: {path}")
        return p

    def _rel(self, p: Path) -> str:
        try:
            return p.relative_to(self.root).as_posix() or "."
        except ValueError:
            return p.as_posix()

    def _cut(self, text: str) -> str:
        return truncate(text, self.max_output_chars)

    # ---------------------------------------------------------------- ignore guard
    def _ignore_rules(self) -> list[str]:
        rules = list(DEFAULT_IGNORE)
        f = self.root / ".geepsickignore"
        if f.is_file():
            try:
                for raw in f.read_text(encoding="utf-8", errors="replace").splitlines():
                    ln = raw.strip()
                    if ln and not ln.startswith("#"):
                        rules.append(ln.lstrip("/").replace("\\", "/"))
            except OSError:
                pass
        return rules

    def _is_ignored(self, rel: str) -> bool:
        rel = rel.replace("\\", "/")
        while rel.startswith("./"):
            rel = rel[2:]
        parts = [p for p in rel.split("/") if p]
        if not parts:
            return False
        for pat in self._ignore_rules():
            p = pat.rstrip("/")
            if not p:
                continue
            if fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(parts[-1], p) or fnmatch.fnmatch(rel.lower(), p.lower()):
                return True
            if "/" not in p and any(fnmatch.fnmatch(part, p) for part in parts[:-1]):
                return True
            if "/" in p and fnmatch.fnmatch(rel, p + "/*"):
                return True
        return False

    def _guard(self, rel: str) -> None:
        if not self.guard_ignore or not self._is_ignored(rel):
            return
        allowed = False
        if self.confirm is not None:
            try:
                allowed = bool(self.confirm(
                    f"Modify protected file: {rel} (matches .geepsickignore / default safety rules: .env, keys, lockfiles, node_modules)"
                ))
            except Exception:  # noqa: BLE001
                allowed = False
        if not allowed:
            raise ToolError(
                f"refused: {rel} is protected (.geepsickignore / default safety rules cover .env, keys, lockfiles, node_modules). "
                "Ask the user to approve the change, or edit .geepsickignore to remove the pattern."
            )

    # ---------------------------------------------------------------- tools
    def read_file(self, path: str, start_line: int | None = None, end_line: int | None = None) -> str:
        p = self.resolve(path)
        if not p.exists():
            raise ToolError(f"file not found: {path}")
        if p.is_dir():
            raise ToolError(f"{path} is a directory; use list_dir")
        data = p.read_bytes()
        if b"\x00" in data[:4096]:
            raise ToolError(f"{path} looks like a binary file; refusing to read it as text")
        text = data.decode("utf-8", "replace")
        lines = text.splitlines()
        total = len(lines)
        if total == 0:
            return f"{self._rel(p)} is empty"
        start = max(1, int(start_line or 1))
        end = min(total, int(end_line or total))
        if start > total:
            raise ToolError(f"start_line {start} is past the end of {path} ({total} lines)")
        if end < start:
            end = start
        out: list[str] = []
        used = 0
        shown = 0
        for i in range(start, end + 1):
            row = f"{i:5d}| {lines[i - 1]}"
            if used + len(row) + 1 > self.max_output_chars and shown > 0:
                out.append(f"...[stopped at line {i - 1} of {total}; use start_line/end_line to read more]...")
                break
            out.append(row)
            used += len(row) + 1
            shown += 1
        header = f"{self._rel(p)} ({total} lines)"
        return header + "\n" + "\n".join(out)

    def write_file(self, path: str, content: str) -> str:
        if not isinstance(content, str):
            raise ToolError("content must be a string")
        p = self.resolve(path)
        if p.is_dir():
            raise ToolError(f"{path} is a directory")
        rel = self._rel(p)
        self._guard(rel)
        existed = p.exists()
        old_text = ""
        if self.capture_diff and existed:
            try:
                raw = p.read_bytes()
                if b"\x00" not in raw[:4096] and len(raw) <= 1_500_000:
                    old_text = raw.decode("utf-8", "replace")
            except OSError:
                old_text = ""
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="")
        n = len(content.encode("utf-8"))
        if self.capture_diff:
            self.last_diff = make_diff(old_text, content, rel, existed)
        return f"{'overwrote' if existed else 'created'} {rel} ({n} bytes)"

    def edit_file(self, path: str, old_string: str, new_string: str, replace_all: bool = False) -> str:
        if not isinstance(old_string, str) or not isinstance(new_string, str):
            raise ToolError("old_string and new_string must be strings")
        if old_string == "":
            raise ToolError("old_string must not be empty; use write_file to create or overwrite a file")
        if old_string == new_string:
            raise ToolError("old_string and new_string are identical; nothing to do")
        p = self.resolve(path)
        if not p.exists():
            raise ToolError(f"file not found: {path}")
        if p.is_dir():
            raise ToolError(f"{path} is a directory")
        rel = self._rel(p)
        self._guard(rel)
        text = p.read_text(encoding="utf-8")
        count = text.count(old_string)
        if count == 0:
            hint = ""
            if old_string.strip() and old_string.strip() in text:
                hint = " The text exists but whitespace differs; copy the exact indentation."
            raise ToolError(
                f"old_string not found in {path}. Read the file and copy the exact text.{hint}"
            )
        if count > 1 and not replace_all:
            raise ToolError(
                f"old_string occurs {count} times in {path}; include more surrounding lines to make it unique, or set replace_all to true"
            )
        first = text.find(old_string)
        line_no = text.count("\n", 0, first) + 1
        updated = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
        p.write_text(updated, encoding="utf-8", newline="")
        if self.capture_diff:
            self.last_diff = make_diff(text, updated, rel, True)
        n = count if replace_all else 1
        return f"edited {rel}: {n} replacement(s), first change at line {line_no}"

    def list_dir(self, path: str | None = None) -> str:
        p = self.resolve(path)
        if not p.exists():
            raise ToolError(f"not found: {path}")
        if not p.is_dir():
            raise ToolError(f"{path} is a file; use read_file")
        entries = sorted(p.iterdir(), key=lambda q: (q.is_file(), q.name.lower()))
        lines: list[str] = []
        for idx, q in enumerate(entries):
            if idx >= 300:
                lines.append(f"...[{len(entries) - 300} more entries not shown]...")
                break
            try:
                if q.is_dir():
                    lines.append(f"d  {q.name}/")
                else:
                    size = q.stat().st_size
                    lines.append(f"f  {q.name}  ({size} bytes)")
            except OSError:
                lines.append(f"?  {q.name}")
        if not lines:
            return f"{self._rel(p)} is empty"
        return f"{self._rel(p)}:\n" + "\n".join(lines)

    def find_files(self, pattern: str = "**/*") -> str:
        pat = (pattern or "**/*").strip()
        if not pat:
            pat = "**/*"
        try:
            paths = list(self.root.glob(pat))
        except (ValueError, NotImplementedError, OSError) as exc:
            raise ToolError(f"bad glob pattern {pattern!r}: {exc}")
        out: list[str] = []
        skipped = 0
        for q in sorted(paths):
            if not q.is_file():
                continue
            rel = q.relative_to(self.root)
            if any(part in SKIP_DIRS for part in rel.parts[:-1]):
                continue
            out.append(rel.as_posix())
            if len(out) >= 200:
                skipped = -1
                break
        if not out:
            return f"no files match {pat!r}"
        body = "\n".join(out)
        if skipped == -1:
            body += "\n...[more than 200 files; narrow the pattern]..."
        return self._cut(body)

    def grep(self, pattern: str, path: str | None = None, include: str | None = None, max_results: int = 50) -> str:
        try:
            rx = re.compile(pattern)
        except re.error as exc:
            raise ToolError(f"invalid regex {pattern!r}: {exc}")
        target = self.resolve(path)
        if not target.exists():
            raise ToolError(f"not found: {path}")
        limit = max(1, min(int(max_results or 50), 500))
        files: list[Path]
        if target.is_file():
            files = [target]
        else:
            files = []
            for dirpath, dirnames, filenames in os.walk(target):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
                for name in sorted(filenames):
                    files.append(Path(dirpath) / name)
        matches: list[str] = []
        for f in files:
            if include and not fnmatch.fnmatch(f.name, include):
                continue
            try:
                if f.stat().st_size > 2_000_000:
                    continue
                data = f.read_bytes()
            except OSError:
                continue
            if b"\x00" in data[:4096]:
                continue
            text = data.decode("utf-8", "replace")
            for no, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    shown = line.strip()
                    if len(shown) > 220:
                        shown = shown[:220] + "…"
                    matches.append(f"{self._rel(f)}:{no}: {shown}")
                    if len(matches) >= limit:
                        return "\n".join(matches) + f"\n...[stopped at {limit} matches]..."
        if not matches:
            return f"no matches for {pattern!r}"
        return self._cut("\n".join(matches))

    def _kill_tree(self, proc: subprocess.Popen) -> None:
        """Stop a shell and everything it spawned (powershell starts child processes)."""
        try:
            if proc.poll() is not None:
                return
        except OSError:
            return
        if os.name == "nt":
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                pass
        try:
            proc.kill()
        except OSError:
            pass

    def run_shell(self, command: str, timeout: int | None = None) -> str:
        if not isinstance(command, str) or not command.strip():
            raise ToolError("command must be a non-empty string")
        for rx in _DESTRUCTIVE_RE:
            if rx.search(command):
                allowed = bool(self.confirm and self.confirm(command))
                if not allowed:
                    raise ToolError(
                        "refused: this looks destructive and was not confirmed by the user. "
                        "Explain what you want to do and let the user approve it (or rerun with --yes)."
                    )
                break
        secs = int(timeout) if timeout else self.shell_timeout
        secs = max(1, min(secs, 1800))
        if os.name == "nt":
            exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
            argv = [exe, "-NoProfile", "-Command", command]
        else:
            argv = ["/bin/sh", "-c", command]
        if self.cancel_check():
            raise ToolError("cancelled by user")
        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(self.root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            raise ToolError(f"could not start shell: {exc}")
        deadline = time.monotonic() + secs
        stdout = stderr = ""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._kill_tree(proc)
                try:
                    stdout, stderr = proc.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                out = (stdout or "")
                out += (stderr or "")
                return self._cut(f"command timed out after {secs}s\n{out}".rstrip())
            if self.cancel_check():
                self._kill_tree(proc)
                try:
                    proc.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                raise ToolError("cancelled by user")
            try:
                stdout, stderr = proc.communicate(timeout=min(0.25, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
        stdout = (proc.stdout or "").rstrip()
        stderr = (proc.stderr or "").rstrip()
        parts: list[str] = []
        if stdout:
            parts.append(stdout)
        if stderr:
            parts.append("[stderr]\n" + stderr)
        parts.append(f"[exit code {proc.returncode}]")
        return self._cut("\n".join(parts))

    def fetch_url(self, url: str, path: str | None = None) -> str:
        """Download a URL. With path -> save bytes in the workspace; without -> return small text."""
        if not isinstance(url, str):
            raise ToolError("url must be a string")
        url = url.strip()
        if not re.match(r"^https?://", url, re.IGNORECASE):
            raise ToolError("url must start with http:// or https://")
        target: Path | None = None
        if path:
            target = self.resolve(path)
            if target.is_dir():
                raise ToolError(f"{path} is a directory; give a file path")
        max_bytes = 20_000_000
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36",
                "Accept": "*/*",
            },
        )

        def _open():
            return urllib.request.urlopen(req, timeout=45)

        try:
            try:
                resp = _open()
            except urllib.error.URLError as exc:
                reason = getattr(exc, "reason", None)
                if isinstance(reason, Exception) and "CERTIFICATE_VERIFY_FAILED" in str(reason):
                    # Some networks (VPNs, corporate proxies) break Python's CA bundle while curl/browsers
                    # work fine. Public asset downloads are not sensitive, so fall back to an unverified context.
                    import ssl as _ssl
                    resp = urllib.request.urlopen(req, timeout=45, context=_ssl._create_unverified_context())
                else:
                    raise
            with resp:
                final_url = resp.geturl() or url
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                length = resp.headers.get("Content-Length")
                if length and length.isdigit() and int(length) > max_bytes:
                    raise ToolError(f"file is too large ({int(length)} bytes; limit {max_bytes})")
                data = resp.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            raise ToolError(f"download failed: HTTP {exc.code} {exc.reason}")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise ToolError(f"download failed: {exc}")
        if len(data) > max_bytes:
            raise ToolError(f"file is larger than {max_bytes} bytes; not downloaded")

        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            note = ""
            if final_url != url:
                note = f" (from {final_url[:120]})"
            return f"saved {self._rel(target)} ({len(data)} bytes, {ctype or 'unknown type'}){note}"

        textish = (ctype.startswith("text/") or ctype in (
            "application/json", "application/javascript", "application/xml",
            "application/xhtml+xml", "image/svg+xml", "application/x-ndjson",
        ) or ctype == "")
        if textish and len(data) <= 400_000:
            body = data.decode("utf-8", "replace")
            return f"{ctype or 'text'} ({len(data)} bytes)\n" + self._cut(body)
        raise ToolError(
            f"response is not small text ({ctype or 'unknown type'}, {len(data)} bytes); "
            "pass 'path' to save it into the workspace"
        )

    def write_plan(self, title: str, spec: str, milestones: list[Any]) -> str:
        """Persist the build plan: .geepsick/spec.md, plan.md (human) and state.json (machine)."""
        import time as _time

        if not isinstance(milestones, list) or not milestones:
            raise ToolError("milestones must be a non-empty list")
        clean: list[dict[str, Any]] = []
        for i, m in enumerate(milestones, 1):
            if isinstance(m, str):
                m = {"title": m, "acceptance": m}
            if not isinstance(m, dict) or not str(m.get("title") or "").strip():
                raise ToolError(f"milestone {i} needs a 'title'")
            clean.append({
                "id": f"M{i}",
                "title": " ".join(str(m.get("title")).split())[:160],
                "details": " ".join(str(m.get("details") or "").split()),
                "acceptance": " ".join(str(m.get("acceptance") or m.get("title")).split()),
                "done": False,
            })
        if len(clean) > 12:
            clean = clean[:12]
        geepsick = self.root / ".geepsick"
        geepsick.mkdir(exist_ok=True)
        state = {"title": " ".join(str(title or "Project").split())[:160], "spec": str(spec or ""),
                 "milestones": clean, "created": int(_time.time()), "review_done": False}
        (geepsick / "spec.md").write_text(f"# {state['title']}\n\n{state['spec']}\n", encoding="utf-8")
        plan_lines = [f"# Plan — {state['title']}", ""]
        for m in clean:
            plan_lines.append(f"- [ ] **{m['id']}** {m['title']} — acceptance: {m['acceptance']}")
            if m["details"]:
                plan_lines.append(f"  {m['details']}")
        (geepsick / "plan.md").write_text("\n".join(plan_lines) + "\n", encoding="utf-8")
        (geepsick / "state.json").write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
        return f"plan saved to .geepsick/: {len(clean)} milestones — " + "; ".join(f"{m['id']} {m['title']}" for m in clean)

    def web_search(self, query: str, max_results: int = 5) -> str:
        if not self.api_key:
            raise ToolError("web_search needs an API key; set the api_key_env variable")
        if not self.search_url:
            raise ToolError("web_search is not configured (search_url is empty)")
        if not isinstance(query, str) or not query.strip():
            raise ToolError("query must be a non-empty string")
        n = max(1, min(int(max_results or 5), 10))
        body = json.dumps({"query": query.strip(), "max_results": n}).encode("utf-8")
        req = urllib.request.Request(
            self.search_url,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise ToolError(f"search failed: HTTP {exc.code}: {detail}")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise ToolError(f"search failed: {exc}")
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list) or not results:
            return "no results"
        lines: list[str] = []
        for i, r in enumerate(results[:n], 1):
            if not isinstance(r, dict):
                continue
            title = str(r.get("title") or "(untitled)").strip()
            url = str(r.get("url") or r.get("link") or "").strip()
            snippet = str(r.get("snippet") or r.get("content") or r.get("text") or "").strip().replace("\n", " ")
            if len(snippet) > 400:
                snippet = snippet[:400] + "…"
            lines.append(f"[{i}] {title}\n    {url}\n    {snippet}")
        return self._cut("\n".join(lines) or "no results")


def dispatch(ws: Workspace, name: str, args: dict[str, Any]) -> str:
    """Run one tool call and always return a string for the model."""
    table: dict[str, Any] = {
        "read_file": ws.read_file,
        "write_file": ws.write_file,
        "edit_file": ws.edit_file,
        "list_dir": ws.list_dir,
        "find_files": ws.find_files,
        "grep": ws.grep,
        "run_shell": ws.run_shell,
        "fetch_url": ws.fetch_url,
        "write_plan": ws.write_plan,
        "web_search": ws.web_search,
    }
    func = table.get(name)
    if func is None:
        return f"ERROR: unknown tool {name!r}. Available: {', '.join(sorted(table))}"
    try:
        ws.last_diff = ""
    except Exception:  # noqa: BLE001
        pass
    try:
        return func(**args)
    except ToolError as exc:
        return f"ERROR: {exc}"
    except TypeError as exc:
        return f"ERROR: bad arguments for {name}: {exc}"
    except Exception as exc:  # noqa: BLE001 - never crash the loop on a tool bug
        return f"ERROR: {type(exc).__name__}: {exc}"
