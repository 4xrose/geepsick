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
import secrets
import shutil
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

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
import dweb  # noqa: E402
import pairhub  # noqa: E402
import pweb  # noqa: E402
import tools as tb  # noqa: E402

PREFS = STATE_HOME / "gui_prefs.json"
ENV_PATH = STATE_HOME / ".env"
PROVIDERS = ("perplexity", "deepseek")
TREE_SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".geepsick", ".next", ".cache"}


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


def write_env_value(key: str, value: str) -> None:
    """Rewrite one KEY=VALUE line in the user's .env, keeping every other line."""
    lines: list[str] = []
    if ENV_PATH.is_file():
        try:
            lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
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
        ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = ENV_PATH.with_name(".env.tmp")
        tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
        tmp.replace(ENV_PATH)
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
        try:
            path = Path(self.translate_path(self.path.split("?", 1)[0]))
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

    def agent_event(self, kind: str, payload: dict[str, Any]) -> None:
        self.send(ev="agent", kind=kind, payload=payload)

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
            write_env_value("DEEPSEEK_TOKEN", tok)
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
            write_env_value("PPLX_SESSION", tok)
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
            })
        out.sort(key=lambda c: c["id"], reverse=True)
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
        ev.wait(900)
        with self._confirm_lock:
            self._confirms.pop(cid, None)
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
            ext=self.ext_state(), api=self.api_state(),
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
            self.api_srv = apiserver.start(self.api_port, self.api_key, self._api_route, self._api_ask, self._api_models)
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
            self.agent.usage = {"model_calls": 0, "tool_calls": 0}
            info = self.agent.chat_info()
        else:
            info = {"summary": "", "model": self.model, "url": "", "usage": {"model_calls": 0, "tool_calls": 0}, "chat_id": ""}
        self.send(ev="new_chat", info=info)
        self._emit_chats()

    def _resume_record(self, rec: dict[str, Any]) -> bool:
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
        self.save_prefs()
        info = agent.chat_info()
        try:
            payload = self.models_payload(refresh=False)
            models, fb = payload["models"], payload["fallback"]
        except (pweb.WebError, dweb.WebError):
            models, fb = [], []
        self.send(ev="resumed", info=info, dir=self.workspace, model=self.model, provider=self.provider,
                  models=models, fallback=fb, preview_port=self.preview_port, title=agent.task_title,
                  messages=agent.transcript, build=self.build_state_payload())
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
        self._resume_record(rec)

    def _start_worker(self, fn) -> None:
        def wrap() -> None:
            try:
                fn()
            finally:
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
        self.busy = True

        if mode == "build":
            self.send(ev="run_started", mode="build", info={"model": self.model, "url": "", "usage": {}},
                      dir=str(workspace), model=self.model)
            session = build_mod.BuildSession(
                self.cfg, workspace, self.model, self.auto_yes,
                emit=self.build_event, event_cb=self.agent_event, confirm=self._confirm_from_ui,
                request_approval=self._request_approval, get_preview_errors=lambda: list(self.preview_errors),
                cancel_check=lambda: self.cancel_requested,
            )
            self._start_worker(lambda: session.run(task))
            return

        if mode == "continue_build":
            self.send(ev="run_started", mode="build", info={"model": self.model, "url": "", "usage": {}},
                      dir=str(workspace), model=self.model)
            session = build_mod.BuildSession(
                self.cfg, workspace, self.model, self.auto_yes,
                emit=self.build_event, event_cb=self.agent_event, confirm=self._confirm_from_ui,
                request_approval=self._request_approval, get_preview_errors=lambda: list(self.preview_errors),
                cancel_check=lambda: self.cancel_requested,
            )
            self._start_worker(lambda: session.run(None))
            return

        try:
            agent = self._ensure_agent(workspace)
        except (tb.ToolError, pweb.WebError, dweb.WebError) as exc:
            self.busy = False
            self.send(ev="toast", kind="error", message=str(exc))
            return
        if not agent.task_title:
            agent.task_title = task[:80]
        self.send(ev="run_started", mode="task", info=agent.chat_info(), dir=str(workspace), model=self.model)

        def work() -> None:
            answer = None
            err = ""
            try:
                answer = agent.run(task)
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"
                traceback.print_exc(file=sys.stderr)
            info = agent.chat_info()
            self.busy = False   # free the bridge before the UI hears "done" and reacts instantly
            self.send(ev="agent", kind="done", payload={"answer": answer, "error": err, "info": info})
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
        try:
            pweb.cancel_active()
        except Exception:  # noqa: BLE001
            pass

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
