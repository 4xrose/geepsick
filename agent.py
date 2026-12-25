#!/usr/bin/env python3
"""geepsick - a coding agent driven straight from perplexity.ai (no API key).

Every new session opens a NEW chat on perplexity.ai in your own account and
uses the website's model (pick any: Claude Sonnet 5.5, Gemini 4 Neon,
GPT-6.2 Sol, ...). Because the website chat has no function calling, the agent
calls its workspace tools through a small text protocol: the model answers
with a ```tool JSON block, the agent runs the tool locally and replies with the
result in the same chat. The conversation stays server-side in that chat.

Usage:
    python agent.py "fix the mobile layout of index.html" --dir ..\\site
    python agent.py --dir ..\\site                      (interactive)
    python agent.py --list-models
    python agent.py --resume last --dir ..\\site        (continue a chat)
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from paths import HOME  # noqa: E402  (writable state dir; == HERE unless frozen)

import checkpoints  # noqa: E402
import dweb  # noqa: E402
import features as feat  # noqa: E402
import intent as intent_mod  # noqa: E402
import llm  # noqa: E402
import pweb  # noqa: E402
import tools as tb  # noqa: E402

DEFAULTS: dict[str, Any] = {
    "backend": "web",              # "web" = perplexity.ai chat, "api" = Orchestrator API
    "model": "claude55sonnet",     # website model id (see --list-models)
    "max_steps": 40,               # tool rounds per task
    "shell_timeout": 60,
    "max_tool_output_chars": 12000,
    "web_timeout": 240,            # seconds to wait for one perplexity.ai answer
    "max_parse_retries": 3,
    "enforce_tools": True,         # if the model answers without any tool call, nudge it to use the protocol
    "max_nudges": 2,               # how many nudges per task
    "fallback_models": ["claudefable52thinking", "claude55sonnet", "geminineon", "gpt6_2_sol"],
    "api": {
        "base_url": "https://api.perplexity.ai/orchestrator/v1",
        "model": "anthropic/claude-sonnet-5-5",
        "api_key_env": "PERPLEXITY_API_KEY",
        "search_url": "https://api.perplexity.ai/search",
        "max_output_tokens": None,
        "temperature": None,
        "reasoning_effort": None,
        "replay_reasoning": True,
        "web_search": True,
        "context_char_limit": 400000,
    },
}

BASE_RULES = """You are geepsick, an autonomous coding agent. Your tools run directly on the user's own computer inside the workspace folder below: you can read, write, edit, download and execute real files there. The workspace is real and exists. Never tell the user you cannot reach it.

## Operating rules
- Match the request: a greeting, a question, a how-to ("how do I use it"), an explanation or general chat is answered directly in plain text with NO tool call and no workspace tour. Tools are for when the message actually needs files, commands, downloads, the web, or a change.
- A new chat starts from scratch: the workspace below is just a folder. Read its files when the task is about them; do not assume anything is there.
- Inspect first: list_dir / read_file / grep the relevant files before changing anything. Never guess file contents.
- Prefer small exact edits (edit_file) over rewriting whole files (write_file).
- After changing code, run the cheapest useful check (build, lint, test, or a syntax check) and report what you ran and what it returned.
- Download remote assets (images, fonts, CSS, data) with fetch_url into the workspace instead of telling the user to download them.
- Keep going until the task is done or you are truly blocked. Do not stop to ask permission for ordinary edits inside the workspace.
- Never touch files outside the workspace. Destructive shell commands need the user's confirmation.
- If a tool returns ERROR, read it and adjust instead of repeating the same call.
- The final answer is short: what changed, how to run or verify it, and anything you could not verify. Only give it when the work is actually done.

## Environment
- Workspace (your working directory): {workspace}
- OS: {os}
- Shell for run_shell: {shell}
"""

TOOL_PROTOCOL = """
## How you act: the tool protocol
This chat has no function-calling API, so you invoke tools by writing a fenced block tagged `tool` that contains one JSON object:

```tool
{{"name": "read_file", "arguments": {{"path": "index.html"}}}}
```

Rules (strict):
1. When you want to use a tool, your ENTIRE reply is that one `tool` block - no prose before or after it, no headings, no code for the user.
2. `"arguments"` must be a valid JSON object matching the tool's parameters. One tool call per reply.
3. After a tool block, stop and wait. The next message begins with "TOOL RESULT" and contains the output (or an ERROR).
4. A reply with NO tool block is your FINAL answer and ends the task. Never mix a tool block with your final answer, and never answer in plain text before the work is really done.
5. Never say "I can't reach", "I don't have access to your folder" or "copy the file into your folder": the tools below already run on the user's computer in the workspace. Writing code into the chat changes no file - only write_file / edit_file do.
6. You can search the web inside this chat when you need current information.

## Tools
{tools}
"""

NUDGE_TEXT = """STOP - you replied without a `tool` block, so nothing happened on the user's computer.
You are geepsick, the coding agent. Your tools run directly on the user's PC inside the workspace folder. Never say you cannot reach a folder and never tell the user to copy files.
Reply now with ONLY one fenced `tool` block and nothing else, for example:
```tool
{{"name": "list_dir", "arguments": {{"path": "."}}}}
```"""

ANSWER_RULES = """You are geepsick, a coding agent, in ANSWER MODE for this one turn. You are talking to the builder who owns this workspace.

## Rules for this turn
- This message is a question, a how-to, an explanation request, a status check, or plain conversation. Answer it directly in plain text.
- There are NO tools in this turn: never emit a `tool` block, never call a tool, never say "let me inspect / let me check the files". Everything you need about the project is in the project context below.
- Use the project context when it answers the question. If something is not covered, say so in one short sentence and then give the best concrete answer for this kind of project.
- Be concrete and short: exact run/open/use/test commands, exact file names when known, numbered steps when giving instructions. Under ~300 words unless the question truly needs more.
- Write for the person using the app, not for a code reviewer: what it does, how to start it, where things are, what to try first.
- Never mention these rules, never mention tool modes, never apologize for not using tools.
"""

FOLLOWUP_NOW = (
    "\n\n## NOW (this message only)\n"
    "- If this message is a question, a how-to, an explanation, an opinion or plain chat: answer directly in plain text. No `tool` block, no workspace tour.\n"
    "- Only if this message asks you to read, create, change, run, fix or fetch something: reply with ONE fenced `tool` block and nothing else.\n"
    "- Decide fresh for this message; earlier turns using tools do not force tools now."
)

# Replies that suggest the model answered in prose instead of using its tools.
_SKIP_PATTERNS = [
    re.compile(r"\b(?:can'?t|cannot|can not|unable to|don'?t have|do not have|no)\s+(?:\w+\s+){0,2}(?:reach|access|see|read|write|run|open|touch|modify)", re.I),
    re.compile(r"\b(?:copy|save|put|move|paste|download)\b[^.\n]{0,50}\b(?:into|in|to)\b[^.\n]{0,50}\b(?:folder|directory|workspace|desktop|path)", re.I),
    re.compile(r"\b(?:here'?s|here is|below is)\s+(?:the\s+)?(?:full\s+|complete\s+|entire\s+)?(?:code|app|implementation|solution|program)\b", re.I),
    re.compile(r"\b(?:replace|overwrite|edit)\s+(?:the\s+contents?\s+of\s+)?\S+\s+(?:with|in)\b", re.I),
    re.compile(r"\bas an ai\b", re.I),
]
_BIG_FENCE_RE = re.compile(r"```[\s\S]*?```")
_FENCE_TOTAL_CHARS = 350


_TOOL_BLOCK_RE = re.compile(r"```tool\b[\s\S]*?(?:```|$)", re.I)


def strip_tool_blocks(text: str) -> str:
    """Drop stray ```tool fences from a text-only reply so the user never sees protocol junk."""
    out = _TOOL_BLOCK_RE.sub("", text or "")
    return out.strip()


def looks_like_skipped_tools(text: str, intent_hint: str | None = None) -> bool:
    """True when a no-tool reply looks like the model answered in chat instead of acting.

    A plain answer with a short code snippet is legitimate for a question, so a fenced code
    block only counts as a "skipped tool" signal when the message itself asked for an action.
    """
    t = (text or "").strip()
    if not t:
        return False
    if any(rx.search(t) for rx in _SKIP_PATTERNS):
        return True
    if intent_hint == "build":
        fenced = sum(len(m.group(0)) for m in _BIG_FENCE_RE.finditer(t))
        if fenced >= _FENCE_TOTAL_CHARS:
            return True
    return False


# ---------------------------------------------------------------- helpers
def load_dotenv(path: Path) -> None:
    """Tiny .env loader: KEY=VALUE lines, does not override real env vars."""
    if not path.is_file():
        return
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):]
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, value)
    except OSError:
        pass


def load_config(path: Path) -> dict[str, Any]:
    cfg = json.loads(json.dumps(DEFAULTS))  # deep copy
    if path.is_file():
        try:
            user = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SystemExit(f"Cannot read config {path}: {exc}")
        if isinstance(user, dict):
            api = dict(cfg["api"])
            api.update(user.get("api") or {})
            cfg.update({k: v for k, v in user.items() if k != "api"})
            cfg["api"] = api
    return cfg


def _read_optional(path: Path, limit: int = 40000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:limit].strip()
    except OSError:
        return ""


def tools_catalog(schemas: list[dict[str, Any]]) -> str:
    lines = []
    for s in schemas:
        f = s["function"]
        props = list((f.get("parameters") or {}).get("properties", {}).keys())
        req = set((f.get("parameters") or {}).get("required", []))
        sig = ", ".join(p if p in req else p + "?" for p in props)
        lines.append(f"- {f['name']}({sig}): {f['description']}")
    return "\n".join(lines)


def short(value: str, n: int = 110) -> str:
    flat = " ".join(str(value).split())
    return flat if len(flat) <= n else flat[: n - 3] + "..."


# ---------------------------------------------------------------- protocol parsing
_FENCE_RE = re.compile(r"```[ \t]*([A-Za-z_]*)[ \t]*\r?\n(.*?)```", re.S)
_ARGS_KEYS = ("arguments", "args", "parameters", "input")


def _normalize_call(obj: dict[str, Any]) -> dict[str, Any]:
    name = obj.get("name") or obj.get("tool") or ""
    args: Any = {}
    for k in _ARGS_KEYS:
        if k in obj:
            args = obj[k]
            break
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    if not isinstance(args, dict):
        args = {}
    return {"name": str(name), "arguments": args}


def looks_like_call(obj: Any) -> bool:
    items = obj if isinstance(obj, list) else [obj]
    if not items:
        return False
    for x in items:
        if not isinstance(x, dict):
            return False
        if not (x.get("name") or x.get("tool")):
            return False
    return True


def extract_tool_calls(text: str) -> tuple[list[dict[str, Any]], str | None]:
    """Find tool calls in a model reply. Returns (calls, parse_error)."""
    calls: list[dict[str, Any]] = []
    tool_blocks: list[str] = []
    json_calls: list[dict[str, Any]] = []
    for m in _FENCE_RE.finditer(text or ""):
        lang = (m.group(1) or "").lower()
        body = m.group(2).strip()
        if lang in ("tool", "tool_call", "toolcall", "call"):
            tool_blocks.append(body)
        elif lang in ("json", "jsonc", ""):
            try:
                obj = json.loads(body)
            except ValueError:
                continue
            if looks_like_call(obj):
                items = obj if isinstance(obj, list) else [obj]
                json_calls.extend(_normalize_call(x) for x in items)
    for body in tool_blocks:
        try:
            obj = json.loads(body)
        except ValueError as exc:
            return [], f"the tool block is not valid JSON ({exc})"
        items = obj if isinstance(obj, list) else [obj]
        for x in items:
            if not isinstance(x, dict) or not (x.get("name") or x.get("tool")):
                return [], "a tool block must be a JSON object with 'name' and 'arguments'"
            calls.append(_normalize_call(x))
    if calls:
        return calls, None
    return json_calls, None


# ---------------------------------------------------------------- brains
class WebBrain:
    """Brain = your own perplexity.ai account (website models, no API key)."""

    uses_native_tools = False
    is_web = True
    provider = "perplexity"

    def chat_url(self) -> str:
        return pweb.thread_url(self.thread) if (self.thread and getattr(self, "has_history", False)) else ""

    def thread_public(self) -> dict[str, Any]:
        return _thread_public(self.thread)

    def __init__(self, cfg: dict[str, Any], model: str, thread: dict[str, Any] | None = None):
        self.cfg = cfg
        self.model = model
        self.thread = dict(thread) if thread else None
        self.has_history = bool(thread)
        self.on_switch = None   # optional callback(old_model, new_model, reason) for fallbacks
        self.next_attachments: dict[str, Any] | None = None   # one-shot uploads for the next send
        self.last_files: list[dict[str, Any]] = []            # generated files from the last reply

    def new_chat(self) -> None:
        self.thread = None
        self.has_history = False
        self.next_attachments = None
        self.last_files = []

    def model_chain(self) -> list[str]:
        chain = [self.model]
        for m in self.cfg.get("fallback_models") or []:
            if m and m not in chain:
                chain.append(str(m))
        return chain

    @staticmethod
    def _is_rate_limit(exc: Exception) -> bool:
        msg = str(exc).lower()
        return ("429" in msg) or ("rate limit" in msg) or ("rate-limit" in msg) or ("too many requests" in msg)

    def send(self, text: str | None, on_progress=None) -> tuple[str, list[dict[str, Any]]]:
        if text is None:
            text = "Continue."
        chain = self.model_chain()
        last_err: Exception | None = None
        backoff = feat.enabled(self.cfg, "backoff", True)
        for idx, model in enumerate(chain):
            att = self.next_attachments or {}
            tries = 3 if backoff else 1
            res: dict[str, Any] | None = None
            for attempt in range(tries):
                try:
                    res = pweb.ask(
                        text, model=model, thread=self.thread,
                        timeout=int(self.cfg.get("web_timeout") or 240), on_progress=on_progress,
                        attachments=att.get("attachments") or None,
                        file_attachments=att.get("file_attachments") or None,
                    )
                    break
                except pweb.Cancelled:
                    raise
                except pweb.WebError as exc:
                    last_err = exc
                    if self._is_rate_limit(exc) and attempt + 1 < tries:
                        time.sleep(min(12, 2 * (attempt + 1)))
                        continue
                    break
            if res is None:
                if idx + 1 < len(chain):
                    continue
                self.next_attachments = None
                raise last_err or pweb.WebError("request failed")
            self.next_attachments = None
            old = self.model
            if idx > 0 and model != old:
                self.model = model
                self.cfg["model"] = model
                if callable(self.on_switch):
                    try:
                        self.on_switch(old, model, str(last_err or "model unavailable"))
                    except Exception:
                        pass
            prev = self.thread or {}
            meta = {k: v for k, v in (res.get("meta") or {}).items() if v not in (None, "")}
            self.thread = {**prev, **meta}
            self.has_history = True
            self.last_files = [f for f in (res.get("files") or []) if isinstance(f, dict)]
            return res.get("text") or "", []
        raise last_err or pweb.WebError("no model available in the fallback chain")

    def add_tool_results(self, results: list[dict[str, Any]]) -> str:
        """Build the follow-up user message for the text protocol."""
        parts = []
        for r in results:
            parts.append(f"TOOL RESULT ({r['name']}):\n{r['content']}")
        return "\n\n".join(parts)


class DSBrain:
    """Brain = your own chat.deepseek.com account (no API key) via dweb.py."""

    uses_native_tools = False
    is_web = True
    provider = "deepseek"

    def __init__(self, cfg: dict[str, Any], model: str, thread: dict[str, Any] | None = None):
        self.cfg = cfg
        self.model = model
        self.thread = dict(thread) if thread else None
        self.has_history = bool(thread)
        self.on_switch = None
        self.next_ref_file_ids: list[str] | None = None
        self.last_files: list[dict[str, Any]] = []

    def new_chat(self) -> None:
        self.thread = None
        self.has_history = False
        self.next_ref_file_ids = None
        self.last_files = []

    def chat_url(self) -> str:
        return ""

    def thread_public(self) -> dict[str, Any]:
        t = self.thread or {}
        return {k: t.get(k) for k in ("session_id", "message_id", "request_id") if t.get(k) not in (None, "")}

    def send(self, text: str | None, on_progress=None) -> tuple[str, list[dict[str, Any]]]:
        if text is None:
            text = "Continue."
        if self.thread is None:
            self.thread = {}   # dweb.ask writes the DeepSeek session id into this dict in place
        ref_ids = self.next_ref_file_ids
        try:
            res = dweb.ask(
                text, model=self.model, thread=self.thread,
                timeout=int(self.cfg.get("web_timeout") or 240), on_progress=on_progress,
                ref_file_ids=ref_ids,
            )
        except Exception:
            if self.thread.get("session_id"):
                self.has_history = True   # session exists on DeepSeek: keep using it on the next message
            raise
        finally:
            self.next_ref_file_ids = None
        prev = self.thread or {}
        meta = {k: v for k, v in (res.get("meta") or {}).items() if v not in (None, "")}
        self.thread = {**prev, **meta}
        self.has_history = bool(self.thread)
        self.last_files = []
        if res.get("thinking"):
            self._emit_thinking(res.get("thinking") or "")
        return res.get("text") or "", []

    def _emit_thinking(self, text: str) -> None:
        # hook set by Agent to surface reasoning in the UI/log
        cb = getattr(self, "_on_thinking", None)
        if callable(cb):
            try:
                cb(text)
            except Exception:
                pass

    def add_tool_results(self, results: list[dict[str, Any]]) -> str:
        parts = []
        for r in results:
            parts.append(f"TOOL RESULT ({r['name']}):\n{r['content']}")
        return "\n\n".join(parts)


class ApiBrain:
    """Brain = any OpenAI-compatible API (native function calling). Optional."""

    uses_native_tools = True

    def __init__(self, cfg: dict[str, Any], tools: list[dict[str, Any]]):
        self.api = cfg["api"]
        self.tools = tools
        self.api_key = os.environ.get(str(self.api["api_key_env"]), "").strip()
        if not self.api_key:
            raise SystemExit(
                f"Missing API key: set {self.api['api_key_env']} in the environment or {HERE / '.env'}"
            )
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": ""}]
        self.has_history = False

    def set_system(self, prompt: str) -> None:
        self.messages[0] = {"role": "system", "content": prompt}

    def new_chat(self) -> None:
        self.messages = [self.messages[0]]
        self.has_history = False

    def _trim(self) -> None:
        limit = int(self.api.get("context_char_limit") or 0)
        if limit <= 0:
            return
        size = lambda m: len(json.dumps(m, ensure_ascii=False))  # noqa: E731
        total = sum(size(m) for m in self.messages)
        if total <= limit:
            return
        keep_from = max(1, len(self.messages) - 8)
        for i in range(1, keep_from):
            m = self.messages[i]
            c = m.get("content")
            if m.get("role") == "tool" and isinstance(c, str) and len(c) > 60:
                total -= size(m) - 60
                self.messages[i] = {**m, "content": "[older tool output trimmed to save context]"}
                if total <= limit:
                    break

    def send(self, text: str | None, on_progress=None) -> tuple[str, list[dict[str, Any]]]:
        if text is not None:
            self.messages.append({"role": "user", "content": text})
        self._trim()
        extra: dict[str, Any] = {}
        if self.api.get("reasoning_effort"):
            extra["reasoning_effort"] = self.api["reasoning_effort"]
        resp = llm.chat_completion(
            base_url=str(self.api["base_url"]),
            api_key=self.api_key,
            model=str(self.api["model"]),
            messages=self.messages,
            tools=self.tools,
            max_tokens=self.api.get("max_output_tokens"),
            temperature=self.api.get("temperature"),
            extra=extra or None,
        )
        choices = resp.get("choices") if isinstance(resp, dict) else None
        if not isinstance(choices, list) or not choices:
            raise llm.LLMError(f"unexpected response shape: {short(json.dumps(resp))}")
        message = choices[0].get("message") or {}
        content = message.get("content") or ""
        tool_calls = message.get("tool_calls") or []
        asst: dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            asst["tool_calls"] = tool_calls
        if self.api.get("replay_reasoning") and message.get("reasoning_content"):
            asst["reasoning_content"] = message["reasoning_content"]
        self.messages.append(asst)
        self.has_history = True
        return content, tool_calls

    def add_tool_results(self, results: list[dict[str, Any]]) -> str:
        for r in results:
            self.messages.append({"role": "tool", "tool_call_id": r["id"], "content": r["content"]})
        return ""


# ---------------------------------------------------------------- chats on disk
CHATS_DIR = HOME / "chats"
SESSIONS_DIR = HOME / "sessions"


def _thread_public(thread: dict[str, Any] | None) -> dict[str, Any]:
    if not thread:
        return {}
    keys = ("context_uuid", "backend_uuid", "frontend_context_uuid", "read_write_token",
            "thread_url_slug", "display_model", "mode")
    return {k: thread.get(k) for k in keys if thread.get(k)}


def transcript_from_log(chat_id: str) -> list[dict[str, Any]]:
    """Rebuild a chat transcript from its sessions/<id>.jsonl log (for chat records saved before transcripts)."""
    p = SESSIONS_DIR / f"{chat_id}.jsonl"
    if not p.is_file():
        return []
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        kind = rec.get("kind")
        if kind == "user":
            content = str(rec.get("content") or "")
            if content.startswith("TOOL RESULT"):
                continue
            task = content
            if "## Task\n" in task:
                task = task.split("## Task\n", 1)[1]
                if "\n\n## NOW" in task:
                    task = task.split("\n\n## NOW", 1)[0]
            task = task.strip()
            if task:
                out.append({"role": "user", "text": task})
        elif kind == "assistant":
            calls = rec.get("calls") or []
            content = str(rec.get("content") or "").strip()
            if not calls and content:
                out.append({"role": "assistant", "text": content})
        elif kind == "tool":
            name = str(rec.get("name") or "")
            args = rec.get("arguments") if isinstance(rec.get("arguments"), dict) else {}
            result = str(rec.get("result") or "")
            out.append({
                "role": "tool", "name": name,
                "preview": short(json.dumps(args, ensure_ascii=False), 140),
                "result": result[:4000], "error": result.startswith("ERROR:"),
            })
        elif kind == "error":
            out.append({"role": "note", "kind": "error", "text": str(rec.get("message") or "error")[:400]})
        elif kind == "cancelled":
            out.append({"role": "note", "kind": "warn", "text": "Stopped by you."})
    return out[-400:]


def find_chat(spec: str) -> dict[str, Any] | None:
    """Resolve 'last', a chat id, a context_uuid or a perplexity.ai URL to a chat record."""
    if not CHATS_DIR.is_dir():
        return None
    files = sorted(CHATS_DIR.glob("*.json"))
    if not files:
        return None
    if spec in ("last", "-1", "latest"):
        try:
            return json.loads(files[-1].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    low = spec.strip().lower()
    for f in files:
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if low == f.stem.lower():
            return rec
        th = rec.get("thread") or {}
        for k in ("context_uuid", "thread_url_slug", "backend_uuid"):
            v = str(th.get(k) or "").lower()
            if v and v in low:
                return rec
    return None


class Agent:
    def __init__(self, cfg: dict[str, Any], workspace: Path, brain: Any,
                 auto_yes: bool = False, task_title: str = "",
                 on_event: Any = None, confirm: Any = None, include_plan: bool = False,
                 cancel_check: Any = None, pause_check: Any = None,
                 answer_mode: bool = False, project_context: str = ""):
        web_brain = bool(getattr(brain, "is_web", False))
        backend_web = web_brain
        self.cfg = cfg
        self.features = feat.normalize(cfg.get("features"))
        cfg["features"] = self.features
        self.on_event = on_event      # optional callback(kind, payload) for a GUI; None = CLI printing
        self.confirm_hook = confirm   # optional callback(command) -> bool for a GUI confirm dialog
        self.include_plan = include_plan
        self.answer_mode = bool(answer_mode)   # plain-text question turn: no tools, no nudges
        self.project_context = str(project_context or "")
        self.stop_after_tool: str | None = None   # harness hook: end the run once this tool succeeds
        self.cancel_check = cancel_check   # outer Stop flag (bridge / build session)
        self.pause_check = pause_check     # outer Pause flag (bridge / build session)
        self.ws = tb.Workspace(
            workspace,
            shell_timeout=int(cfg["shell_timeout"]),
            max_output_chars=int(cfg["max_tool_output_chars"]),
            confirm=self._confirm,
            api_key=None,  # web mode: the chat itself searches the web
            search_url=None,
            guard_ignore=bool(self.features.get("ignore", True)),
            capture_diff=bool(self.features.get("diffs", True)),
            cancel_check=lambda: self._cancelled(),
        )
        self.auto_yes = auto_yes
        self.brain = brain
        if web_brain and hasattr(brain, "on_switch"):
            brain.on_switch = self._on_model_switch
        if isinstance(brain, DSBrain):
            brain._on_thinking = self._on_thinking
        self.usage = {"model_calls": 0, "tool_calls": 0, "tokens": 0}
        SESSIONS_DIR.mkdir(exist_ok=True)
        self.log_path = SESSIONS_DIR / (datetime.now().strftime("%Y%m%d-%H%M%S") + ".jsonl")

        # tool list: on the website, web search is built in — no separate tool.
        self.api_tools = [] if self.answer_mode else (tb.tool_schemas(web_search=True) if isinstance(brain, ApiBrain) else [])
        if self.answer_mode:
            self.system_prompt = ANSWER_RULES
            if not backend_web:
                brain.set_system(self.system_prompt)
        elif backend_web:
            schemas = tb.tool_schemas(web_search=False, plan_tool=include_plan)
            shell = "PowerShell (via run_shell)" if os.name == "nt" else "/bin/sh"
            self.system_prompt = (
                BASE_RULES.format(workspace=str(self.ws.root), os=f"{platform.system()} {platform.release()}", shell=shell)
                + TOOL_PROTOCOL.format(tools=tools_catalog(schemas))
                + self._brief_blocks()
            )
        else:
            os_name = f"{platform.system()} {platform.release()}"
            shell = "PowerShell (via run_shell)" if os.name == "nt" else "/bin/sh"
            self.system_prompt = (
                BASE_RULES.format(workspace=str(self.ws.root), os=os_name, shell=shell)
                + self._brief_blocks()
            )
            brain.set_system(self.system_prompt)
        self.plan_text = ""   # filled by the build harness when it asks for a plan

        self.chat_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.chats_dir = CHATS_DIR
        self.chats_dir.mkdir(exist_ok=True)
        self.chat_path = self.chats_dir / f"{self.chat_id}.json"
        self.task_title = task_title
        self.transcript: list[dict[str, Any]] = []   # user / assistant / tool / note turns shown in the UI
        self.cp: checkpoints.Checkpointer | None = (
            checkpoints.Checkpointer(self.chat_id) if self.features.get("checkpoints", True) else None
        )
        self.pending_steer: list[str] = []
        self.paused = False
        self.cancel_requested = False
        self.last_failed: dict[str, Any] | None = None
        self.attachments: list[str] = []
        self._attachment_note = ""
        self._steer_count = 0

    def _brief_blocks(self) -> str:
        # New chats start from scratch: nothing about the user or other projects is injected.
        # Anything the agent should know lives in the workspace and is read with tools.
        return ""

    # -------------------------------------------------------------- plumbing
    def _log(self, kind: str, payload: dict[str, Any]) -> None:
        try:
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"t": datetime.now().isoformat(timespec="seconds"), "kind": kind, **payload},
                                    ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _emit(self, kind: str, payload: dict[str, Any] | None = None) -> None:
        if self.on_event:
            try:
                self.on_event(kind, payload or {})
            except Exception:
                pass

    def _on_model_switch(self, old: str, new: str, reason: str) -> None:
        self._log("model_switch", {"from": old, "to": new, "reason": reason[:300]})
        self._emit("model_switch", {"from": old, "to": new, "reason": short(reason, 220)})
        self._emit("chat", self.chat_info())

    def _on_thinking(self, text: str) -> None:
        self._log("thinking", {"text": text[:2000]})
        self._emit("thinking", {"text": text[:2000]})

    def _cancelled(self) -> bool:
        """True when Stop was pressed on this agent or by the harness around it."""
        if self.cancel_requested:
            return True
        try:
            return bool(self.cancel_check and self.cancel_check())
        except Exception:  # noqa: BLE001
            return False

    def _is_paused(self) -> bool:
        if self.paused:
            return True
        try:
            return bool(self.pause_check and self.pause_check())
        except Exception:  # noqa: BLE001
            return False

    def _cancel_out(self) -> None:
        if self.on_event is None:
            sys.stdout.write("\r" + " " * 80 + "\r")
        self._log("cancelled", {})
        self.save_chat()
        self._emit("cancelled", {})

    def _out(self, text: str) -> None:
        if self.on_event is None:
            print(text, flush=True)

    def chat_info(self) -> dict[str, Any]:
        web = bool(getattr(self.brain, "is_web", False))
        url = ""
        if web and callable(getattr(self.brain, "chat_url", None)):
            try:
                url = self.brain.chat_url() or ""
            except Exception:
                url = ""
        return {
            "summary": self.summary(),
            "model": getattr(self.brain, "model", None) or str(self.cfg.get("model")),
            "provider": getattr(self.brain, "provider", "perplexity"),
            "url": url,
            "usage": dict(self.usage),
            "chat_id": self.chat_id,
        }

    def _confirm(self, command: str) -> bool:
        if self.auto_yes:
            return True
        if self.confirm_hook is not None:
            try:
                return bool(self.confirm_hook(command))
            except Exception:
                return False
        if not sys.stdin.isatty():
            return False
        print("\n[confirm] the agent wants to run a potentially destructive command:")
        print("  " + command)
        try:
            answer = input("allow? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        return answer.strip().lower() in ("y", "yes")

    def save_chat(self) -> None:
        web = bool(getattr(self.brain, "is_web", False))
        thread_public: dict[str, Any] = {}
        url = ""
        if web:
            try:
                thread_public = self.brain.thread_public()
            except Exception:
                thread_public = {}
            try:
                url = self.brain.chat_url() or ""
            except Exception:
                url = ""
        rec: dict[str, Any] = {
            "id": self.chat_id,
            "title": self.task_title,
            "model": getattr(self.brain, "model", None) or DEFAULTS["model"],
            "provider": getattr(self.brain, "provider", "perplexity"),
            "workspace": str(self.ws.root),
            "updated": datetime.now().isoformat(timespec="seconds"),
            "thread": thread_public,
            "url": url,
            "messages": self.transcript[-400:],
            "tokens": int(self.usage.get("tokens") or 0),
        }
        try:
            prev = json.loads(self.chat_path.read_text(encoding="utf-8")) if self.chat_path.is_file() else {}
        except (OSError, ValueError):
            prev = {}
        if isinstance(prev, dict):
            for k in ("pinned", "archived"):
                if prev.get(k):
                    rec[k] = prev[k]
            if prev.get("renamed") and prev.get("title"):
                self.task_title = str(prev["title"])
                rec["title"] = prev["title"]
                rec["renamed"] = True
        if self.cp is not None:
            self.cp.chat_id = self.chat_id
        try:
            self.chat_path.write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def _record_message(self, entry: dict[str, Any]) -> None:
        """Append one user-facing turn to the transcript and persist the chat record."""
        if not entry.get("ts"):
            entry["ts"] = datetime.now().isoformat(timespec="seconds")
        self.transcript.append(entry)
        if len(self.transcript) > 400:
            self.transcript = self.transcript[-400:]
        try:
            chars = sum(len(v) for v in entry.values() if isinstance(v, str))
            self.usage["tokens"] = int(self.usage.get("tokens") or 0) + chars // 4
        except Exception:  # noqa: BLE001
            pass
        self.save_chat()

    # -------------------------------------------------------------- steering / uploads
    def _drain_steer(self) -> str:
        notes = [str(x).strip() for x in (self.pending_steer or []) if str(x).strip()]
        self.pending_steer.clear()
        if not notes:
            return ""
        self._steer_count += 1
        self._log("steer", {"notes": notes})
        self._emit("steer_applied", {"text": short(" | ".join(notes), 200)})
        return (
            "\n\nUSER STEERING - the user typed this while you were working; fold it into the task before finishing:\n"
            + "\n".join("- " + n for n in notes)
        )

    def _attach_uploads(self) -> None:
        paths = [str(p) for p in (self.attachments or []) if str(p).strip()]
        self.attachments = []
        if not paths or not self.features.get("attachments", True):
            return
        if self._cancelled():
            raise pweb.Cancelled("cancelled by user")
        prov = str(getattr(self.brain, "provider", "") or "")
        names: list[str] = []
        try:
            if prov == "deepseek":
                ids: list[str] = []
                for p in paths:
                    if self._cancelled():
                        raise pweb.Cancelled("cancelled by user")
                    up = dweb.upload_file(p)
                    if isinstance(up, dict) and up.get("id"):
                        ids.append(str(up["id"]))
                    names.append(Path(p).name)
                if ids:
                    self.brain.next_ref_file_ids = ids
            else:
                img: list[str] = []
                files: list[dict[str, Any]] = []
                for p in paths:
                    if self._cancelled():
                        raise pweb.Cancelled("cancelled by user")
                    up = pweb.upload_file(p)
                    if not isinstance(up, dict) or not up.get("url"):
                        continue
                    if up.get("is_image"):
                        img.append(str(up["url"]))
                    files.append({"url": str(up["url"]), "filename": str(up.get("name") or Path(p).name)})
                    names.append(str(up.get("name") or Path(p).name))
                if files:
                    self.brain.next_attachments = {"attachments": img, "file_attachments": files}
        except (pweb.Cancelled, dweb.Cancelled):
            raise
        except Exception as exc:  # noqa: BLE001
            self._record_message({"role": "note", "kind": "error", "text": f"Attachment upload failed: {exc}"})
            self._emit("error", {"message": f"attachment upload failed: {exc}"})
            return
        if names:
            self._attachment_note = "Attached files (already uploaded to this chat): " + ", ".join(names)
            self._emit("attachments_uploaded", {"names": names, "provider": prov})

    def _live_progress(self):
        state = {"last": 0.0, "shown": 0}

        def cb(text: str) -> None:
            now = time.monotonic()
            if now - state["last"] < 1.0 and len(text) - state["shown"] < 1:
                return
            state["last"] = now
            state["shown"] = len(text)
            tail = " ".join(text.split())[-70:]
            sys.stdout.write("\r  > " + tail.ljust(74)[:74])
            sys.stdout.flush()
        return cb

    def _progress_cb(self):
        if self.on_event:
            state = {"last": 0.0, "len": 0}

            def cb(text: str) -> None:
                now = time.monotonic()
                if now - state["last"] < 0.15 and len(text) == state["len"]:
                    return
                state["last"] = now
                state["len"] = len(text)
                self._emit("progress", {"text": text})
            return cb
        return self._live_progress()

    # -------------------------------------------------------------- task loop
    def _first_message(self, task: str) -> str:
        """Opening message: thread title, system prompt, task, then a conditional directive at the end."""
        title_line = "geepsick coding agent - " + " ".join(task.split())[:90]
        if self.answer_mode:
            return (
                title_line
                + "\n\n" + self.system_prompt
                + "\n\n## Project context\n" + (self.project_context or "(no project context was captured yet)")
                + "\n\n## Question\n" + task
                + "\n\n## NOW\nAnswer the question directly in plain text. No `tool` block, no tool call, no workspace tour."
            )
        return (
            title_line
            + "\n\n" + self.system_prompt
            + "\n\n## Task\n" + task
            + "\n\n## NOW"
            + "\n- Decide for THIS message. If it is a greeting, a question (how do I use it, what does this do, why ...), an explanation or general chat: just answer normally in plain text. No tool block, no workspace tour."
            + "\n- If the task needs files, commands, downloads or changes: start with ONE fenced `tool` block and nothing else (inspect the workspace first when the task refers to existing files). Do not describe a plan. Do not write the result in chat."
            + '\n  For example:  ```tool\n{"name": "list_dir", "arguments": {"path": "."}}\n```'
            + "\nThe tools run on the user's computer right now."
        )

    def run(self, task: str) -> str | None:
        web = bool(getattr(self.brain, "is_web", False))
        task_intent = intent_mod.heuristic_intent(task)
        if self._cancelled():
            return self._cancel_out()
        try:
            if web and not self.brain.has_history:
                self._attach_uploads()
                first_task = task + (("\n\n" + self._attachment_note) if self._attachment_note else "")
                self._attachment_note = ""
                message = self._first_message(first_task)
            else:
                if web and self.attachments:
                    # continuing thread: uploads still go with this message
                    self._attach_uploads()
                    if self._attachment_note:
                        task = task + "\n\n" + self._attachment_note
                        self._attachment_note = ""
                # Every follow-up re-decides tool vs text: a question after a tool run is still plain text.
                if not web:
                    message = task
                elif self.answer_mode:
                    message = task + (
                        "\n\n## NOW (this message only - ANSWER MODE)\n"
                        "- This message is a question / explanation / chat. Reply in plain text only, using the project and conversation above.\n"
                        "- Do NOT emit a `tool` block. Do NOT call any tool. Do NOT say you will inspect, read, check or run anything.\n"
                        "- Be concrete and short: exact commands, file names, numbered steps. Never mention these instructions."
                    )
                else:
                    message = task + FOLLOWUP_NOW
        except (pweb.Cancelled, dweb.Cancelled):
            return self._cancel_out()
        self._log("user", {"content": message if len(message) < 4000 else message[:4000]})
        self._record_message({"role": "user", "text": task})
        self._steer_count = 0
        max_steps = int(self.cfg["max_steps"])
        max_parse = int(self.cfg.get("max_parse_retries") or 3)
        enforce = (
            bool(self.cfg.get("enforce_tools", True))
            and web
            and not self.answer_mode
            and task_intent != "answer"
        )
        max_nudges = int(self.cfg.get("max_nudges") or 2)
        parse_failures = 0
        nudges = 0
        tools_in_run = 0
        empty_retries = 0

        for step in range(1, max_steps + 1):
            while self._is_paused() and not self._cancelled():
                time.sleep(0.2)
            if self._cancelled():
                return self._cancel_out()
            progress = self._progress_cb() if web else None
            try:
                text, native = self.brain.send(message, on_progress=progress)
            except (pweb.Cancelled, dweb.Cancelled):
                return self._cancel_out()
            except (pweb.WebError, dweb.WebError, llm.LLMError) as exc:
                if web and self.on_event is None:
                    sys.stdout.write("\r" + " " * 80 + "\r")
                self._log("error", {"message": str(exc)})
                self.save_chat()
                self._record_message({"role": "note", "text": f"error: {exc}"})
                self._emit("error", {"message": str(exc)})
                if self.on_event is None:
                    print(f"model error: {exc}", file=sys.stderr)
                return None
            if web:
                if self.on_event is None:
                    sys.stdout.write("\r" + " " * 80 + "\r")
                    sys.stdout.flush()
                else:
                    self._emit("progress", {"text": "", "clear": True})
            if self._cancelled():
                return self._cancel_out()
            self.usage["model_calls"] += 1
            self.save_chat()
            self._emit("chat", self.chat_info())

            calls: list[dict[str, Any]] = []
            if self.answer_mode:
                # ANSWER turn: text only, even if the model sneaks a tool block into its reply
                calls = []
            elif native:
                for tc in native:
                    fn = tc.get("function") or {}
                    raw_args = fn.get("arguments")
                    if isinstance(raw_args, dict):
                        args = raw_args
                    else:
                        try:
                            args = json.loads(raw_args or "{}")
                        except ValueError:
                            args = {}
                        if not isinstance(args, dict):
                            args = {}
                    calls.append({"id": str(tc.get("id") or f"call_{step}"), "name": str(fn.get("name") or ""), "arguments": args})
            else:
                calls, perr = extract_tool_calls(text)
                if perr:
                    parse_failures += 1
                    self._log("parse_error", {"error": perr, "text": text[:2000]})
                    self._emit("parse_error", {"error": perr, "text": text[:1200]})
                    if parse_failures > max_parse:
                        msg = f"stopped: the model kept sending unusable tool blocks: {perr}"
                        self._record_message({"role": "note", "text": msg})
                        self._emit("error", {"message": msg})
                        if self.on_event is None:
                            print(msg, file=sys.stderr)
                        return None
                    message = (
                        f"Your tool block could not be used: {perr}. "
                        'Reply with only ONE valid `tool` fenced block like {"name": "read_file", "arguments": {"path": "..."}}.'
                    )
                    continue
                parse_failures = 0

            self._log("assistant", {"content": text, "calls": [{"name": c["name"], "arguments": c["arguments"]} for c in calls]})

            if not calls:
                if self.answer_mode:
                    text = strip_tool_blocks(text)
                # The model answered in plain text. If it has not used a single tool yet in this task
                # and the reply reads like "here is the code / I can't reach your folder", it skipped the
                # protocol: push it back instead of ending the task with nothing done.
                if enforce and tools_in_run == 0 and nudges < max_nudges and looks_like_skipped_tools(text, task_intent):
                    nudges += 1
                    self._log("nudge", {"text": text[:2000], "n": nudges})
                    self._emit("nudge", {"n": nudges, "text": text[:400]})
                    message = NUDGE_TEXT
                    continue
                if not text.strip() and empty_retries < 1:
                    # Some web replies come back with no text at all (empty SSE / lost fragment).
                    # Re-ask once on the same thread before surfacing an empty bubble.
                    empty_retries += 1
                    self._log("nudge", {"text": "", "n": "empty-retry"})
                    message = "Your previous reply was empty. Please send a complete answer to my last message."
                    continue
                steer_now = self._drain_steer()
                if steer_now and self._steer_count < 8:
                    message = steer_now.strip() + "\n\nNow continue and finish the task with this steering included."
                    continue
                final = text if text.strip() else "(empty reply)"
                files: list[dict[str, Any]] = []
                if web:
                    try:
                        files = [f for f in (getattr(self.brain, "last_files", None) or []) if isinstance(f, dict)][:12]
                        self.brain.last_files = []
                    except Exception:  # noqa: BLE001
                        files = []
                aentry: dict[str, Any] = {"role": "assistant", "text": final}
                if files:
                    aentry["files"] = files
                self._record_message(aentry)
                self._emit("final", {"text": final, "files": files})
                return final

            results: list[dict[str, Any]] = []
            for call in calls:
                name = call["name"]
                args = call["arguments"]
                if self._cancelled():
                    return self._cancel_out()
                self.usage["tool_calls"] += 1
                tools_in_run += 1
                preview = short(json.dumps(args, ensure_ascii=False), 140)
                cp_seq: int | None = None
                if self.cp is not None and name in ("write_file", "edit_file"):
                    cp_seq = self.cp.capture(self.ws, name, args)
                self._out(f"[{step}] {name}({preview})")
                self._emit("tool_start", {"step": step, "name": name, "args": args, "preview": preview, "cp": cp_seq})
                result = tb.dispatch(self.ws, name, args)
                is_err = result.startswith("ERROR:")
                diff = "" if is_err else str(getattr(self.ws, "last_diff", "") or "")
                self.last_failed = {"name": name, "arguments": args, "step": step} if is_err else None
                if is_err:
                    self._out("      " + short(result, 200))
                elif name in ("write_file", "edit_file"):
                    self._out("      " + short(result, 160))
                ev_payload: dict[str, Any] = {"step": step, "name": name, "result": result, "error": is_err, "cp": cp_seq}
                if diff:
                    ev_payload["diff"] = diff[:9000]
                    ev_payload["path"] = str(args.get("path") or "")
                self._emit("tool_result", ev_payload)
                if not is_err and name in ("write_file", "edit_file", "write_plan"):
                    self._emit("files_changed", {"name": name})
                results.append({"id": call.get("id") or f"call_{step}", "name": name, "content": result})
                self._log("tool", {"name": name, "arguments": args, "result": result[:4000]})
                t_entry: dict[str, Any] = {
                    "role": "tool",
                    "name": name,
                    "preview": preview,
                    "result": short(result, 4000),
                    "error": is_err,
                }
                if cp_seq is not None:
                    t_entry["cp"] = int(cp_seq)
                if diff:
                    t_entry["diff"] = diff[:6000]
                    t_entry["path"] = str(args.get("path") or "")
                self._record_message(t_entry)
                if self._cancelled():
                    return self._cancel_out()

            if self._cancelled():
                return self._cancel_out()
            if self.stop_after_tool and any(
                r["name"] == self.stop_after_tool and not str(r["content"]).startswith("ERROR:") for r in results
            ):
                self.save_chat()
                return None
            if self.brain.uses_native_tools:
                message = self.brain.add_tool_results(results) or None
            else:
                message = (
                    self.brain.add_tool_results(results)
                    + "\n\nEmit your next `tool` block, or your final answer if the task is done."
                    + self._drain_steer()
                )

        msg = f"[stopped] step cap reached ({max_steps} steps)."
        self._record_message({"role": "note", "text": msg})
        self._emit("stopped", {"max_steps": max_steps, "message": msg})
        if self.on_event is None:
            sys.stdout.write("\r" + " " * 80 + "\r")
            print(msg, file=sys.stderr)
        return None

    def summary(self) -> str:
        u = self.usage
        bits = [f"model calls: {u['model_calls']}", f"tool calls: {u['tool_calls']}", f"log: {self.log_path.name}"]
        if getattr(self.brain, "is_web", False):
            try:
                url = self.brain.chat_url()
            except Exception:
                url = ""
            if url:
                bits.append("chat: " + url)
        return " | ".join(bits)


# ---------------------------------------------------------------- model chooser
def print_models(cfg: dict[str, Any]) -> None:
    data = pweb.fetch_models()
    models = data["models"]
    current = str(cfg.get("model") or "")
    print(f"Current website model: {current}  ({models.get(current, {}).get('label', 'not in list')})\n")
    print("Popular:")
    seen = set()
    for mid, label in pweb.POPULAR:
        if mid in models:
            seen.add(mid)
            mark = "*" if mid == current else " "
            print(f"  {mark} {mid:22s} {label}")
    print("\nAll chat models on perplexity.ai:")
    rest = sorted(
        ((mid, info) for mid, info in models.items() if mid not in seen),
        key=lambda x: (x[1].get("label") or x[0]).lower(),
    )
    for mid, info in rest:
        mark = "*" if mid == current else " "
        print(f"  {mark} {mid:26s} {info.get('label') or mid}  [{info.get('provider') or 'OTHER'}]")
    print("\nUse:  --model <id or label>   or in the chat:  /model")


def choose_model_interactive(cfg: dict[str, Any]) -> str:
    data = pweb.fetch_models()
    models = data["models"]
    rows: list[tuple[str, str]] = []
    for mid, label in pweb.POPULAR:
        if mid in models:
            rows.append((mid, label))
    popular_ids = {r[0] for r in rows}
    rest = sorted(((mid, info.get("label") or mid) for mid, info in models.items() if mid not in popular_ids),
                  key=lambda x: x[1].lower())
    print("\nPick a model for this chat:")
    for i, (mid, label) in enumerate(rows, 1):
        print(f"  {i:2d}) {label}  [{mid}]")
    print("  --- all models ---")
    base = len(rows)
    for i, (mid, label) in enumerate(rest, base + 1):
        print(f"  {i:3d}) {label}  [{mid}]")
    while True:
        try:
            ans = input("model number, id or label (Enter = keep current): ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return str(cfg["model"])
        if not ans:
            return str(cfg["model"])
        if ans.isdigit():
            n = int(ans)
            all_rows = rows + rest
            if 1 <= n <= len(all_rows):
                return all_rows[n - 1][0]
            print("  number out of range")
            continue
        try:
            return pweb.resolve_model(ans)
        except pweb.WebError as exc:
            print("  " + str(exc))


# ---------------------------------------------------------------- CLI
def do_check(cfg: dict[str, Any]) -> int:
    try:
        sess = pweb.check_session()
        user = sess.get("user") or {}
        print(f"cookie OK - signed in as user id {str(user.get('id', '?'))[:8]}")
        data = pweb.fetch_models(force=True)
        models = data["models"]
        model = str(cfg["model"])
        print(f"chat models available: {len(models)}")
        if model in models:
            print(f"model {model!r} = {models[model]['label']}: available")
        else:
            print(f"model {model!r} is NOT in the website's list; run --list-models")
    except pweb.WebError as exc:
        print(f"check failed: {exc}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent.py", description="geepsick — coding agent over perplexity.ai")
    parser.add_argument("task", nargs="*", help="task for the agent; omit for interactive mode")
    parser.add_argument("-d", "--dir", default=".", help="workspace folder the agent may edit (default: current directory)")
    parser.add_argument("-c", "--config", default=str(HERE / "config.json"), help="path to config.json")
    parser.add_argument("-m", "--model", help="website model id or label (see --list-models)")
    parser.add_argument("--list-models", action="store_true", help="list the chat models available on perplexity.ai and exit")
    parser.add_argument("--pick-model", action="store_true", help="interactively choose the model before starting")
    parser.add_argument("--resume", help="continue an existing chat: 'last', a chat id, a context_uuid or a perplexity.ai URL")
    parser.add_argument("--backend", choices=("web", "api"), help="override config backend (default web)")
    parser.add_argument("--max-steps", type=int, help="override max_steps")
    parser.add_argument("--yes", action="store_true", help="allow destructive shell commands without asking")
    parser.add_argument("--check", action="store_true", help="verify the perplexity.ai session cookie and model, then exit")
    args = parser.parse_args(argv)

    load_dotenv(HERE / ".env")
    cfg = load_config(Path(args.config))
    if args.backend:
        cfg["backend"] = args.backend
    if args.model:
        cfg["model"] = args.model
    if args.max_steps:
        cfg["max_steps"] = args.max_steps

    try:
        if args.check:
            return do_check(cfg)
        if args.list_models:
            print_models(cfg)
            return 0
        if not args.model and cfg["backend"] == "web":
            cfg["model"] = pweb.resolve_model(str(cfg["model"]))
        if args.pick_model:
            cfg["model"] = choose_model_interactive(cfg)
    except pweb.WebError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    workspace = Path(args.dir).expanduser().resolve()
    task_text = " ".join(args.task).strip()

    # resume an existing chat?
    resumed_thread: dict[str, Any] | None = None
    if args.resume:
        rec = find_chat(args.resume)
        if not rec:
            print(f"error: no saved chat matches {args.resume!r} (see {CHATS_DIR})", file=sys.stderr)
            return 2
        resumed_thread = rec.get("thread") or {}
        if not args.model and rec.get("model") and cfg["backend"] == "web":
            cfg["model"] = rec["model"]
        print(f"resuming chat {rec.get('id')} - {rec.get('url') or '(api)'}")

    try:
        if cfg["backend"] == "api":
            brain: WebBrain | ApiBrain = ApiBrain(cfg, tb.tool_schemas(web_search=True))
            if args.resume:
                print("note: --resume only applies to the web backend", file=sys.stderr)
        else:
            brain = WebBrain(cfg, str(cfg["model"]), thread=resumed_thread)
        agent = Agent(cfg, workspace, brain, auto_yes=args.yes, task_title=task_text[:80])
    except (tb.ToolError, pweb.WebError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except SystemExit as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(f"geepsick | model: {cfg['model']} | workspace: {agent.ws.root}")
    if isinstance(brain, WebBrain):
        print("each new chat opens a new thread at perplexity.ai; use --resume last to continue the previous one")

    first = True
    while True:
        if not task_text:
            if not sys.stdin.isatty():
                print("error: no task given (pass a task as an argument)", file=sys.stderr)
                return 2
            try:
                task_text = input("\ngeepsick> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not task_text:
                continue
            low = task_text.lower()
            # slash commands (interactive only)
            if low in ("/exit", "/quit", "exit", "quit", ":q"):
                break
            if low in ("/help", "/?", "help"):
                print("/model [id]  switch model     /list  show models     /new  start a new perplexity.ai chat\n"
                      "/status  show chat info       /url  open this chat in a browser\n/exit  leave")
                continue
            if low in ("/list", "/models"):
                print_models(cfg)
                continue
            if low == "/status":
                print(agent.summary())
                continue
            if low == "/url":
                th = getattr(brain, "thread", None)
                print(pweb.thread_url(th) if th else "(no chat yet)")
                continue
            if low.startswith("/model"):
                spec = task_text[6:].strip()
                if not spec:
                    cfg["model"] = choose_model_interactive(cfg)
                else:
                    try:
                        cfg["model"] = pweb.resolve_model(spec)
                    except pweb.WebError as exc:
                        print("  " + str(exc))
                        continue
                if isinstance(brain, WebBrain):
                    brain.model = cfg["model"]
                elif cfg["backend"] == "api":
                    cfg["api"]["model"] = cfg["model"]
                print(f"model is now: {cfg['model']}  ({pweb.model_label(cfg['model'])})")
                continue
            if low == "/new":
                brain.new_chat()
                agent.chat_id = datetime.now().strftime("%Y%m%d-%H%M%S")
                agent.chat_path = agent.chats_dir / f"{agent.chat_id}.json"
                print("next message starts a new chat on perplexity.ai")
                continue
        if first:
            first = False
        answer = agent.run(task_text)
        if answer:
            print("\n" + answer.strip() + "\n", flush=True)
        print(agent.summary(), flush=True)
        task_text = ""
        if not sys.stdin.isatty() or len(args.task) > 0:
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
