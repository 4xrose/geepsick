#!/usr/bin/env python3
"""JSON-lines bridge between the geepsick desktop UI (Tauri) and the coding agent.

The UI writes one JSON object per line to this process's stdin:
    {"cmd": "init"}
    {"cmd": "run", "task": "...", "dir": "...", "model": "...", "auto_yes": false, "mode": "task"|"build"}
    {"cmd": "approve_plan", "approve": true}
    {"cmd": "cancel"}
    ...
and receives one JSON object per line on stdout:
    {"ev": "init", "models": [...], "model": "...", ...}
    {"ev": "agent", "kind": "tool_start", "payload": {...}}
    {"ev": "build", "kind": "plan", "payload": {...}}
    {"ev": "agent", "kind": "done", "payload": {"answer": "...", "info": {...}}}
It also serves the current workspace on http://127.0.0.1:<port>/ for the live preview pane.
Everything else that tries to print goes to stderr, so the protocol stays clean.
"""
from __future__ import annotations

import http.server
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from paths import HOME as STATE_HOME, default_workspace, is_resource_path  # noqa: E402


def _clean_workspace(d: Any) -> str:
    """An existing user folder that is not the app's bundled resource/_MEI dir."""
    s = str(d or "").strip()
    if s:
        try:
            p = Path(s).expanduser()
            if p.is_dir() and not is_resource_path(p):
                return str(p.resolve())
        except OSError:
            pass
    return str(default_workspace())

_PROTO_OUT = sys.stdout.buffer   # raw bytes: the protocol is UTF-8 regardless of the system code page
try:
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError, OSError):
    pass
sys.stdout = sys.stderr  # nothing but protocol lines may reach the real stdout

import agent as agent_mod  # noqa: E402
import apiserver  # noqa: E402
import build as build_mod  # noqa: E402
import checkpoints  # noqa: E402
import dweb  # noqa: E402
import features as feat  # noqa: E402
import intent as intent_mod  # noqa: E402
import pairhub  # noqa: E402
import pweb  # noqa: E402
import tools as tb  # noqa: E402

PREFS = STATE_HOME / "gui_prefs.json"
ENV_PATH = STATE_HOME / ".env"
PROFILES_DIR = STATE_HOME / "profiles"
SHARES_DIR = STATE_HOME / "shares"
PROVIDERS = ("perplexity", "deepseek")
TREE_SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".geepsick", ".next", ".cache"}
EVENT_LOG_LIMIT = 400
_EVENT_KINDS = {
    "agent", "build", "auth", "auth_sync", "resumed", "rewound", "history_synced", "sync_result",
    "steer_queued", "steer_applied", "shared", "exported", "artifact_saved", "options", "health",
    "chats", "run_started", "paused",
}


# ------------------------------------------------------------------ share page + provider history helpers
def _esc(s: Any) -> str:
    return (str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def _share_html(doc: dict[str, Any]) -> str:
    rows: list[str] = []
    for m in doc.get("messages") or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        if role == "user":
            rows.append('<div class="row user"><div class="bubble">' + _esc(m.get("text")).replace("\n", "<br>") + "</div></div>")
        elif role == "assistant":
            files = "".join(
                '<div class="file">&#128206; ' + _esc(f.get("name")) + "</div>"
                for f in (m.get("files") or []) if isinstance(f, dict) and f.get("name")
            )
            rows.append('<div class="row assistant"><div class="who">geepsick</div><div class="body">'
                        + _esc(m.get("text")).replace("\n", "<br>") + files + "</div></div>")
        elif role == "tool":
            rows.append('<div class="row tool">&#9881; ' + _esc(m.get("name")) + ' <span>' + _esc(m.get("preview")) + "</span></div>")
        elif role == "note" and m.get("text"):
            rows.append('<div class="row note">' + _esc(m.get("text")) + "</div>")
    style = (
        "body{margin:0;background:#0e1016;color:#e8eaf0;font:14px/1.6 system-ui,Segoe UI,sans-serif}"
        "header{position:sticky;top:0;background:rgba(14,16,22,.93);backdrop-filter:blur(6px);border-bottom:1px solid #232838;padding:12px 18px;display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}"
        "header b{font-size:15px}header span{color:#8a91a6;font-size:12px}"
        "main{max-width:760px;margin:0 auto;padding:18px 16px 40px;display:flex;flex-direction:column;gap:14px}"
        ".row.user{display:flex;justify-content:flex-end}.bubble{max-width:85%;padding:9px 13px;border-radius:13px;background:#2a3350;border:1px solid #3a4670;white-space:pre-wrap;word-break:break-word}"
        ".row.assistant{display:flex;flex-direction:column;gap:4px}.who{font-size:10.5px;letter-spacing:.6px;text-transform:uppercase;color:#7c8bff}.body{white-space:pre-wrap;word-break:break-word}"
        ".row.tool{font:11.5px ui-monospace,Consolas,monospace;color:#8a91a6;padding:4px 9px;border-radius:8px;background:#151925;border:1px solid #1f2434;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}"
        ".row.tool span{color:#5d6478}.row.note{font-size:12px;color:#b98a3c;padding:2px 6px}.file{font:11.5px ui-monospace,Consolas,monospace;color:#9fb0ff;margin-top:4px}"
        "footer{max-width:760px;margin:0 auto;padding:0 16px 40px;color:#5d6478;font-size:11px}"
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{_esc(doc.get("title") or "Shared chat")} · geepsick</title><style>{style}</style></head><body>'
        f'<header><b>{_esc(doc.get("title") or "Shared chat")}</b>'
        f'<span>read-only share · {_esc(doc.get("provider"))} / {_esc(doc.get("model"))} · {_esc(doc.get("created"))}</span></header>'
        f'<main>{"".join(rows) or "<div class=row>This chat has no messages yet.</div>"}</main>'
        '<footer>Shared from the geepsick desktop agent. Read-only; only reachable while this machine is serving the preview.</footer>'
        "</body></html>"
    )


_TASK_STRIP_RES = (
    re.compile(r"\n\s*Emit your next `tool` block, or your final answer if the task is done\."),
    re.compile(r"\n\s*USER STEERING - the user typed this while you were working[^\n]*"),
)


def _strip_task(text: str) -> str:
    t = text
    if "## Task\n" in t:
        t = t.split("## Task\n", 1)[1]
        if "\n\n## NOW" in t:
            t = t.split("\n\n## NOW", 1)[0]
    for rx in _TASK_STRIP_RES:
        t = rx.split(t)[0]
    return t.strip()


def _tool_entries_from_calls(calls: list[dict[str, Any]], out: list[dict[str, Any]], pending: list[int]) -> None:
    for c in calls:
        out.append({
            "role": "tool", "name": str(c.get("name") or ""),
            "preview": agent_mod.short(json.dumps(c.get("arguments") or {}, ensure_ascii=False), 140),
            "result": "(result not in provider history)", "error": False, "_fill": False,
        })
        pending.append(len(out) - 1)


def _fill_tool_entries(out: list[dict[str, Any]], pending: list[int], blocks: list[tuple[str, str]]) -> None:
    for name, body in blocks:
        body = re.split(r"\n\s*Emit your next", body)[0].strip()
        for ti in pending:
            if out[ti].get("_fill"):
                continue
            if name and out[ti].get("name") != name:
                continue
            out[ti]["result"] = body[:4000]
            out[ti]["error"] = body.startswith("ERROR:")
            out[ti]["_fill"] = True
            break


def _transcript_from_deepseek(hist: list[dict[str, Any]]) -> list[dict[str, Any]]:
    msgs = sorted([m for m in hist if isinstance(m, dict)],
                  key=lambda m: m.get("message_id") if isinstance(m.get("message_id"), int) else 0)
    out: list[dict[str, Any]] = []
    pending: list[int] = []
    for m in msgs:
        role = str(m.get("role") or "").upper()
        text, think = dweb._fragment_text(m)
        if not text and think:
            text = think
        if not str(text or "").strip():
            continue
        if role == "USER":
            if text.lstrip().startswith("TOOL RESULT"):
                blocks: list[tuple[str, str]] = []
                for blk in re.split(r"\n\n(?=TOOL RESULT \()", text.strip()):
                    head, _, body = blk.partition(":")
                    nm = head.split("(", 1)[1].rstrip(")") if "(" in head else ""
                    blocks.append((nm.strip(), body))
                _fill_tool_entries(out, pending, blocks)
                continue
            task = _strip_task(text)
            if task:
                out.append({"role": "user", "text": task})
            continue
        if role == "ASSISTANT":
            calls, _err = agent_mod.extract_tool_calls(text)
            if calls:
                _tool_entries_from_calls(calls, out, pending)
            elif text.strip():
                out.append({"role": "assistant", "text": text.strip()})
    for e in out:
        e.pop("_fill", None)
    return out


_SKIP_PPLX_QUERIES = {
    "continue.",
    "your previous reply was empty. please send a complete answer to my last message.",
}


def _transcript_from_perplexity(context_uuid: str) -> list[dict[str, Any]]:
    th = pweb._json_request("GET", "/rest/thread/" + context_uuid, timeout=40)
    entries = th.get("entries") if isinstance(th, dict) else None
    if not isinstance(entries, list):
        return []
    out: list[dict[str, Any]] = []
    pending: list[int] = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        q = str(e.get("query_str") or e.get("query") or "").strip()
        if not q:
            try:
                steps = json.loads(e.get("text") or "[]")
                if isinstance(steps, list) and steps and isinstance(steps[0], dict):
                    q = str((steps[0].get("content") or {}).get("query_str") or "").strip()
            except (ValueError, TypeError, AttributeError):
                q = ""
        if q:
            if q.lstrip().startswith("TOOL RESULT"):
                blocks: list[tuple[str, str]] = []
                for blk in re.split(r"\n\n(?=TOOL RESULT \()", q.lstrip()):
                    head, _, body = blk.partition(":")
                    nm = head.split("(", 1)[1].rstrip(")") if "(" in head else ""
                    blocks.append((nm.strip(), body))
                _fill_tool_entries(out, pending, blocks)
            else:
                low = q.lower()
                skip = low in _SKIP_PPLX_QUERIES or low.startswith("stop - you replied") or low.startswith("your tool block could not be used") or low.startswith("geepsick coding agent - ")
                if not skip:
                    task = _strip_task(q)
                    if task:
                        out.append({"role": "user", "text": task})
        ans = pweb._entry_answer(e)
        if ans:
            calls, _err = agent_mod.extract_tool_calls(ans)
            if calls:
                _tool_entries_from_calls(calls, out, pending)
            else:
                out.append({"role": "assistant", "text": ans.strip()})
    for e in out:
        e.pop("_fill", None)
    return out


# ------------------------------------------------------------------ cookie helpers
def normalize_pplx_cookie(raw: str) -> str:
    """Accept a bare session token, `name=value`, a full Cookie header, or a JSON cookie export."""
    s = (raw or "").strip().strip('"').strip("'")
    if not s:
        return ""
    if s.startswith("[") or s.startswith("{"):
        try:
            data = json.loads(s)
        except ValueError:
            data = None
        items = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
        for it in items:
            if isinstance(it, dict):
                name = str(it.get("name") or it.get("Name") or "").lower()
                val = str(it.get("value") or it.get("Value") or "")
                if "session-token" in name and val:
                    return val.strip()
        if isinstance(data, dict) and isinstance(data.get("value"), str) and data["value"].strip():
            return data["value"].strip()
        return ""
    s = s.splitlines()[0].strip() if "\n" in s and "session-token=" not in s else s
    if "session-token=" in s:
        tail = s.split("session-token=", 1)[1]
        return tail.split(";", 1)[0].strip().strip('"').strip("'")
    if s.lower().startswith("cookie:"):
        s = s.split(":", 1)[1].strip()
    if ";" in s:
        for part in s.split(";"):
            if "=" in part and "session" in part.split("=", 1)[0].lower():
                return part.split("=", 1)[1].strip()
    return s.strip()


def normalize_deepseek_token(raw: str) -> str:
    """Accept the bare userToken value, `Bearer …`, `Authorization: Bearer …`, or localStorage JSON."""
    s = (raw or "").strip().strip('"').strip("'")
    if not s:
        return ""
    if s.startswith("{") or s.startswith("["):
        try:
            data = json.loads(s)
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("value"), str):
            return data["value"].strip()
        if isinstance(data, list):
            for it in data:
                if isinstance(it, dict) and it.get("value"):
                    return str(it["value"]).strip()
    if "\n" in s:
        s = s.splitlines()[0].strip()
    if s.lower().startswith("authorization:"):
        s = s.split(":", 1)[1].strip()
    if s.lower().startswith("bearer "):
        s = s[7:].strip()
    return s.strip()


def write_env_value(key: str, value: str, path: Path | None = None) -> None:
    """Rewrite one KEY=VALUE line in the user's .env, keeping every other line."""
    target = path or ENV_PATH
    lines: list[str] = []
    if target.is_file():
        try:
            lines = target.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
    out: list[str] = []
    found = False
    for ln in lines:
        stripped = ln.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            if stripped.split("=", 1)[0].strip() == key:
                out.append(f"{key}={value}")
                found = True
                continue
        out.append(ln)
    if not found:
        out.append(f"{key}={value}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass


def check_provider_auth(provider: str) -> dict[str, Any]:
    """Live-verify one provider's stored session. Returns {ok, user, error}."""
    if provider == "deepseek":
        try:
            info = dweb.check_token()
            return {"ok": True, "user": str(info.get("email") or ""), "error": ""}
        except dweb.WebError as exc:
            return {"ok": False, "user": "", "error": str(exc)}
    try:
        sess = pweb.check_session()
        user = sess.get("user") or {}
        return {"ok": True, "user": str(user.get("email") or ""), "error": ""}
    except pweb.WebError as exc:
        return {"ok": False, "user": "", "error": str(exc)}


# ------------------------------------------------------------------ preview server
# Small script injected into served HTML pages so the UI (and the agent) can SEE runtime errors.
PREVIEW_INJECT = """<script>(function(){function send(m){try{parent.postMessage({__geepsick:'error',message:String(m).slice(0,300)},'*')}catch(e){}}window.addEventListener('error',function(e){if(!e||!e.message)return;send(e.message+(e.filename?' @ '+String(e.filename).split('/').pop()+':'+e.lineno:''))},true);window.addEventListener('unhandledrejection',function(e){var r=e&&e.reason;send('Unhandled rejection: '+(r&&(r.message||r)||r))});var oe=console.error;console.error=function(){try{send('console.error: '+Array.prototype.map.call(arguments,String).join(' '))}catch(e){}return oe.apply(console,arguments)}})();</script>"""


class _PreviewServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    workspace = HERE
    quiet = True


class _PreviewHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, **kwargs: Any):
        # called as (request, client_address, server); BaseHTTPRequestHandler sets self.server later
        directory = str(getattr(args[2], "workspace", HERE)) if len(args) > 2 else str(HERE)
        super().__init__(*args, directory=directory, **kwargs)

    def log_message(self, fmt: str, *args: Any) -> None:  # silence
        return

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        super().end_headers()

    def do_GET(self) -> None:  # noqa: N802
        raw_path = str(self.path or "")
        path_only = raw_path.split("?", 1)[0]
        if path_only.startswith("/__share/"):
            token = path_only[len("/__share/"):].strip("/")
            getter = getattr(self.server, "share_get", None)
            try:
                doc = getter(token) if callable(getter) else None
            except Exception:  # noqa: BLE001
                doc = None
            if doc is None:
                data = b"<h1>404</h1><p>This share link does not exist (or was removed).</p>"
                ctype = "text/html; charset=utf-8"
                code = 404
                body = data
            else:
                body = _share_html(doc).encode("utf-8")
                ctype = "text/html; charset=utf-8"
                code = 200
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return
        try:
            path = Path(self.translate_path(path_only))
            if path.is_dir():
                path = path / "index.html"
            if path.is_file() and path.suffix.lower() in (".html", ".htm"):
                html = path.read_text(encoding="utf-8", errors="replace")
                low = html.lower()
                idx = low.rfind("</head>")
                if idx >= 0:
                    html = html[:idx] + PREVIEW_INJECT + html[idx:]
                else:
                    html = PREVIEW_INJECT + html
                data = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
                return
        except (OSError, ValueError):
            pass
        super().do_GET()


def start_preview_server() -> tuple[_PreviewServer, int]:
    srv = _PreviewServer(("127.0.0.1", 0), _PreviewHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


def _tree(root: Path, max_nodes: int = 700, max_depth: int = 7) -> dict[str, Any]:
    counter = {"n": 0}

    def walk(d: Path, depth: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            entries = sorted(d.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return out
        for p in entries:
            if counter["n"] >= max_nodes:
                break
            if p.name in TREE_SKIP or p.name.startswith(".") and p.is_dir():
                continue
            rel = p.relative_to(root).as_posix()
            counter["n"] += 1
            if p.is_dir():
                out.append({"name": p.name, "path": rel, "type": "dir",
                            "children": walk(p, depth + 1) if depth < max_depth else []})
            else:
                try:
                    size = p.stat().st_size
                except OSError:
                    size = 0
                out.append({"name": p.name, "path": rel, "type": "file", "size": size})
        return out

    return {"name": root.name, "path": "", "type": "dir", "children": walk(root, 0)}


class Bridge:
    def __init__(self) -> None:
        agent_mod.load_dotenv(ENV_PATH)
        if HERE != STATE_HOME:
            agent_mod.load_dotenv(HERE / ".env")   # shipped defaults (never overrides the user's .env)
        cfg_path = STATE_HOME / "config.json"
        self.cfg = agent_mod.load_config(cfg_path if cfg_path.is_file() else HERE / "config.json")
        self.auth: dict[str, dict[str, Any]] = {
            "perplexity": {"ok": False, "user": "", "error": "", "checked": False},
            "deepseek": {"ok": False, "user": "", "error": "", "checked": False},
        }
        self.prefs: dict[str, Any] = {}
        if PREFS.is_file():
            try:
                data = json.loads(PREFS.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.prefs = data
            except (OSError, ValueError):
                self.prefs = {}
        self.options: dict[str, bool] = feat.normalize(self.prefs.get("options"))
        self.cfg["features"] = dict(self.options)
        pweb.BACKOFF_ENABLED = bool(self.options.get("backoff", True))
        dweb.BACKOFF_ENABLED = bool(self.options.get("backoff", True))
        self.profile = str(self.prefs.get("profile") or "default").strip() or "default"
        if self.profile != "default":
            self._load_profile_env(self.profile)
        self._event_seq = 0
        self._events: list[dict[str, Any]] = []
        provider = str(self.prefs.get("provider") or "perplexity").strip().lower()
        self.provider = provider if provider in PROVIDERS else "perplexity"
        per_provider = self.prefs.get("models_by_provider") or {}
        default_model = (per_provider.get(self.provider) if isinstance(per_provider, dict) else None)
        if self.provider == "deepseek":
            try:
                self.model = dweb.resolve_model(str(default_model or self.prefs.get("model") or dweb.MODELS[0]["id"]))
            except dweb.WebError:
                self.model = dweb.MODELS[0]["id"]
        else:
            self.model = str(default_model or self.prefs.get("model") or self.cfg.get("model") or "claude55sonnet")
        self.workspace = _clean_workspace(self.prefs.get("dir"))
        self.auto_yes = bool(self.prefs.get("auto_yes", False))
        fallback = self.prefs.get("fallback_models") or self.cfg.get("fallback_models") or []
        self.fallback_models = [str(m) for m in fallback if m]
        self.cfg["fallback_models"] = list(self.fallback_models)
        self.agent: agent_mod.Agent | None = None
        self.build_session: Any = None
        self._run_seq = 0
        self.busy = False
        self.cancel_requested = False
        self.preview_errors: list[str] = []
        self._send_lock = threading.Lock()
        self._confirm_lock = threading.Lock()
        self._confirms: dict[str, tuple[threading.Event, dict]] = {}
        self._approval: tuple[threading.Event, dict] | None = None
        self._approval_lock = threading.Lock()
        self.preview_srv, self.preview_port = start_preview_server()
        self.preview_srv.workspace = Path(self.workspace)
        self.preview_srv.share_get = self._share_get  # type: ignore[attr-defined]
        try:
            self.pair_hub: pairhub.PairHub | None = pairhub.start(self.apply_external_tokens)
        except OSError as exc:
            print(f"[pairhub] disabled: {exc}", file=sys.stderr)
            self.pair_hub = None
        self.api_enabled = bool(self.prefs.get("api_enabled", False))
        self.api_port = int(self.prefs.get("api_port") or apiserver.DEFAULT_PORT)
        self.api_key = self._api_ensure_key()
        self.api_error = ""
        self.api_srv: apiserver.ApiServer | None = None
        if self.api_enabled:
            self.start_api()

    # ------------------------------------------------------------ wire
    def send(self, **ev: Any) -> None:
        try:
            self._record_event(ev)
        except Exception:  # noqa: BLE001
            pass
        try:
            line = json.dumps(ev, ensure_ascii=False, default=str) + "\n"
            data = line.encode("utf-8", "replace")
        except (TypeError, ValueError):
            return
        with self._send_lock:
            try:
                _PROTO_OUT.write(data)
                _PROTO_OUT.flush()
            except (OSError, ValueError):
                pass

    def _record_event(self, ev: dict[str, Any]) -> None:
        """Keep a small ring buffer of protocol events for the /v1/events stream."""
        events = getattr(self, "_events", None)
        if events is None:
            return
        if str(ev.get("kind") or "") == "progress":
            return
        name = str(ev.get("ev") or "")
        if name not in _EVENT_KINDS:
            return
        payload = ev.get("payload")
        if isinstance(payload, dict):
            payload = {k: (v[:1500] if isinstance(v, str) and len(v) > 1500 else v) for k, v in payload.items()}
        self._event_seq += 1
        item: dict[str, Any] = {"seq": self._event_seq, "at": datetime.now().isoformat(timespec="seconds"), "event": name}
        if ev.get("kind"):
            item["kind"] = str(ev.get("kind"))
        if payload is not None:
            item["payload"] = payload
        for k in ("provider", "ok", "error", "user", "message", "path", "url", "text", "paused", "chat_id", "kind"):
            if k in ev and k not in ("payload", "kind", "ev"):
                item[k] = ev[k]
        self._events.append(item)
        if len(self._events) > EVENT_LOG_LIMIT:
            self._events = self._events[-EVENT_LOG_LIMIT:]

    def agent_event(self, kind: str, payload: dict[str, Any]) -> None:
        self.send(ev="agent", kind=kind, payload=payload)
        if kind == "error" and self._feature("health"):
            try:
                self._maybe_auto_fallback(str(payload.get("message") or ""))
            except Exception:  # noqa: BLE001
                pass

    def build_event(self, kind: str, payload: dict[str, Any]) -> None:
        if kind == "build_done":
            self.busy = False   # free the bridge before the UI hears "done" and reacts instantly
        self.send(ev="build", kind=kind, payload=payload)

    def _set_workspace(self, d: str) -> None:
        new_ws = _clean_workspace(d)
        if new_ws != self.workspace:
            self.agent = None   # next run builds a fresh agent rooted in the new folder
        self.workspace = new_ws
        self.preview_srv.workspace = Path(self.workspace)
        self.preview_errors = []

    # ------------------------------------------------------------ feature toggles / profiles
    def _feature(self, key: str) -> bool:
        return bool(getattr(self, "options", {}).get(key, feat.DEFAULTS.get(key, True)))

    def _apply_options(self) -> None:
        """Push the current options into cfg, the pweb/dweb modules and the live agent/workspace."""
        self.cfg["features"] = dict(self.options)
        pweb.BACKOFF_ENABLED = bool(self.options.get("backoff", True))
        dweb.BACKOFF_ENABLED = bool(self.options.get("backoff", True))
        a = self.agent
        if a is not None:
            a.features = dict(self.options)
            a.cfg["features"] = dict(self.options)
            a.ws.capture_diff = bool(self.options.get("diffs", True))
            a.ws.guard_ignore = bool(self.options.get("ignore", True))
            if self.options.get("checkpoints", True):
                if getattr(a, "cp", None) is None:
                    a.cp = checkpoints.Checkpointer(a.chat_id)
                else:
                    a.cp.chat_id = a.chat_id
            else:
                a.cp = None

    def _profile_path(self, name: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_. -]+", "_", str(name or "default")).strip(" .") or "default"
        if safe.lower() == "default":
            return ENV_PATH
        return PROFILES_DIR / f"{safe}.env"

    def _active_env_path(self) -> Path:
        if self.options.get("profiles", True) and self.profile and self.profile != "default":
            return self._profile_path(self.profile)
        return ENV_PATH

    def _load_profile_env(self, name: str) -> None:
        """Apply a saved profile's tokens into os.environ (never prints them)."""
        if not self.options.get("profiles", True):
            return
        if str(name or "default").lower() == "default":
            return
        p = self._profile_path(name)
        if not p.is_file():
            return
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if not v:
                continue
            if k == "PPLX_SESSION":
                os.environ.pop("PPLX_COOKIE", None)
                os.environ["PPLX_SESSION"] = v
            elif k == "PPLX_COOKIE":
                if not os.environ.get("PPLX_SESSION"):
                    os.environ["PPLX_COOKIE"] = v
            elif k == "DEEPSEEK_TOKEN":
                os.environ["DEEPSEEK_TOKEN"] = v

    def _share_get(self, token: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[0-9a-f]{16,64}", str(token or "")):
            return None
        p = SHARES_DIR / f"{token}.json"
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return doc if isinstance(doc, dict) else None

    def _chat_file(self, chat_id: str) -> Path | None:
        cid = re.sub(r"[^A-Za-z0-9_.-]+", "", str(chat_id or ""))
        if not cid:
            return None
        p = agent_mod.CHATS_DIR / f"{cid}.json"
        return p if p.is_file() else None

    def _active_chat_record(self) -> tuple[dict[str, Any] | None, Path | None]:
        """The chat currently open in the UI (falls back to the newest saved chat)."""
        if self.agent is not None and self.agent.chat_path.is_file():
            try:
                rec = json.loads(self.agent.chat_path.read_text(encoding="utf-8"))
                if isinstance(rec, dict):
                    return rec, self.agent.chat_path
            except (OSError, ValueError):
                pass
        rec = agent_mod.find_chat("last")
        if rec:
            p = agent_mod.CHATS_DIR / f"{rec.get('id')}.json"
            return rec, (p if p.is_file() else None)
        return None, None

    def _chat_record_for(self, msg: dict[str, Any]) -> tuple[dict[str, Any] | None, Path | None]:
        """Resolve the chat a command targets: explicit chat_id when given, else the open chat.

        An explicit empty chat_id means "no chat is open yet" (never fall back to an unrelated chat).
        """
        if "chat_id" in msg:
            cid = str(msg.get("chat_id") or "").strip()
            p = self._chat_file(cid) if cid else None
            if p is None:
                return None, None
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                rec = None
            return (rec, p) if isinstance(rec, dict) else (None, None)
        return self._active_chat_record()

    def _maybe_auto_fallback(self, err: str) -> None:
        """When a run died on an auth error, re-check both sessions and auto-switch if the other works."""
        low = str(err or "").lower()
        authish = any(k in low for k in ("session", "signed in", "cookie", "token", "unauthorized", "401", "403", "rejected", "expired", "login"))
        if not authish:
            return
        prov = self.provider
        res = check_provider_auth(prov)
        res["checked"] = True
        self.auth[prov] = res
        if res.get("ok"):
            self.send(ev="auth", auth=self.auth, provider=self.provider, ext=self.ext_state())
            return
        other = "deepseek" if prov == "perplexity" else "perplexity"
        other_res = check_provider_auth(other)
        other_res["checked"] = True
        self.auth[other] = other_res
        if other_res.get("ok") and self._auto_fallback():
            self.send(ev="auth", auth=self.auth, provider=self.provider, ext=self.ext_state())
            self.send(ev="provider", provider=self.provider, models=[], model=self.model, fallback=[], user=other_res.get("user") or "", error="")
            self.send(ev="toast", kind="warn",
                      message=f"{prov.title()} session looks expired — auto-switched to {self.provider.title()}. The next task will use it.", ms=6500)

    def save_prefs(self) -> None:
        by_provider = self.prefs.get("models_by_provider")
        if not isinstance(by_provider, dict):
            by_provider = {}
        by_provider[self.provider] = self.model
        self.prefs.update({
            "dir": self.workspace, "model": self.model, "provider": self.provider, "auto_yes": self.auto_yes,
            "fallback_models": list(self.fallback_models), "models_by_provider": by_provider,
            "api_enabled": bool(getattr(self, "api_enabled", False)),
            "api_port": int(getattr(self, "api_port", apiserver.DEFAULT_PORT)),
            "api_key": str(getattr(self, "api_key", "")),
            "options": dict(getattr(self, "options", {})),
            "profile": str(getattr(self, "profile", "default") or "default"),
        })
        try:
            PREFS.write_text(json.dumps(self.prefs, indent=1), encoding="utf-8")
        except OSError:
            pass

    # ------------------------------------------------------------ models / session
    def _models_for_provider(self, provider: str, refresh: bool = False) -> dict[str, Any]:
        if provider == "deepseek":
            ids = [m["id"] for m in dweb.MODELS]
            return {"models": [dict(m) for m in dweb.MODELS], "model": self.model if self.model in ids else ids[0]}
        data = pweb.fetch_models(force=refresh)
        models = data["models"]
        model = self.model
        if model not in models:
            try:
                model = pweb.resolve_model(model)
            except pweb.WebError:
                if models:
                    model = sorted(models, key=lambda m: (models[m].get("label") or m).lower())[0]
        lst = [
            {"id": mid, "label": info.get("label") or mid, "provider": info.get("provider") or ""}
            for mid, info in models.items()
        ]
        lst.sort(key=lambda m: m["label"].lower())
        return {"models": lst, "model": model}

    def models_payload(self, refresh: bool = False) -> dict[str, Any]:
        payload = self._models_for_provider(self.provider, refresh)
        self.model = payload["model"]
        return {"models": payload["models"], "model": self.model, "provider": self.provider,
                "fallback": list(self.fallback_models) if self.provider == "perplexity" else []}

    # ------------------------------------------------------------ auth
    def check_auth_all(self) -> dict[str, dict[str, Any]]:
        """Verify both stored sessions concurrently; cache the result on self.auth."""
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = {p: pool.submit(check_provider_auth, p) for p in PROVIDERS}
            for p, fut in futs.items():
                try:
                    res = fut.result(timeout=45)
                except Exception as exc:  # noqa: BLE001
                    res = {"ok": False, "user": "", "error": f"{type(exc).__name__}: {exc}"}
                res["checked"] = True
                self.auth[p] = res
        return self.auth

    def _auto_fallback(self) -> bool:
        """If the selected provider is dead and the other one works, switch to it. Returns True if switched."""
        other = "deepseek" if self.provider == "perplexity" else "perplexity"
        if self.auth[self.provider]["ok"] or not self.auth[other]["ok"]:
            return False
        self.provider = other
        if other == "deepseek":
            try:
                self.model = dweb.resolve_model(str((self.prefs.get("models_by_provider") or {}).get("deepseek") or dweb.MODELS[0]["id"]))
            except dweb.WebError:
                self.model = dweb.MODELS[0]["id"]
        else:
            saved = (self.prefs.get("models_by_provider") or {}).get("perplexity") if isinstance(self.prefs.get("models_by_provider"), dict) else None
            try:
                self.model = pweb.resolve_model(str(saved or self.cfg.get("model") or "claudefable52"))
            except pweb.WebError:
                self.model = str(saved or self.cfg.get("model") or "claudefable52")
        self.cfg["model"] = self.model
        self.agent = None
        self.save_prefs()
        return True

    def cmd_check_auth(self, _msg: dict[str, Any]) -> None:
        self.send(ev="auth", auth=self.check_auth_all(), provider=self.provider, ext=self.ext_state())

    def ext_state(self) -> dict[str, Any]:
        """Pairing-hub snapshot for the UI (paired, port, last_sync)."""
        if self.pair_hub is None:
            return {"paired": False, "port": 0, "last_sync": None}
        return self.pair_hub.snapshot()

    def _save_provider_token(self, prov: str, raw: str) -> dict[str, Any]:
        """Normalize, live-verify and persist one provider token. Returns {ok, user, error, checked}."""
        if prov == "deepseek":
            tok = normalize_deepseek_token(raw)
            if not tok:
                return {"ok": False, "user": "", "error": "Paste the DeepSeek userToken value first.", "checked": True}
            prev = os.environ.get("DEEPSEEK_TOKEN")
            os.environ["DEEPSEEK_TOKEN"] = tok
            res = check_provider_auth("deepseek")
            if not res["ok"]:
                if prev is None:
                    os.environ.pop("DEEPSEEK_TOKEN", None)
                else:
                    os.environ["DEEPSEEK_TOKEN"] = prev
                res["error"] = "DeepSeek rejected that token: " + (res["error"] or "invalid")
                return res
            write_env_value("DEEPSEEK_TOKEN", tok, self._active_env_path())
        else:
            tok = normalize_pplx_cookie(raw)
            if not tok:
                return {"ok": False, "user": "", "error": "Paste the Perplexity session cookie first.", "checked": True}
            prev_tok = os.environ.get("PPLX_SESSION")
            prev_cookie = os.environ.get("PPLX_COOKIE")
            os.environ["PPLX_SESSION"] = tok
            os.environ.pop("PPLX_COOKIE", None)
            res = check_provider_auth("perplexity")
            if not res["ok"]:
                if prev_tok is None:
                    os.environ.pop("PPLX_SESSION", None)
                else:
                    os.environ["PPLX_SESSION"] = prev_tok
                if prev_cookie is not None:
                    os.environ["PPLX_COOKIE"] = prev_cookie
                res["error"] = "Perplexity rejected that cookie: " + (res["error"] or "not signed in")
                return res
            write_env_value("PPLX_SESSION", tok, self._active_env_path())
        res["checked"] = True
        self.auth[prov] = res
        return res

    def cmd_set_cookie(self, msg: dict[str, Any]) -> None:
        prov = str(msg.get("provider") or "perplexity").strip().lower()
        if prov not in PROVIDERS:
            self.send(ev="cookie_result", provider=prov, ok=False, user="", error=f"unknown provider: {prov}")
            return
        res = self._save_provider_token(prov, str(msg.get("value") or ""))
        if not res["ok"]:
            self.send(ev="cookie_result", provider=prov, ok=False, user="", error=res["error"])
            return
        self.send(ev="cookie_result", provider=prov, ok=True, user=res["user"], error="")
        self.send(ev="auth", auth=self.auth, provider=self.provider, ext=self.ext_state())
        if prov == self.provider:
            try:
                payload = self.models_payload(refresh=False)
            except (pweb.WebError, dweb.WebError):
                payload = None
            if payload is not None:
                self.send(ev="provider", provider=self.provider, models=payload["models"], model=payload["model"],
                          fallback=payload["fallback"], user=res["user"], error="")

    def apply_external_tokens(self, tokens: dict[str, str]) -> dict[str, dict[str, Any]]:
        """Called from the pairing hub when the browser extension pushes fresh cookies.

        Verifies each provider live, writes .env on success, updates the cached auth state
        and tells the UI so the session dot/modals refresh without a restart.
        """
        results: dict[str, dict[str, Any]] = {}
        for prov in PROVIDERS:
            raw = tokens.get(prov)
            if not raw:
                continue
            res = self._save_provider_token(prov, raw)
            results[prov] = {"ok": bool(res["ok"]), "user": str(res.get("user") or ""),
                             "error": str(res.get("error") or "")}
            self.send(ev="auth_sync", provider=prov, ok=bool(res["ok"]), user=results[prov]["user"],
                      error=results[prov]["error"], source="chrome-extension", at=datetime.now().isoformat(timespec="seconds"))
        if results:
            if self.pair_hub is not None:
                # record before emitting so the auth event carries the fresh last_sync
                self.pair_hub.record_sync({"at": time.time(), "trigger": "", "results": results})
            self.send(ev="auth", auth=self.auth, provider=self.provider, ext=self.ext_state())
            for prov, res in results.items():
                if prov == self.provider and res["ok"]:
                    try:
                        payload = self.models_payload(refresh=False)
                    except (pweb.WebError, dweb.WebError):
                        payload = None
                    if payload is not None:
                        self.send(ev="provider", provider=self.provider, models=payload["models"],
                                  model=payload["model"], fallback=payload["fallback"],
                                  user=res["user"], error="")
        return results

    def session_user(self) -> tuple[str, str]:
        if self.provider == "deepseek":
            try:
                info = dweb.check_token()
                return str(info.get("email") or ""), ""
            except dweb.WebError as exc:
                return "", str(exc)
        try:
            sess = pweb.check_session()
            user = sess.get("user") or {}
            return str(user.get("email") or ""), ""
        except pweb.WebError as exc:
            return "", str(exc)

    def chats_list(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        d = agent_mod.CHATS_DIR
        if not d.is_dir():
            return out
        for f in sorted(d.glob("*.json"), reverse=True)[:80]:
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(rec, dict):
                continue
            out.append({
                "id": str(rec.get("id") or f.stem),
                "title": str(rec.get("title") or "(untitled)"),
                "model": str(rec.get("model") or ""),
                "provider": str(rec.get("provider") or "perplexity"),
                "updated": str(rec.get("updated") or ""),
                "url": str(rec.get("url") or ""),
                "workspace": str(rec.get("workspace") or ""),
                "active": bool(self.agent and self.agent.chat_id == (rec.get("id") or f.stem)),
                "has_thread": bool(rec.get("thread")),
                "pinned": bool(rec.get("pinned")),
                "archived": bool(rec.get("archived")),
                "tokens": int(rec.get("tokens") or 0),
            })
        out.sort(key=lambda c: c["id"], reverse=True)
        out.sort(key=lambda c: 0 if c.get("pinned") else 1)
        return out

    def build_state_payload(self) -> dict[str, Any] | None:
        try:
            p = Path(self.workspace) / ".geepsick" / "state.json"
            if p.is_file():
                st = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(st, dict) and isinstance(st.get("milestones"), list):
                    return {"title": st.get("title"), "spec": st.get("spec"), "milestones": st["milestones"],
                            "done": bool(st.get("done"))}
        except (OSError, ValueError):
            pass
        return None

    # ------------------------------------------------------------ agent plumbing
    def _confirm_from_ui(self, command: str) -> bool:
        cid = datetime.now().strftime("%H%M%S%f")
        ev = threading.Event()
        box = {"ok": False}
        with self._confirm_lock:
            self._confirms[cid] = (ev, box)
        self.agent_event("confirm", {"id": cid, "command": command})
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            if ev.wait(0.25):
                break
            if self.cancel_requested:
                break
        with self._confirm_lock:
            self._confirms.pop(cid, None)
        self.agent_event("confirm_closed", {"id": cid})
        if self.cancel_requested:
            return False
        return bool(box.get("ok"))

    def _request_approval(self, state: dict[str, Any]) -> bool:
        """Block the build worker until the UI approves (or auto-approve is on / cancelled)."""
        if self.auto_yes:
            return True
        ev = threading.Event()
        box = {"ok": False}
        with self._approval_lock:
            self._approval = (ev, box)
        while not ev.wait(0.3):
            if self.cancel_requested:
                with self._approval_lock:
                    self._approval = None
                return False
        with self._approval_lock:
            self._approval = None
        return bool(box.get("ok"))

    def _make_agent(self, workspace: Path, thread: dict[str, Any] | None,
                    provider: str | None = None) -> agent_mod.Agent:
        prov = (provider or self.provider or "perplexity").lower()
        if prov == "deepseek":
            brain: Any = agent_mod.DSBrain(self.cfg, self.model, thread or None)
        else:
            brain = agent_mod.WebBrain(self.cfg, self.model, thread or None)
        return agent_mod.Agent(
            self.cfg, workspace, brain, auto_yes=self.auto_yes,
            on_event=self.agent_event, confirm=self._confirm_from_ui,
        )

    def _agent_provider(self, agent: agent_mod.Agent | None) -> str:
        if agent is None:
            return ""
        return "deepseek" if isinstance(agent.brain, agent_mod.DSBrain) else (
            "perplexity" if isinstance(agent.brain, agent_mod.WebBrain) else "")

    def _ensure_agent(self, workspace: Path) -> agent_mod.Agent:
        if (
            self.agent is not None
            and self._agent_provider(self.agent) == self.provider
            and self.agent.ws.root == workspace
        ):
            self.agent.brain.model = self.model
            self.agent.auto_yes = self.auto_yes
            return self.agent
        self.agent = self._make_agent(workspace, None)
        return self.agent

    def _emit_chats(self) -> None:
        self.send(ev="chats", chats=self.chats_list())

    # ------------------------------------------------------------ commands
    def cmd_init(self, _msg: dict[str, Any]) -> None:
        auth = self.check_auth_all()
        fallback_used = self._auto_fallback()
        cur = auth[self.provider]
        email, err = cur["user"], cur["error"]
        try:
            payload = self.models_payload(refresh=False)
        except (pweb.WebError, dweb.WebError) as exc:
            err = err or str(exc)
            payload = {"models": [], "model": self.model, "fallback": list(self.fallback_models) if self.provider == "perplexity" else []}
        self.send(
            ev="init", user=email, error=err, model=payload["model"], models=payload["models"],
            provider=self.provider, fallback=payload["fallback"], dir=self.workspace, auto_yes=self.auto_yes,
            agent_dir=str(STATE_HOME), preview_port=self.preview_port, chats=self.chats_list(),
            build=self.build_state_payload(), auth=auth, fallback_to_deepseek=fallback_used,
            ext=self.ext_state(), api=self.api_state(), options=dict(self.options),
        )

    def cmd_list_models(self, msg: dict[str, Any]) -> None:
        try:
            payload = self.models_payload(refresh=bool(msg.get("refresh")))
            self.send(ev="models", **payload)
        except (pweb.WebError, dweb.WebError) as exc:
            self.send(ev="toast", kind="error", message=str(exc))

    def cmd_set_model(self, msg: dict[str, Any]) -> None:
        spec = str(msg.get("model") or "").strip()
        try:
            mid = dweb.resolve_model(spec) if self.provider == "deepseek" else pweb.resolve_model(spec)
        except (pweb.WebError, dweb.WebError) as exc:
            self.send(ev="toast", kind="error", message=str(exc))
            return
        self.model = mid
        self.cfg["model"] = mid
        if self.agent is not None and self._agent_provider(self.agent) == self.provider:
            self.agent.brain.model = mid
        self.save_prefs()
        self.send(ev="model", model=mid)

    def cmd_set_provider(self, msg: dict[str, Any]) -> None:
        if self.busy:
            self.send(ev="toast", kind="warn", message="A task is still running. Stop it first.")
            return
        prov = str(msg.get("provider") or "").strip().lower()
        if prov not in PROVIDERS:
            self.send(ev="toast", kind="warn", message=f"unknown provider: {prov}")
            return
        if prov == self.provider:
            return
        self.provider = prov
        # restore the last model used with this provider
        by_provider = self.prefs.get("models_by_provider")
        saved = by_provider.get(prov) if isinstance(by_provider, dict) else None
        if prov == "deepseek":
            try:
                self.model = dweb.resolve_model(str(saved or dweb.MODELS[0]["id"]))
            except dweb.WebError:
                self.model = dweb.MODELS[0]["id"]
            self.agent = None
        else:
            self.model = str(saved or self.cfg.get("model") or "claude55sonnet")
            try:
                self.model = pweb.resolve_model(self.model)
            except pweb.WebError:
                self.model = "claude55sonnet"
            self.agent = None
        self.cfg["model"] = self.model
        self.save_prefs()
        email, err = self.session_user()
        try:
            payload = self.models_payload(refresh=False)
        except (pweb.WebError, dweb.WebError) as exc:
            err = err or str(exc)
            payload = {"models": [], "model": self.model, "fallback": []}
        self.send(ev="provider", provider=self.provider, models=payload["models"], model=payload["model"],
                  fallback=payload["fallback"], user=email, error=err)

    def cmd_set_fallback(self, msg: dict[str, Any]) -> None:
        models = msg.get("models")
        if not isinstance(models, list):
            return
        clean: list[str] = []
        for m in models:
            if isinstance(m, str) and m.strip() and m not in clean:
                clean.append(m.strip())
        self.fallback_models = clean[:8]
        self.cfg["fallback_models"] = list(self.fallback_models)
        self.save_prefs()
        self.send(ev="fallback", fallback=list(self.fallback_models))

    def cmd_set_dir(self, msg: dict[str, Any]) -> None:
        self._set_workspace(str(msg.get("dir") or "").strip())
        self.save_prefs()
        self.send(ev="dir", dir=self.workspace, preview_port=self.preview_port, build=self.build_state_payload())
        self._emit_chats()

    def cmd_set_auto(self, msg: dict[str, Any]) -> None:
        self.auto_yes = bool(msg.get("auto_yes"))
        if self.agent is not None:
            self.agent.auto_yes = self.auto_yes
        self.save_prefs()
        self.send(ev="auto", auto_yes=self.auto_yes)

    # ------------------------------------------------------------ local OpenAI-compatible API
    def _api_ensure_key(self) -> str:
        k = str(self.prefs.get("api_key") or "").strip()
        if len(k) < 24:
            k = secrets.token_hex(24)
            self.prefs["api_key"] = k
        return k

    def api_state(self) -> dict[str, Any]:
        running = self.api_srv is not None
        return {
            "enabled": running,
            "want": bool(self.api_enabled),
            "port": int(self.api_port),
            "key": self.api_key,
            "base_url": f"http://127.0.0.1:{int(self.api_port)}/v1",
            "error": self.api_error,
        }

    def _api_models(self) -> list[dict[str, Any]]:
        created = int(time.time())
        out: list[dict[str, Any]] = []
        seen: set[str] = set()

        def add(mid: str, owner: str, label: str = "") -> None:
            if not mid or mid in seen:
                return
            seen.add(mid)
            item: dict[str, Any] = {"id": mid, "object": "model", "created": created, "owned_by": owner}
            if label:
                item["label"] = label
            out.append(item)

        # current model first so clients that pick data[0] get the live default
        add(self.model, self.provider, "current")
        try:
            data = pweb.fetch_models(force=False)
            raw = data.get("models") if isinstance(data, dict) else None
            if isinstance(raw, dict):
                for mid, info in raw.items():
                    info = info if isinstance(info, dict) else {}
                    if mid and mid != "auto":
                        add(str(mid), "perplexity", str(info.get("label") or ""))
        except Exception:  # noqa: BLE001
            pass
        for m in dweb.MODELS:
            add(str(m.get("id") or ""), "deepseek", str(m.get("label") or ""))
        add("auto", "geepsick", "current selected model")
        return out

    def _api_route(self, spec: str) -> tuple[str, str]:
        s = (spec or "").strip()
        low = s.lower()
        if not s or low in ("auto", "geepsick", "geepsick-auto"):
            return self.provider, self.model
        for pref in ("perplexity/", "pplx/"):
            if low.startswith(pref):
                return "perplexity", pweb.resolve_model(s[len(pref):])
        if low.startswith("deepseek/"):
            return "deepseek", dweb.resolve_model(s[len("deepseek/"):])
        ds_ids = [str(m.get("id") or "").lower() for m in dweb.MODELS]
        if low in ds_ids or low.startswith("deepseek"):
            try:
                return "deepseek", dweb.resolve_model(s)
            except dweb.WebError:
                pass
        try:
            return "perplexity", pweb.resolve_model(s)
        except pweb.WebError as exc:
            raise ValueError(str(exc)) from exc

    def _api_ask(self, provider: str, model: str, prompt: str,
                 on_progress: Any, timeout: int) -> dict[str, Any]:
        if provider == "deepseek":
            return dweb.ask(prompt, model=model, timeout=timeout, on_progress=on_progress)
        return pweb.ask(prompt, model=model, timeout=timeout, on_progress=on_progress)

    def stop_api(self) -> None:
        srv, self.api_srv = self.api_srv, None
        apiserver.stop(srv)

    def start_api(self) -> None:
        self.stop_api()
        self.api_error = ""
        try:
            self.api_srv = apiserver.start(self.api_port, self.api_key, self._api_route, self._api_ask,
                                           self._api_models, extra_cb=self._api_sessions)
        except OSError as exc:
            self.api_error = f"port {self.api_port} unavailable: {exc}"
            print(f"[api] {self.api_error}", file=sys.stderr)

    def cmd_toggle_api(self, msg: dict[str, Any]) -> None:
        want = bool(msg.get("enabled"))
        if "port" in msg:
            try:
                port = int(msg.get("port") or 0)
            except (TypeError, ValueError):
                port = 0
            if port and 1024 <= port <= 65535 and port != self.api_port:
                self.api_port = port
                self.stop_api()
        self.api_enabled = want
        if want:
            self.start_api()
        else:
            self.stop_api()
        self.save_prefs()
        self.send(ev="api", api=self.api_state())

    def cmd_regen_api_key(self, _msg: dict[str, Any]) -> None:
        self.prefs["api_key"] = secrets.token_hex(24)
        self.api_key = self._api_ensure_key()
        if self.api_srv is not None:
            self.start_api()
        self.save_prefs()
        self.send(ev="api", api=self.api_state())

    def cmd_list_chats(self, _msg: dict[str, Any]) -> None:
        self._emit_chats()

    def cmd_list_files(self, _msg: dict[str, Any]) -> None:
        try:
            ws = Path(self.workspace)
            tree = _tree(ws) if ws.is_dir() else {"name": "", "path": "", "type": "dir", "children": []}
        except OSError as exc:
            tree = {"name": "", "path": "", "type": "dir", "children": [], "error": str(exc)}
        self.send(ev="files", tree=tree, dir=self.workspace)

    def cmd_import_paths(self, msg: dict[str, Any]) -> None:
        paths = msg.get("paths")
        if not isinstance(paths, list):
            return
        ws = Path(self.workspace).resolve()
        out: list[str] = []
        att = ws / "attachments"
        for raw in paths[:20]:
            try:
                p = Path(str(raw)).expanduser().resolve()
            except OSError:
                continue
            if not p.exists():
                continue
            try:
                rel = p.relative_to(ws).as_posix()
                out.append(rel)
                continue
            except ValueError:
                pass
            if p.is_dir():
                continue
            try:
                att.mkdir(exist_ok=True)
                dest = att / p.name
                stem, suf = p.stem, p.suffix
                i = 2
                while dest.exists():
                    dest = att / f"{stem}-{i}{suf}"
                    i += 1
                shutil.copy2(p, dest)
                out.append(dest.relative_to(ws).as_posix())
            except OSError:
                continue
        self.send(ev="imported", paths=out)
        if out:
            self.send(ev="files_dirty")

    def cmd_preview_errors(self, msg: dict[str, Any]) -> None:
        errs = msg.get("errors")
        if isinstance(errs, list):
            self.preview_errors = [str(e)[:400] for e in errs[:20]]
        else:
            self.preview_errors = []

    def cmd_new_chat(self, _msg: dict[str, Any]) -> None:
        if self.busy:
            self.send(ev="toast", kind="warn", message="A task is still running. Stop it first.")
            return
        if self.agent is not None:
            self.agent.brain.new_chat()
            self.agent.chat_id = datetime.now().strftime("%Y%m%d-%H%M%S")
            self.agent.chat_path = self.agent.chats_dir / f"{self.agent.chat_id}.json"
            self.agent.task_title = ""
            self.agent.transcript = []
            self.agent.usage = {"model_calls": 0, "tool_calls": 0, "tokens": 0}
            self.agent.paused = False
            self.agent.cancel_requested = False
            self.agent.pending_steer = []
            self.agent.attachments = []
            if self.agent.cp is not None:
                self.agent.cp = checkpoints.Checkpointer(self.agent.chat_id)
            info = self.agent.chat_info()
        else:
            info = {"summary": "", "model": self.model, "url": "", "usage": {"model_calls": 0, "tool_calls": 0, "tokens": 0}, "chat_id": ""}
        self.send(ev="new_chat", info=info)
        self._emit_chats()

    def _resume_record(self, rec: dict[str, Any], focus_index: int | None = None) -> bool:
        thread = rec.get("thread") or {}
        if not thread:
            self.send(ev="toast", kind="warn", message="That chat has no thread info to resume.")
            return False
        prov = str(rec.get("provider") or "perplexity").strip().lower()
        if prov not in PROVIDERS:
            prov = "perplexity"
        # very old chat records only know perplexity thread keys
        if prov == "deepseek" and "session_id" not in thread:
            prov = "perplexity"
        self.provider = prov
        ws = rec.get("workspace")
        if ws and Path(ws).is_dir():
            self._set_workspace(ws)
        model = rec.get("model")
        if model:
            try:
                self.model = dweb.resolve_model(model) if prov == "deepseek" else pweb.resolve_model(model)
                self.cfg["model"] = self.model
            except (pweb.WebError, dweb.WebError):
                pass
        try:
            workspace = Path(self.workspace).expanduser().resolve()
            agent = self._make_agent(workspace, thread, provider=prov)
        except (tb.ToolError, pweb.WebError, dweb.WebError) as exc:
            self.send(ev="toast", kind="error", message=str(exc))
            return False
        agent.chat_id = str(rec.get("id") or agent.chat_id)
        agent.chat_path = agent.chats_dir / f"{agent.chat_id}.json"
        agent.task_title = str(rec.get("title") or "")
        msgs = rec.get("messages")
        if not isinstance(msgs, list) or not msgs:
            msgs = agent_mod.transcript_from_log(agent.chat_id)
        agent.transcript = [m for m in msgs if isinstance(m, dict)][-400:]
        self.agent = agent
        self._apply_options()
        if agent.cp is not None:
            agent.cp.chat_id = agent.chat_id
        self.save_prefs()
        info = agent.chat_info()
        try:
            payload = self.models_payload(refresh=False)
            models, fb = payload["models"], payload["fallback"]
        except (pweb.WebError, dweb.WebError):
            models, fb = [], []
        self.send(ev="resumed", info=info, dir=self.workspace, model=self.model, provider=self.provider,
                  models=models, fallback=fb, preview_port=self.preview_port, title=agent.task_title,
                  messages=agent.transcript, build=self.build_state_payload(),
                  focus_index=focus_index, options=dict(self.options))
        self.agent_event("chat", info)
        self._emit_chats()
        return True

    def cmd_resume_last(self, _msg: dict[str, Any]) -> None:
        if self.busy:
            self.send(ev="toast", kind="warn", message="A task is still running. Stop it first.")
            return
        rec = agent_mod.find_chat("last")
        if not rec:
            self.send(ev="toast", kind="warn", message="No previous agent chat found yet.")
            return
        self._resume_record(rec)

    def cmd_open_chat(self, msg: dict[str, Any]) -> None:
        if self.busy:
            self.send(ev="toast", kind="warn", message="A task is still running. Stop it first.")
            return
        cid = str(msg.get("id") or "")
        rec = agent_mod.find_chat(cid)
        if not rec:
            self.send(ev="toast", kind="warn", message=f"Chat {cid} not found.")
            return
        focus = msg.get("focus_index")
        try:
            focus_int = int(focus) if focus is not None else None
        except (TypeError, ValueError):
            focus_int = None
        self._resume_record(rec, focus_index=focus_int)

    # ------------------------------------------------------------ feature toggles / health / sync
    def cmd_set_options(self, msg: dict[str, Any]) -> None:
        opts = msg.get("options")
        if not isinstance(opts, dict):
            return
        for k, v in opts.items():
            if k in feat.DEFAULTS:
                self.options[k] = bool(v)
        self._apply_options()
        self.save_prefs()
        self.send(ev="options", options=dict(self.options))

    def cmd_health(self, _msg: dict[str, Any]) -> None:
        def work() -> None:
            auth = self.check_auth_all()
            self.send(ev="auth", auth=auth, provider=self.provider, ext=self.ext_state())
            self.send(ev="health", auth=auth, provider=self.provider)
        threading.Thread(target=work, daemon=True, name="geepsick-health").start()

    def cmd_request_ext_sync(self, _msg: dict[str, Any]) -> None:
        if self.pair_hub is None:
            self.send(ev="toast", kind="warn", message="Pairing hub is offline — the extension cannot reach the app.")
            return
        self.pair_hub.request_sync()
        self.send(ev="ext", ext=self.ext_state())
        self.send(ev="toast", kind="info", message="Sync requested — the browser extension pushes fresh sessions within a minute.")

    # ------------------------------------------------------------ checkpoints / rewind
    def cmd_checkpoints_list(self, msg: dict[str, Any]) -> None:
        rec, path = self._chat_record_for(msg)
        cid = str(rec.get("id") or "") if rec else (path.stem if path else "")
        if not cid and self.agent is not None:
            cid = self.agent.chat_id
        items = checkpoints.Checkpointer(cid).list() if cid else []
        self.send(ev="checkpoints", chat_id=cid, checkpoints=items, enabled=self._feature("checkpoints"))

    def cmd_rewind(self, msg: dict[str, Any]) -> None:
        if not self._feature("checkpoints"):
            self.send(ev="toast", kind="warn", message="Checkpoints & rewind are turned off in Settings.")
            return
        if self.busy:
            self.send(ev="toast", kind="warn", message="A task is still running. Stop it first.")
            return
        rec, path = self._chat_record_for(msg)
        if not rec or path is None:
            self.send(ev="toast", kind="warn", message="No chat to rewind.")
            return
        msgs = rec.get("messages") if isinstance(rec.get("messages"), list) else []
        try:
            cut = int(msg.get("message_index"))
        except (TypeError, ValueError):
            cut = len(msgs) - 1
        cut = max(0, min(cut, len(msgs)))
        keep_seq = 0
        for m in msgs[:cut]:
            if isinstance(m, dict) and isinstance(m.get("cp"), int):
                keep_seq = max(keep_seq, int(m["cp"]))
        chat_id = str(rec.get("id") or path.stem)
        restored = checkpoints.Checkpointer(chat_id).restore_after(keep_seq)
        restored = sorted(set(restored))
        note = {
            "role": "note", "kind": "warn",
            "text": "Rewound to this point — " + (f"restored {len(restored)} file(s): {', '.join(restored[:6])}" if restored else "no files needed restoring") + ".",
            "ts": datetime.now().isoformat(timespec="seconds"),
        }
        new_msgs = [m for m in msgs[:cut] if isinstance(m, dict)] + [note]
        rec["messages"] = new_msgs
        rec["updated"] = datetime.now().isoformat(timespec="seconds")
        try:
            path.write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            self.send(ev="toast", kind="error", message=f"rewind failed to save the chat: {exc}")
            return
        if self.agent is not None and self.agent.chat_id == chat_id:
            self.agent.transcript = new_msgs
            if self.agent.cp is not None:
                self.agent.cp._seq = None
        self.send(ev="rewound", chat_id=chat_id, messages=new_msgs, restored=restored)
        self.send(ev="files_dirty")
        self._emit_chats()
        self.send(ev="toast", kind="ok", message="Rewound — " + (f"{len(restored)} file(s) restored" if restored else "nothing to restore"))

    # ------------------------------------------------------------ search / export / share / sync
    def cmd_search_chats(self, msg: dict[str, Any]) -> None:
        raw_q = str(msg.get("query") or "").strip()
        q = raw_q.lower()
        prov_f = str(msg.get("provider") or "").strip().lower()
        model_f = str(msg.get("model") or "").strip().lower()
        ws_f = str(msg.get("workspace") or "").strip().lower()
        results: list[dict[str, Any]] = []
        if not self._feature("search"):
            self.send(ev="search_results", query=raw_q, results=[])
            return
        d = agent_mod.CHATS_DIR
        if q and d.is_dir():
            for f in sorted(d.glob("*.json"), reverse=True)[:200]:
                try:
                    rec = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(rec, dict):
                    continue
                if prov_f and str(rec.get("provider") or "perplexity").lower() != prov_f:
                    continue
                if model_f and model_f not in str(rec.get("model") or "").lower():
                    continue
                if ws_f and ws_f not in str(rec.get("workspace") or "").lower():
                    continue
                hits: list[dict[str, Any]] = []
                msgs = rec.get("messages") if isinstance(rec.get("messages"), list) else []
                for i, m in enumerate(msgs):
                    if not isinstance(m, dict):
                        continue
                    blob = "\n".join(str(m.get(k) or "") for k in ("text", "result", "name", "preview"))
                    pos = blob.lower().find(q)
                    if pos < 0:
                        continue
                    start = max(0, pos - 60)
                    end = min(len(blob), pos + len(q) + 90)
                    snippet = ("…" if start else "") + blob[start:end].replace("\n", " ") + ("…" if end < len(blob) else "")
                    hits.append({"index": i, "role": str(m.get("role") or ""), "snippet": snippet})
                    if len(hits) >= 4:
                        break
                title_hit = q in str(rec.get("title") or "").lower()
                if hits or title_hit:
                    results.append({
                        "id": str(rec.get("id") or f.stem), "title": str(rec.get("title") or "(untitled)"),
                        "updated": str(rec.get("updated") or ""), "provider": str(rec.get("provider") or "perplexity"),
                        "model": str(rec.get("model") or ""), "workspace": str(rec.get("workspace") or ""),
                        "hits": hits, "title_hit": title_hit,
                    })
                if len(results) >= 30:
                    break
        self.send(ev="search_results", query=raw_q, results=results)

    def cmd_export_chat(self, msg: dict[str, Any]) -> None:
        if not self._feature("export"):
            self.send(ev="toast", kind="warn", message="Export is turned off in Settings.")
            return
        rec, _ = self._chat_record_for(msg)
        if not rec:
            self.send(ev="toast", kind="warn", message="No chat to export.")
            return
        fmt = str(msg.get("format") or "md").lower()
        chat_id = str(rec.get("id") or "chat")
        msgs = rec.get("messages") if isinstance(rec.get("messages"), list) else []
        if fmt == "json":
            content = json.dumps(rec, indent=1, ensure_ascii=False)
            ext = "json"
        else:
            lines = [
                f"# {rec.get('title') or '(untitled)'}", "",
                f"- chat: `{chat_id}`",
                f"- model: `{rec.get('model') or '?'}` ({rec.get('provider') or 'perplexity'})",
                f"- workspace: `{rec.get('workspace') or ''}`",
                f"- updated: {rec.get('updated') or ''}", "", "---", "",
            ]
            for m in msgs:
                if not isinstance(m, dict):
                    continue
                role = m.get("role")
                ts = f"  <sub>{m.get('ts')}</sub>" if m.get("ts") else ""
                if role == "user":
                    lines += ["## User" + ts, "", str(m.get("text") or ""), ""]
                elif role == "assistant":
                    lines += ["## Assistant" + ts, "", str(m.get("text") or ""), ""]
                    fdocs = [f for f in (m.get("files") or []) if isinstance(f, dict) and f.get("name")]
                    if fdocs:
                        lines += [f"- generated file: {f.get('name')}" for f in fdocs] + [""]
                elif role == "tool":
                    status = "error" if m.get("error") else "ok"
                    lines += [f"### Tool `{m.get('name')}` ({status}) — `{m.get('preview') or ''}`" + ts, "",
                              "```", str(m.get("result") or "")[:4000], "```", ""]
                    if m.get("diff"):
                        lines += ["```diff", str(m.get("diff"))[:6000], "```", ""]
                elif role == "note":
                    lines += [f"> {m.get('text') or ''}", ""]
            content = "\n".join(lines)
            ext = "md"
        ws = Path(str(rec.get("workspace") or "") or self.workspace)
        if not ws.is_dir():
            ws = Path(self.workspace)
        try:
            out_dir = ws / "exports"
            out_dir.mkdir(parents=True, exist_ok=True)
            out = out_dir / f"{chat_id}.{ext}"
            out.write_text(content, encoding="utf-8")
            rel = out.relative_to(ws).as_posix()
        except (OSError, ValueError) as exc:
            self.send(ev="toast", kind="error", message=f"export failed: {exc}")
            return
        self.send(ev="exported", format=ext, path=rel, chat_id=chat_id)
        self.send(ev="files_dirty")
        self.send(ev="toast", kind="ok", message=f"Exported to {rel}")

    def cmd_share_chat(self, msg: dict[str, Any]) -> None:
        if not self._feature("share"):
            self.send(ev="toast", kind="warn", message="Share links are turned off in Settings.")
            return
        if not self._feature("export"):
            self.send(ev="toast", kind="warn", message="Sharing is part of the export feature — turn that on in Settings.")
            return
        rec, _ = self._chat_record_for(msg)
        if not rec:
            self.send(ev="toast", kind="warn", message="No chat to share.")
            return
        token = secrets.token_hex(12)
        doc = {
            "id": rec.get("id"), "title": rec.get("title") or "(untitled)",
            "model": rec.get("model") or "", "provider": rec.get("provider") or "perplexity",
            "created": datetime.now().isoformat(timespec="seconds"),
            "messages": [m for m in (rec.get("messages") or []) if isinstance(m, dict)][-400:],
        }
        try:
            SHARES_DIR.mkdir(parents=True, exist_ok=True)
            (SHARES_DIR / f"{token}.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            self.send(ev="toast", kind="error", message=f"could not save the share: {exc}")
            return
        url = f"http://127.0.0.1:{self.preview_port}/__share/{token}"
        self.send(ev="shared", url=url, token=token, chat_id=str(rec.get("id") or ""))

    def cmd_sync_history(self, msg: dict[str, Any]) -> None:
        if not self._feature("sync_history"):
            self.send(ev="toast", kind="warn", message="History sync is turned off in Settings.")
            return
        if self.busy:
            self.send(ev="toast", kind="warn", message="A task is still running. Stop it first.")
            return
        rec, path = self._chat_record_for(msg)
        if not rec or path is None:
            self.send(ev="toast", kind="warn", message="No chat to sync.")
            return
        prov = str(rec.get("provider") or "perplexity").lower()
        thread = rec.get("thread") or {}
        msgs: list[dict[str, Any]] = []
        err = ""
        try:
            if prov == "deepseek":
                sid = str(thread.get("session_id") or "")
                if not sid:
                    raise dweb.WebError("this chat has no DeepSeek session id")
                msgs = _transcript_from_deepseek(dweb._history_messages(sid))
            else:
                ctx = str(thread.get("context_uuid") or "")
                if not ctx:
                    raise pweb.WebError("this chat has no Perplexity thread id")
                msgs = _transcript_from_perplexity(ctx)
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
        if err:
            self.send(ev="sync_result", ok=False, error=err, provider=prov)
            self.send(ev="toast", kind="error", message=f"History sync failed: {err}")
            return
        if not msgs:
            self.send(ev="sync_result", ok=False, error="the provider returned no history", provider=prov)
            self.send(ev="toast", kind="warn", message="The provider returned no history for this chat.")
            return
        msgs = msgs[-400:]
        rec["messages"] = msgs
        rec["updated"] = datetime.now().isoformat(timespec="seconds")
        try:
            path.write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            self.send(ev="toast", kind="error", message=f"could not save synced history: {exc}")
            return
        chat_id = str(rec.get("id") or "")
        if self.agent is not None and self.agent.chat_id == chat_id:
            self.agent.transcript = msgs
        self.send(ev="sync_result", ok=True, provider=prov, count=len(msgs), chat_id=chat_id, messages=msgs)
        self._emit_chats()
        self.send(ev="toast", kind="ok", message=f"Synced {len(msgs)} message(s) from {prov} history")

    # ------------------------------------------------------------ steer / pause / retry
    def _active_agent(self) -> agent_mod.Agent | None:
        """The agent that owns the running job (build sessions keep their own)."""
        b = self.build_session
        if b is not None and getattr(b, "agent", None) is not None:
            return b.agent
        return self.agent

    def cmd_steer(self, msg: dict[str, Any]) -> None:
        if not self._feature("steer"):
            self.send(ev="toast", kind="warn", message="Steering is turned off in Settings.")
            return
        text = str(msg.get("text") or "").strip()
        if not text:
            return
        target = self._active_agent()
        if not self.busy or target is None:
            self.send(ev="toast", kind="warn", message="Nothing is running — send it as a normal task.")
            return
        target.pending_steer.append(text)
        self.send(ev="steer_queued", text=text)

    def cmd_pause(self, msg: dict[str, Any]) -> None:
        paused = bool(msg.get("paused")) and self.busy
        if self.build_session is not None:
            self.build_session.paused = paused
            self.send(ev="paused", paused=paused)
            return
        if self.agent is not None:
            self.agent.paused = paused
        self.send(ev="paused", paused=bool(self.agent.paused) if self.agent is not None else False)

    def cmd_retry_tool(self, msg: dict[str, Any]) -> None:
        if not self._feature("retry_tool"):
            self.send(ev="toast", kind="warn", message="Retry-tool is turned off in Settings.")
            return
        if self.busy:
            self.send(ev="toast", kind="warn", message="A task is still running. Stop it first.")
            return
        agent = self.agent
        name = str(msg.get("name") or "")
        args = msg.get("args") if isinstance(msg.get("args"), dict) else None
        if agent is None or not name:
            self.send(ev="toast", kind="warn", message="No failed tool call to retry.")
            return
        if args is None:
            lf = getattr(agent, "last_failed", None) or {}
            args = lf.get("arguments") if lf.get("name") == name and isinstance(lf.get("arguments"), dict) else {}
        preview = agent_mod.short(json.dumps(args, ensure_ascii=False), 140)
        cp_seq = None
        if agent.cp is not None and name in ("write_file", "edit_file"):
            cp_seq = agent.cp.capture(agent.ws, name, args)
        result = tb.dispatch(agent.ws, name, args)
        is_err = result.startswith("ERROR:")
        diff = "" if is_err else str(getattr(agent.ws, "last_diff", "") or "")
        agent.usage["tool_calls"] = int(agent.usage.get("tool_calls") or 0) + 1
        entry: dict[str, Any] = {"role": "tool", "name": name, "preview": preview,
                                 "result": agent_mod.short(result, 4000), "error": is_err}
        if cp_seq is not None:
            entry["cp"] = int(cp_seq)
        if diff:
            entry["diff"] = diff[:6000]
            entry["path"] = str(args.get("path") or "")
        agent._record_message(entry)
        payload: dict[str, Any] = {"name": name, "preview": preview, "result": result, "error": is_err, "cp": cp_seq}
        if diff:
            payload["diff"] = diff[:9000]
            payload["path"] = str(args.get("path") or "")
        if not is_err:
            agent.last_failed = None
        self.agent_event("tool_retried", payload)
        if not is_err and name in ("write_file", "edit_file", "write_plan"):
            self.agent_event("files_changed", {"name": name})
        self._emit_chats()

    # ------------------------------------------------------------ chat organisation
    def _mutate_chat(self, chat_id: str, fn) -> bool:
        p = self._chat_file(chat_id)
        if p is None:
            self.send(ev="toast", kind="warn", message="That chat no longer exists.")
            return False
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.send(ev="toast", kind="error", message="Could not read that chat.")
            return False
        if not isinstance(rec, dict):
            return False
        fn(rec)
        try:
            p.write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            self.send(ev="toast", kind="error", message=f"could not save the chat: {exc}")
            return False
        if self.agent is not None and self.agent.chat_id == str(rec.get("id") or p.stem):
            if rec.get("title"):
                self.agent.task_title = str(rec["title"])
        self._emit_chats()
        return True

    def cmd_rename_chat(self, msg: dict[str, Any]) -> None:
        title = " ".join(str(msg.get("title") or "").split())[:120]
        if not title:
            self.send(ev="toast", kind="warn", message="Type a title first.")
            return
        def apply(rec: dict[str, Any]) -> None:
            rec["title"] = title
            rec["renamed"] = True
        if self._mutate_chat(str(msg.get("id") or ""), apply):
            self.send(ev="toast", kind="ok", message="Chat renamed")

    def cmd_pin_chat(self, msg: dict[str, Any]) -> None:
        pin = bool(msg.get("pinned"))
        def apply(rec: dict[str, Any]) -> None:
            rec["pinned"] = pin
        if self._mutate_chat(str(msg.get("id") or ""), apply):
            self.send(ev="toast", kind="ok", message="Pinned to top" if pin else "Unpinned")

    def cmd_archive_chat(self, msg: dict[str, Any]) -> None:
        arch = bool(msg.get("archived"))
        def apply(rec: dict[str, Any]) -> None:
            rec["archived"] = arch
        if self._mutate_chat(str(msg.get("id") or ""), apply):
            self.send(ev="toast", kind="ok", message="Chat archived" if arch else "Chat restored")

    # ------------------------------------------------------------ generated files -> workspace
    def cmd_save_artifact(self, msg: dict[str, Any]) -> None:
        if not self._feature("send_to_workspace"):
            self.send(ev="toast", kind="warn", message="Send-to-workspace is turned off in Settings.")
            return
        url = str(msg.get("url") or "").strip()
        name = str(msg.get("name") or "file").strip()
        asset_id = str(msg.get("asset_id") or "")
        if not url:
            self.send(ev="toast", kind="error", message="That file has no download URL yet.")
            return
        ws = Path(self.workspace).resolve()

        def work() -> None:
            signed = url
            if re.match(r"^https://[A-Za-z0-9._-]*\.s3\.amazonaws\.com/", url):
                try:
                    signed = pweb.sign_artifact(url, name, asset_id or None)
                except pweb.WebError as exc:
                    self.send(ev="toast", kind="error", message=f"Could not sign that file: {exc}")
                    return
            safe = re.sub(r"[^A-Za-z0-9_. -]+", "_", Path(name).name).strip(" .") or "file"
            dest = ws / safe
            stem, suf = Path(safe).stem, Path(safe).suffix
            i = 2
            while dest.exists():
                dest = ws / f"{stem}-{i}{suf}"
                i += 1
            try:
                rc, _out, err = pweb._run_curl(["-L", "--max-time", "180", "-A", pweb.UA, "-o", str(dest), signed], 190)
            except Exception as exc:  # noqa: BLE001
                self.send(ev="toast", kind="error", message=f"Download failed: {exc}")
                return
            if rc != 0 or not dest.is_file() or dest.stat().st_size == 0:
                self.send(ev="toast", kind="error", message=f"Download failed (curl rc={rc}): {err.decode('utf-8', 'replace')[:160]}")
                return
            rel = dest.relative_to(ws).as_posix()
            self.send(ev="artifact_saved", path=rel, name=dest.name, size=dest.stat().st_size, url=url)
            self.send(ev="files_dirty")
            self.send(ev="toast", kind="ok", message=f"Saved {rel} into the workspace")

        threading.Thread(target=work, daemon=True, name="geepsick-artifact").start()

    # ------------------------------------------------------------ account profiles
    def profiles_payload(self) -> dict[str, Any]:
        def has(lines: list[str], key: str) -> bool:
            for ln in lines:
                s = ln.strip()
                if s and not s.startswith("#") and "=" in s and s.split("=", 1)[0].strip() == key and s.split("=", 1)[1].strip():
                    return True
            return False

        try:
            main_lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.is_file() else []
        except OSError:
            main_lines = []
        items: list[dict[str, Any]] = [{
            "name": "default", "label": "Default (.env)", "active": self.profile == "default",
            "perplexity": has(main_lines, "PPLX_SESSION") or has(main_lines, "PPLX_COOKIE"),
            "deepseek": has(main_lines, "DEEPSEEK_TOKEN"),
        }]
        if not self._feature("profiles"):
            return {"active": "default", "profiles": items}
        try:
            files = sorted(PROFILES_DIR.glob("*.env")) if PROFILES_DIR.is_dir() else []
        except OSError:
            files = []
        for f in files:
            try:
                lines = f.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            items.append({"name": f.stem, "label": f.stem, "active": f.stem == self.profile,
                          "perplexity": has(lines, "PPLX_SESSION") or has(lines, "PPLX_COOKIE"),
                          "deepseek": has(lines, "DEEPSEEK_TOKEN")})
        return {"active": self.profile, "profiles": items}

    def cmd_list_profiles(self, _msg: dict[str, Any]) -> None:
        self.send(ev="profiles", **self.profiles_payload())

    def cmd_save_profile(self, msg: dict[str, Any]) -> None:
        if not self._feature("profiles"):
            self.send(ev="toast", kind="warn", message="Profiles are turned off in Settings.")
            return
        name = re.sub(r"[^A-Za-z0-9_. -]+", "_", str(msg.get("name") or "").strip()).strip(" .")[:40]
        if not name or name.lower() == "default":
            self.send(ev="toast", kind="warn", message="Give the profile a name (not 'default').")
            return
        lines: list[str] = []
        pp = ""
        for e in ("PPLX_SESSION", "PPLX_COOKIE"):
            pp = (os.environ.get(e) or "").strip()
            if pp:
                break
        if pp:
            lines.append(f"PPLX_SESSION={pp}")
        ds = (os.environ.get("DEEPSEEK_TOKEN") or "").strip()
        if ds:
            lines.append(f"DEEPSEEK_TOKEN={ds}")
        if not lines:
            self.send(ev="toast", kind="warn", message="No saved sessions yet — sign in first, then save the profile.")
            return
        try:
            PROFILES_DIR.mkdir(parents=True, exist_ok=True)
            p = PROFILES_DIR / f"{name}.env"
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
        except OSError as exc:
            self.send(ev="toast", kind="error", message=f"Could not save profile: {exc}")
            return
        self.send(ev="profiles", **self.profiles_payload())
        self.send(ev="toast", kind="ok", message=f"Profile '{name}' saved")

    def cmd_switch_profile(self, msg: dict[str, Any]) -> None:
        if not self._feature("profiles"):
            self.send(ev="toast", kind="warn", message="Profiles are turned off in Settings.")
            return
        if self.busy:
            self.send(ev="toast", kind="warn", message="A task is still running. Stop it first.")
            return
        name = re.sub(r"[^A-Za-z0-9_. -]+", "_", str(msg.get("name") or "default").strip()).strip(" .") or "default"
        p = self._profile_path(name)
        if name != "default" and not p.is_file():
            self.send(ev="toast", kind="warn", message=f"Profile '{name}' was not found.")
            return
        for k in ("PPLX_SESSION", "PPLX_COOKIE", "DEEPSEEK_TOKEN"):
            os.environ.pop(k, None)
        if name == "default":
            if ENV_PATH.is_file():
                try:
                    for raw in ENV_PATH.read_text(encoding="utf-8").splitlines():
                        s = raw.strip()
                        if s and not s.startswith("#") and "=" in s:
                            k, _, v = s.partition("=")
                            k = k.strip()
                            v = v.strip().strip('"').strip("'")
                            if v and k in ("PPLX_SESSION", "PPLX_COOKIE", "DEEPSEEK_TOKEN"):
                                os.environ[k] = v
                except OSError:
                    pass
        else:
            self._load_profile_env(name)
        self.profile = name
        self.prefs["profile"] = name
        self.agent = None
        self.save_prefs()
        auth = self.check_auth_all()
        try:
            payload = self.models_payload(refresh=False)
            self.send(ev="provider", provider=self.provider, models=payload["models"], model=payload["model"],
                      fallback=payload["fallback"], user=auth[self.provider].get("user") or "", error="")
        except (pweb.WebError, dweb.WebError):
            pass
        self.send(ev="auth", auth=auth, provider=self.provider, ext=self.ext_state())
        self.send(ev="profiles", **self.profiles_payload())
        self.send(ev="toast", kind="ok", message=f"Switched to profile '{name}'")

    # ------------------------------------------------------------ remote-control API routes
    def _api_sessions(self, method: str, raw_path: str, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]] | None:
        u = urlparse(raw_path)
        path = u.path.rstrip("/") or "/"
        if not (path.startswith("/v1/sessions") or path.startswith("/v1/tasks") or path.startswith("/v1/events")):
            return None
        if not self._feature("api_sessions"):
            return 404, {"error": {"message": "remote session control is turned off in Settings", "type": "invalid_request_error"}}

        def err(code: int, message: str, kind: str = "invalid_request_error") -> tuple[int, dict[str, Any]]:
            return code, {"error": {"message": message, "type": kind}}

        if method == "GET" and path == "/v1/sessions":
            return 200, {"object": "list", "data": self.chats_list()}
        if method == "GET" and path == "/v1/events":
            qs = parse_qs(u.query)
            try:
                since = int((qs.get("since") or ["0"])[0])
            except ValueError:
                since = 0
            return 200, {"object": "list", "events": [e for e in list(self._events) if int(e.get("seq") or 0) > since]}
        parts = [p for p in path.split("/") if p]
        if method == "POST" and parts == ["v1", "tasks"]:
            b = body or {}
            task = str(b.get("task") or "").strip()
            if not task:
                return err(400, "task is required")
            if self.busy:
                return err(409, "a task is already running", "conflict")
            if b.get("dir"):
                self._set_workspace(str(b.get("dir")))
            self.cmd_run({"task": task, "mode": "task", "auto_yes": bool(b.get("auto_yes", self.auto_yes))})
            return 202, {"started": bool(self.busy), "chat_id": self.agent.chat_id if self.agent else "",
                         "provider": self.provider, "model": self.model, "workspace": self.workspace}
        if method == "POST" and len(parts) >= 3 and parts[:2] == ["v1", "sessions"]:
            cid = parts[2]
            action = parts[3] if len(parts) > 3 else ""
            if self.busy:
                return err(409, "a task is already running", "conflict")
            rec = agent_mod.find_chat(cid)
            if not rec:
                return err(404, f"session not found: {cid}", "not_found_error")
            if action in ("resume", "open"):
                if not self._resume_record(rec):
                    return err(400, "could not resume that session")
                return 200, {"ok": True, "chat_id": rec.get("id"), "title": rec.get("title") or "", "workspace": self.workspace}
            if action == "task":
                b = body or {}
                task = str(b.get("task") or "").strip()
                if not task:
                    return err(400, "task is required")
                if not self._resume_record(rec):
                    return err(400, "could not resume that session")
                self.cmd_run({"task": task, "mode": "task", "auto_yes": bool(b.get("auto_yes", self.auto_yes))})
                return 202, {"started": bool(self.busy), "chat_id": rec.get("id"), "workspace": self.workspace}
        return err(404, f"unknown route: {path}", "not_found_error")

    def _start_worker(self, fn) -> None:
        self._run_seq = int(getattr(self, "_run_seq", 0)) + 1
        seq = self._run_seq

        def wrap() -> None:
            try:
                fn()
            finally:
                # a new run may already own the bridge (build_done frees busy before the thread exits)
                if self._run_seq == seq:
                    self.busy = False
        threading.Thread(target=wrap, daemon=True).start()

    def cmd_run(self, msg: dict[str, Any]) -> None:
        if self.busy:
            self.send(ev="toast", kind="warn", message="A task is already running.")
            return
        task = str(msg.get("task") or "").strip()
        mode = str(msg.get("mode") or "task")
        if not task and mode != "continue_build":
            self.send(ev="toast", kind="warn", message="Type a task first.")
            return
        if msg.get("dir"):
            self._set_workspace(str(msg["dir"]).strip())
        if msg.get("model"):
            spec = str(msg["model"]).strip()
            try:
                self.model = dweb.resolve_model(spec) if self.provider == "deepseek" else pweb.resolve_model(spec)
                self.cfg["model"] = self.model
            except (pweb.WebError, dweb.WebError) as exc:
                self.send(ev="toast", kind="error", message=str(exc))
                return
        if mode in ("build", "continue_build") and self.provider != "perplexity":
            self.send(ev="toast", kind="warn", message="Build mode needs the Perplexity provider. Switch provider to Perplexity (or use Task mode on DeepSeek).", )
            return
        self.auto_yes = bool(msg.get("auto_yes", self.auto_yes))
        try:
            workspace = Path(self.workspace).expanduser().resolve()
            if not workspace.is_dir():
                self.send(ev="toast", kind="error", message=f"Workspace folder does not exist: {workspace}")
                return
        except OSError as exc:
            self.send(ev="toast", kind="error", message=str(exc))
            return
        self.save_prefs()
        self.cancel_requested = False
        try:
            pweb.clear_cancel()
            dweb.clear_cancel()
        except Exception:  # noqa: BLE001
            pass
        self.busy = True

        def build_emit(kind: str, payload: dict[str, Any]) -> None:
            # free the bridge before the UI hears build_done, or an instant re-run races the worker
            if kind == "build_done":
                self.busy = False
            self.build_event(kind, payload)

        if mode == "build":
            self.send(ev="run_started", mode="build", info={"model": self.model, "url": "", "usage": {}},
                      dir=str(workspace), model=self.model)
            session = build_mod.BuildSession(
                self.cfg, workspace, self.model, self.auto_yes,
                emit=build_emit, event_cb=self.agent_event, confirm=self._confirm_from_ui,
                request_approval=self._request_approval, get_preview_errors=lambda: list(self.preview_errors),
                cancel_check=lambda: self.cancel_requested,
                pause_check=lambda: bool(self.build_session is not None and self.build_session.paused),
                provider=self.provider,
            )
            self.build_session = session

            def run_build() -> None:
                try:
                    session.run(task)
                finally:
                    if self.build_session is session:
                        self.build_session = None

            self._start_worker(run_build)
            return

        if mode == "continue_build":
            self.send(ev="run_started", mode="build", info={"model": self.model, "url": "", "usage": {}},
                      dir=str(workspace), model=self.model)
            session = build_mod.BuildSession(
                self.cfg, workspace, self.model, self.auto_yes,
                emit=build_emit, event_cb=self.agent_event, confirm=self._confirm_from_ui,
                request_approval=self._request_approval, get_preview_errors=lambda: list(self.preview_errors),
                cancel_check=lambda: self.cancel_requested,
                pause_check=lambda: bool(self.build_session is not None and self.build_session.paused),
                provider=self.provider,
            )
            self.build_session = session

            def run_continue() -> None:
                try:
                    session.run(None)
                finally:
                    if self.build_session is session:
                        self.build_session = None

            self._start_worker(run_continue)
            return

        try:
            agent = self._ensure_agent(workspace)
        except (tb.ToolError, pweb.WebError, dweb.WebError) as exc:
            self.busy = False
            self.send(ev="toast", kind="error", message=str(exc))
            return
        if not agent.task_title:
            agent.task_title = task[:80]
        agent.paused = False
        agent.cancel_requested = False
        agent.pending_steer = []
        # Follow-up question on a chat that already has work in it: answer plainly, no tools.
        # Fresh tasks and action requests keep the normal tool loop.
        prior_answer_mode = agent.answer_mode
        has_prior_work = bool(agent.transcript) and any(m.get("role") == "assistant" for m in agent.transcript)
        if (
            not prior_answer_mode
            and has_prior_work
            and bool(getattr(agent.brain, "is_web", False))
            and intent_mod.heuristic_intent(task) == "answer"
        ):
            agent.answer_mode = True
            self.send(ev="run_mode", mode="answer")
        atts = msg.get("attachments")
        if isinstance(atts, list) and atts and self._feature("attachments"):
            paths: list[str] = []
            for a in atts[:10]:
                try:
                    p = Path(str(a))
                    if not p.is_absolute():
                        p = workspace / p
                    if p.is_file():
                        paths.append(str(p))
                except OSError:
                    continue
            agent.attachments = paths
        self.send(ev="run_started", mode="task", info=agent.chat_info(), dir=str(workspace), model=self.model)

        def work() -> None:
            answer = None
            err = ""
            try:
                answer = agent.run(task)
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"
                traceback.print_exc(file=sys.stderr)
            finally:
                agent.answer_mode = prior_answer_mode
            info = agent.chat_info()
            self.busy = False   # free the bridge before the UI hears "done" and reacts instantly
            self.send(ev="agent", kind="done", payload={"answer": answer, "error": err, "info": info,
                                                        "messages": agent.transcript[-400:]})
            self._emit_chats()

        self._start_worker(work)

    def cmd_approve_plan(self, msg: dict[str, Any]) -> None:
        ok = bool(msg.get("approve"))
        with self._approval_lock:
            item = self._approval
        if item:
            ev, box = item
            box["ok"] = ok
            ev.set()
        else:
            self.send(ev="toast", kind="warn", message="No plan is waiting for approval.")

    def cmd_cancel(self, _msg: dict[str, Any]) -> None:
        self.cancel_requested = True
        if self.agent is not None:
            self.agent.paused = False
            self.agent.cancel_requested = True
        if self.build_session is not None:
            self.build_session.paused = False
        try:
            pweb.cancel_active()
        except Exception:  # noqa: BLE001
            pass
        try:
            dweb.cancel_active()
        except Exception:  # noqa: BLE001
            pass
        # release a confirmation dialog that is holding the worker open
        with self._confirm_lock:
            items = list(self._confirms.values())
        for ev, box in items:
            box["ok"] = False
            ev.set()
        self.send(ev="paused", paused=False)

    def cmd_confirm_response(self, msg: dict[str, Any]) -> None:
        cid = str(msg.get("id") or "")
        with self._confirm_lock:
            item = self._confirms.get(cid)
        if item:
            ev, box = item
            box["ok"] = bool(msg.get("ok"))
            ev.set()

    def cmd_pick_folder(self, _msg: dict[str, Any]) -> None:
        path = ""
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            start = self.workspace if Path(self.workspace).is_dir() else _clean_workspace("")
            path = filedialog.askdirectory(title="Choose the workspace folder", initialdir=start) or ""
            root.destroy()
        except Exception as exc:  # noqa: BLE001
            self.send(ev="toast", kind="error", message=f"Folder picker failed: {exc}")
            return
        if path:
            self._set_workspace(path)
            self.save_prefs()
            self.send(ev="dir", dir=self.workspace, preview_port=self.preview_port, build=self.build_state_payload())
            self._emit_chats()

    # ------------------------------------------------------------ loop
    def handle(self, line: str) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        cmd = str(msg.get("cmd") or "")
        fn = {
            "init": self.cmd_init,
            "check_auth": self.cmd_check_auth,
            "set_cookie": self.cmd_set_cookie,
            "list_models": self.cmd_list_models,
            "set_model": self.cmd_set_model,
            "set_fallback": self.cmd_set_fallback,
            "set_provider": self.cmd_set_provider,
            "set_dir": self.cmd_set_dir,
            "set_auto": self.cmd_set_auto,
            "toggle_api": self.cmd_toggle_api,
            "regen_api_key": self.cmd_regen_api_key,
            "list_files": self.cmd_list_files,
            "list_chats": self.cmd_list_chats,
            "import_paths": self.cmd_import_paths,
            "preview_errors": self.cmd_preview_errors,
            "new_chat": self.cmd_new_chat,
            "resume_last": self.cmd_resume_last,
            "open_chat": self.cmd_open_chat,
            "run": self.cmd_run,
            "approve_plan": self.cmd_approve_plan,
            "cancel": self.cmd_cancel,
            "confirm_response": self.cmd_confirm_response,
            "pick_folder": self.cmd_pick_folder,
            "set_options": self.cmd_set_options,
            "health": self.cmd_health,
            "rewind": self.cmd_rewind,
            "checkpoints_list": self.cmd_checkpoints_list,
            "search_chats": self.cmd_search_chats,
            "export_chat": self.cmd_export_chat,
            "share_chat": self.cmd_share_chat,
            "sync_history": self.cmd_sync_history,
            "steer": self.cmd_steer,
            "pause": self.cmd_pause,
            "retry_tool": self.cmd_retry_tool,
            "rename_chat": self.cmd_rename_chat,
            "pin_chat": self.cmd_pin_chat,
            "archive_chat": self.cmd_archive_chat,
            "save_artifact": self.cmd_save_artifact,
            "list_profiles": self.cmd_list_profiles,
            "save_profile": self.cmd_save_profile,
            "switch_profile": self.cmd_switch_profile,
            "request_ext_sync": self.cmd_request_ext_sync,
        }.get(cmd)
        if fn is None:
            self.send(ev="toast", kind="warn", message=f"unknown command: {cmd}")
            return
        try:
            fn(msg)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            self.send(ev="toast", kind="error", message=f"{type(exc).__name__}: {exc}")

    def run(self) -> None:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            self.handle(line)


if __name__ == "__main__":
    Bridge().run()
