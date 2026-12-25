#!/usr/bin/env python3
"""geepsick chat — a small web chat UI on top of your own Perplexity / DeepSeek accounts.

CHAT ONLY: this server never runs tools, never touches files, and has no workspace access.
It just forwards your messages to the model and streams the answer back.

    python webchat.py                     # http://127.0.0.1:8731  (local only)
    python webchat.py --lan               # also reachable from your Wi-Fi (same network)
    python webchat.py --tunnel            # + a public https URL via cloudflared

An access code is always required. It is generated if you don't pass --code, and printed.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
sys.path.insert(0, str(HERE))

import agent as agent_mod  # noqa: E402
import dweb  # noqa: E402
import pweb  # noqa: E402

PROVIDERS = ("perplexity", "deepseek")
MAX_PROMPT = 12000
MAX_HISTORY = 40          # messages kept per browser session
SESSION_TTL = 6 * 3600
RATE_MAX = 40             # messages
RATE_WINDOW = 600         # seconds

SESSIONS: dict[str, dict[str, Any]] = {}
SESSIONS_LOCK = threading.Lock()
SESSIONS_FILE = HERE / "webchat_sessions.json"
FILE_CACHE: dict[str, tuple[bytes, float]] = {}   # generated-file url -> (bytes, fetched_at)
FILE_CACHE_LOCK = threading.Lock()
FILE_CACHE_TTL = 300
MODEL_LOCK = threading.Lock()     # one model call at a time (both clients share one cancel slot)
MODELS_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
MODELS_LOCK = threading.Lock()
RATE: dict[str, list[float]] = {}
RATE_LOCK = threading.Lock()


UPLOAD_DIR = Path(os.environ.get("TEMP") or "/tmp") / "geepsick_webchat_uploads"
MAX_UPLOAD = 20 * 1024 * 1024
ALLOWED_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".txt", ".md", ".csv", ".json", ".py", ".js",
               ".ts", ".html", ".css", ".xml", ".yaml", ".yml", ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt",
               ".pptx", ".rtf", ".log", ".toml", ".ini", ".c", ".cpp", ".h", ".java", ".go", ".rs", ".rb", ".php",
               ".sql", ".sh", ".zip"}


# ---------------------------------------------------------------- helpers
def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S") + "  " + msg, flush=True)


WATCH_FILES = ("webchat.py", "pweb.py", "dweb.py", "agent.py")


def server_version() -> str:
    """Fingerprint of the web UI files + server code so the browser can notice a hot upgrade."""
    h = hashlib.sha1()
    files: list[Path] = []
    try:
        files += sorted(p for p in WEB.iterdir() if p.is_file())
    except OSError:
        pass
    for n in WATCH_FILES:
        files.append(HERE / n)
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        h.update(f"{p.name}:{st.st_size}:{st.st_mtime_ns};".encode("utf-8", "replace"))
    return h.hexdigest()[:12]


def _multipart(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    """Minimal multipart/form-data parser (stdlib cgi is gone in 3.13+)."""
    fields: dict[str, str] = {}
    files: dict[str, dict[str, Any]] = {}
    m = re.search(r'boundary="?([^";]+)"?', content_type or "")
    if not m:
        return fields, files
    boundary = ("--" + m.group(1)).encode("latin-1")
    for part in body.split(boundary):
        if not part or part in (b"--", b"--\r\n", b"\r\n"):
            continue
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        head, sep, data = part.partition(b"\r\n\r\n")
        if not sep:
            continue
        headers: dict[str, str] = {}
        for line in head.decode("utf-8", "replace").split("\r\n"):
            if ":" in line:
                k, _, v = line.partition(":")
                headers[k.strip().lower()] = v.strip()
        disp = headers.get("content-disposition", "")
        nm = re.search(r'name="([^"]*)"', disp)
        if not nm:
            continue
        name = nm.group(1)
        fn = re.search(r'filename="([^"]*)"', disp)
        if fn is not None:
            files[name] = {"filename": fn.group(1) or "file", "content_type": headers.get("content-type") or "application/octet-stream", "data": data}
        else:
            fields[name] = data.decode("utf-8", "replace")
    return fields, files


def resolve_model(provider: str, spec: str) -> str:
    if provider == "deepseek":
        return dweb.resolve_model(spec)
    return pweb.resolve_model(spec)


def models_for(provider: str, refresh: bool = False) -> list[dict[str, str]]:
    provider = provider if provider in PROVIDERS else "perplexity"
    if provider == "deepseek":
        return [{"id": m["id"], "label": m["label"]} for m in dweb.MODELS]
    now = time.time()
    with MODELS_LOCK:
        cached = MODELS_CACHE.get("data")
        fresh = cached is not None and (now - float(MODELS_CACHE.get("at") or 0)) < 6 * 3600
        if fresh and not refresh:
            return list(cached)
        try:
            data = pweb.fetch_models(force=refresh)
        except pweb.WebError:
            if cached:
                return list(cached)
            raise
        lst = [
            {"id": mid, "label": str(info.get("label") or mid)}
            for mid, info in (data.get("models") or {}).items()
        ]
        lst.sort(key=lambda m: m["label"].lower())
        MODELS_CACHE["data"] = lst
        MODELS_CACHE["at"] = now
        return list(lst)


def load_sessions() -> None:
    """Restore server-side chat state after a restart/reload (thread ids, model, attachments)."""
    try:
        data = json.loads(SESSIONS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    now = time.time()
    with SESSIONS_LOCK:
        for sid, s in data.items():
            if not isinstance(s, dict):
                continue
            if now - float(s.get("last") or 0) > SESSION_TTL:
                continue
            s.setdefault("provider", "")
            s.setdefault("model", "")
            s.setdefault("thread", {})
            s.setdefault("history", [])
            s.setdefault("messages", 0)
            s.setdefault("attachments", {})
            SESSIONS[str(sid)] = s


def save_sessions() -> None:
    with SESSIONS_LOCK:
        try:
            snap = json.dumps(SESSIONS, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return
    try:
        tmp = SESSIONS_FILE.with_suffix(".tmp")
        tmp.write_text(snap, encoding="utf-8")
        os.replace(tmp, SESSIONS_FILE)
    except OSError:
        pass


def session_get(sid: str) -> dict[str, Any]:
    with SESSIONS_LOCK:
        s = SESSIONS.get(sid)
        if s is None:
            s = {"provider": "", "model": "", "thread": {}, "history": [], "created": time.time(),
                 "last": time.time(), "messages": 0, "attachments": {}}
            SESSIONS[sid] = s
        s.setdefault("attachments", {})
        s["last"] = time.time()
        return s


def session_reset(sid: str) -> dict[str, Any]:
    with SESSIONS_LOCK:
        s = {"provider": "", "model": "", "thread": {}, "history": [], "created": time.time(),
             "last": time.time(), "messages": 0, "attachments": {}}
        SESSIONS[sid] = s
        return s


def gc_sessions() -> None:
    now = time.time()
    with SESSIONS_LOCK:
        dead = [k for k, v in SESSIONS.items() if now - float(v.get("last") or 0) > SESSION_TTL]
        for k in dead:
            SESSIONS.pop(k, None)
    if dead:
        save_sessions()


def rate_ok(ip: str) -> bool:
    now = time.time()
    with RATE_LOCK:
        hits = [t for t in RATE.get(ip, []) if now - t < RATE_WINDOW]
        if len(hits) >= RATE_MAX:
            RATE[ip] = hits
            return False
        hits.append(now)
        RATE[ip] = hits
        return True


def clean_history(history: list[dict[str, str]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for m in history[-MAX_HISTORY:]:
        if not isinstance(m, dict):
            continue
        role = "user" if m.get("role") == "user" else "assistant"
        text = str(m.get("text") or "")[:MAX_PROMPT]
        if text.strip():
            out.append({"role": role, "text": text})
    return out


# ---------------------------------------------------------------- model call
def run_model(provider: str, model: str, prompt: str, thread: dict[str, Any],
              on_progress, attachments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    atts = attachments or []
    if provider == "deepseek":
        ids = [a["ref"] for a in atts if a.get("ref")]
        return dweb.ask(prompt, model=model, thread=thread, timeout=240, on_progress=on_progress,
                        ref_file_ids=ids)
    urls = [a["ref"] for a in atts if a.get("ref")]
    file_atts = [{"url": a["ref"], "filename": a.get("name") or "file"} for a in atts if a.get("ref") and a.get("kind") != "image"]
    return pweb.ask(prompt, model=model, thread=thread, timeout=240, on_progress=on_progress,
                    attachments=urls or None, file_attachments=file_atts or None)


# ---------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    server_version = "geepsick-chat"
    protocol_version = "HTTP/1.1"
    code: str = ""
    lan: bool = False

    # -- low level -------------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj: Any, extra: dict[str, str] | None = None) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", extra)

    def _cookies(self) -> dict[str, str]:
        raw = self.headers.get("Cookie") or ""
        out: dict[str, str] = {}
        for part in raw.split(";"):
            if "=" in part:
                k, _, v = part.partition("=")
                out[k.strip()] = v.strip()
        return out

    def _authed(self) -> bool:
        q = parse_qs(urlparse(self.path).query)
        if q.get("code") and hmac.compare_digest(str(q["code"][0]), self.code):
            return True
        c = self._cookies().get("geepsick_code") or ""
        return bool(c) and hmac.compare_digest(c, self.code)

    def _ip(self) -> str:
        return self.client_address[0] if self.client_address else "?"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    # -- routing ---------------------------------------------------------
    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/config":
            return self.api_config()
        if path == "/api/models":
            return self.api_models()
        if path == "/api/file":
            return self.api_file()
        if path == "/api/version":
            return self.api_version()
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.static(path)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/upload":
            return self.api_upload()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > MAX_PROMPT * 4:
            return self._json(413, {"error": "too large"})
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8", "replace") or "{}")
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if path == "/api/login":
            return self.api_login(body)
        if not self._authed():
            return self._json(401, {"error": "locked"})
        if path == "/api/chat":
            return self.api_chat(body)
        if path == "/api/stop":
            return self.api_stop()
        if path == "/api/reset":
            sid = str(body.get("sid") or "")
            if sid:
                session_reset(sid)
                save_sessions()
            return self._json(200, {"ok": True})
        return self._json(404, {"error": "not found"})

    # -- endpoints -------------------------------------------------------
    def api_login(self, body: dict[str, Any]) -> None:
        given = str(body.get("code") or "").strip()
        if not given or not hmac.compare_digest(given, self.code):
            time.sleep(0.4)
            return self._json(401, {"error": "wrong code"})
        cookie = f"geepsick_code={self.code}; Path=/; HttpOnly; SameSite=Lax; Max-Age={7 * 24 * 3600}"
        return self._json(200, {"ok": True}, {"Set-Cookie": cookie})

    def api_config(self) -> None:
        if not self._authed():
            return self._json(401, {"error": "locked"})
        out: dict[str, Any] = {"providers": []}
        for prov in PROVIDERS:
            try:
                models = models_for(prov)
                err = ""
            except Exception as exc:  # noqa: BLE001
                models, err = [], str(exc)[:200]
            out["providers"].append({
                "id": prov,
                "label": "Perplexity" if prov == "perplexity" else "DeepSeek",
                "models": models,
                "error": err,
            })
        return self._json(200, out)

    def api_models(self) -> None:
        if not self._authed():
            return self._json(401, {"error": "locked"})
        q = parse_qs(urlparse(self.path).query)
        prov = (q.get("provider") or ["perplexity"])[0]
        refresh = (q.get("refresh") or ["0"])[0] == "1"
        try:
            return self._json(200, {"provider": prov, "models": models_for(prov, refresh)})
        except Exception as exc:  # noqa: BLE001
            return self._json(200, {"provider": prov, "models": [], "error": str(exc)[:200]})

    def api_version(self) -> None:
        """Small fingerprint of the deployed UI + server code; the page polls it and offers a reload on change."""
        return self._json(200, {"v": server_version()})

    def api_upload(self) -> None:
        if not self._authed():
            return self._json(401, {"error": "locked"})
        if not rate_ok(self._ip()):
            return self._json(429, {"error": "Slow down a little — too many requests."})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return self._json(400, {"error": "empty upload"})
        if length > MAX_UPLOAD + 2 * 1024 * 1024:
            return self._json(413, {"error": "file too large (limit 20 MB)"})
        body = self.rfile.read(length)
        fields, files = _multipart(self.headers.get("Content-Type") or "", body)
        item = files.get("file")
        if not item:
            return self._json(400, {"error": "no file field"})
        provider = str(fields.get("provider") or "perplexity").lower()
        if provider not in PROVIDERS:
            provider = "perplexity"
        sid = str(fields.get("sid") or "").strip()
        if not sid:
            return self._json(400, {"error": "missing session id"})
        name = Path(str(item.get("filename") or "file")).name[:120] or "file"
        ext = Path(name).suffix.lower()
        if ext not in ALLOWED_EXT:
            return self._json(400, {"error": f"file type {ext or '(none)'} is not supported"})
        data: bytes = item.get("data") or b""
        if len(data) == 0:
            return self._json(400, {"error": "file is empty"})
        if len(data) > MAX_UPLOAD:
            return self._json(413, {"error": "file too large (limit 20 MB)"})
        ctype = str(item.get("content_type") or "application/octet-stream")
        if ctype == "application/octet-stream":
            import mimetypes
            ctype = mimetypes.guess_type(name)[0] or ctype
        try:
            UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            att_id = secrets.token_hex(8)
            tmp = UPLOAD_DIR / f"{att_id}_{name}"
            tmp.write_bytes(data)
        except OSError as exc:
            return self._json(500, {"error": f"could not store upload: {exc}"})
        try:
            if provider == "deepseek":
                up = dweb.upload_file(str(tmp), filename=name)
                # DeepSeek parses uploads asynchronously; asking before SUCCESS -> "invalid ref file id"
                try:
                    dweb.wait_file_ready(up["id"], timeout=45)
                except dweb.WebError as exc:
                    raise dweb.WebError(str(exc))
                rec = {"ref": up["id"], "file_uuid": up["id"]}
            else:
                up = pweb.upload_file(str(tmp), filename=name, content_type=ctype)
                try:
                    pweb.wait_attachment_ready(up.get("file_uuid") or "", timeout=45)
                except pweb.WebError:
                    pass  # processing status is best-effort; the ask itself will tell if it is not ready
                rec = {"ref": up["url"], "file_uuid": up.get("file_uuid") or ""}
        except (pweb.WebError, dweb.WebError) as exc:
            try:
                tmp.unlink()
            except OSError:
                pass
            return self._json(502, {"error": str(exc)[:400]})
        except Exception as exc:  # noqa: BLE001
            return self._json(502, {"error": f"upload failed: {type(exc).__name__}: {exc}"[:300]})
        s = session_get(sid)
        kind = "image" if (ctype.startswith("image/") or ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")) else "file"
        rec.update({"id": att_id, "provider": provider, "name": name, "size": len(data), "kind": kind,
                    "content_type": ctype})
        with SESSIONS_LOCK:
            bucket = s.setdefault("attachments", {})
            # keep the session bounded
            if len(bucket) >= 30:
                for old in list(bucket.keys())[:-20]:
                    bucket.pop(old, None)
            bucket[att_id] = rec
        save_sessions()
        log(f"upload {provider} {name} ({len(data)} bytes) -> {kind}")
        return self._json(200, {"id": att_id, "name": name, "size": len(data), "kind": kind, "provider": provider})

    def api_file(self) -> None:
        """Serve a file generated by the model (inline for the viewer, attachment for download).

        Asks Perplexity for a fresh signed URL, fetches the bytes with curl and caches them for a few minutes.
        """
        if not self._authed():
            return self._json(401, {"error": "locked"})
        q = parse_qs(urlparse(self.path).query)
        url = (q.get("url") or [""])[0].strip()
        name = (q.get("name") or ["file"])[0].strip()[:120] or "file"
        asset_id = (q.get("asset_id") or [""])[0].strip()
        inline = (q.get("inline") or ["0"])[0] == "1"
        if not re.match(r"^https://[A-Za-z0-9._-]*\.s3\.amazonaws\.com/", url):
            return self._json(400, {"error": "bad file url"})
        import mimetypes

        now = time.time()
        with FILE_CACHE_LOCK:
            hit = FILE_CACHE.get(url)
            if hit and now - hit[3] > FILE_CACHE_TTL:
                FILE_CACHE.pop(url, None)
                hit = None
        if hit:
            data = hit[0]
        else:
            try:
                signed = pweb.sign_artifact(url, name, asset_id or None)
            except pweb.WebError as exc:
                return self._json(502, {"error": str(exc)[:300]})
            import tempfile

            fd, tmp = tempfile.mkstemp(prefix="geepsick_dl_")
            os.close(fd)
            try:
                proc = subprocess.run(
                    [shutil.which("curl") or "curl", "-s", "-L", "--max-time", "120", "-o", tmp, "-w", "%{http_code}", signed],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=140,
                )
                code = (proc.stdout or b"").decode("utf-8", "replace").strip()[-3:]
                if code not in ("200",):
                    return self._json(502, {"error": f"download failed (HTTP {code or '?'})"})
                data = Path(tmp).read_bytes()
                if len(data) > 60 * 1024 * 1024:
                    return self._json(413, {"error": "file too large"})
            except Exception as exc:  # noqa: BLE001
                return self._json(502, {"error": f"download failed: {exc}"[:200]})
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            with FILE_CACHE_LOCK:
                if len(FILE_CACHE) > 40:
                    FILE_CACHE.clear()
                FILE_CACHE[url] = (data, time.time())

        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if name.lower().endswith(".pdf"):
            ctype = "application/pdf"
        safe = re.sub(r'[^A-Za-z0-9._\- ()]', "_", name) or "file"
        disp = "inline" if inline else "attachment"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", f'{disp}; filename="{safe}"')
        # the viewer fetches and re-uses the bytes; allow the browser to keep them briefly per asset
        self.send_header("Cache-Control", "private, max-age=120")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def api_stop(self) -> None:
        try:
            pweb.cancel_active()
        except Exception:  # noqa: BLE001
            pass
        try:
            dweb.cancel_active()
        except Exception:  # noqa: BLE001
            pass
        return self._json(200, {"ok": True})

    def api_chat(self, body: dict[str, Any]) -> None:
        if not rate_ok(self._ip()):
            return self._json(429, {"error": "Slow down a little — too many messages. Try again in a few minutes."})
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            return self._json(400, {"error": "empty message"})
        if len(prompt) > MAX_PROMPT:
            return self._json(400, {"error": f"message too long (max {MAX_PROMPT} chars)"})
        provider = str(body.get("provider") or "perplexity").lower()
        if provider not in PROVIDERS:
            provider = "perplexity"
        sid = str(body.get("sid") or "").strip() or secrets.token_urlsafe(18)
        history = clean_history(body.get("history") if isinstance(body.get("history"), list) else [])
        att_ids = [str(x) for x in (body.get("attachments") or []) if isinstance(x, (str, int))][:10]

        # start the SSE response
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        q: "queue.Queue[dict[str, Any] | None]" = queue.Queue()

        def emit(ev: dict[str, Any]) -> None:
            q.put(ev)

        def worker() -> None:
            try:
                try:
                    pweb.clear_cancel()
                    dweb.clear_cancel()
                except Exception:  # noqa: BLE001
                    pass
                s = session_get(sid)
                model = str(body.get("model") or "").strip()
                if s["provider"] != provider or not model:
                    s["thread"] = {}
                if not model:
                    model = str(s.get("model") or "")
                if not model:
                    model = models_for(provider)[0]["id"]
                model = resolve_model(provider, model)
                s["provider"] = provider
                s["model"] = model
                if not s["thread"]:
                    # a brand new conversation: give the model the recent chat for context
                    if len(history) > 1:
                        convo = "\n\n".join(
                            ("User: " if m["role"] == "user" else "Assistant: ") + m["text"]
                            for m in history[:-1][-8:]
                        )
                        prompt_full = ("Continue this conversation. Here is the recent history:\n\n"
                                       + convo + "\n\nUser: " + prompt)
                    else:
                        prompt_full = prompt
                else:
                    prompt_full = prompt
                atts: list[dict[str, Any]] = []
                for aid in att_ids:
                    rec = (s.get("attachments") or {}).get(aid)
                    if rec and rec.get("provider") == provider:
                        atts.append(rec)
                if att_ids and not atts:
                    emit({"type": "error", "message": "That attachment is no longer available (or belongs to the other provider). Upload it again."})
                    return
                if atts and not s["thread"] and len(history) > 1:
                    prompt_full = prompt  # attachments + history: keep it simple, send the prompt alone
                if not MODEL_LOCK.acquire(timeout=120):
                    emit({"type": "error", "message": "The model is busy right now. Try again in a moment."})
                    return
                try:
                    last = {"text": ""}

                    def on_progress(text: str) -> None:
                        text = text or ""
                        if text != last["text"]:
                            last["text"] = text
                            emit({"type": "delta", "text": text})

                    res = run_model(provider, model, prompt_full, s["thread"], on_progress, attachments=atts)
                finally:
                    MODEL_LOCK.release()
                meta = {k: v for k, v in (res.get("meta") or {}).items() if v not in (None, "")}
                s["thread"] = {**(s.get("thread") or {}), **meta}
                text = str(res.get("text") or "").strip()
                thinking = str(res.get("thinking") or "").strip()
                files = res.get("files") if isinstance(res.get("files"), list) else []
                s["messages"] = int(s.get("messages") or 0) + 1
                save_sessions()
                emit({"type": "done", "text": text, "thinking": thinking, "model": model,
                      "provider": provider, "sid": sid, "files": files})
            except (pweb.Cancelled, dweb.Cancelled):
                save_sessions()   # keep a DeepSeek session id created before the cancel
                emit({"type": "error", "message": "Stopped."})
            except (pweb.WebError, dweb.WebError) as exc:
                save_sessions()
                emit({"type": "error", "message": str(exc)[:400]})
            except Exception as exc:  # noqa: BLE001
                save_sessions()
                emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"[:400]})
            finally:
                q.put(None)

        threading.Thread(target=worker, daemon=True).start()

        # first event tells the browser its session id
        self._sse({"type": "ready", "sid": sid})
        while True:
            try:
                ev = q.get(timeout=15)
            except queue.Empty:
                self._sse({"type": "ping"})
                continue
            if ev is None:
                break
            self._sse(ev)
        self._sse({"type": "close"})

    def _sse(self, ev: dict[str, Any]) -> None:
        try:
            self.wfile.write(("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()
        except (OSError, ValueError):
            pass

    # -- static ----------------------------------------------------------
    def static(self, path: str) -> None:
        if path in ("/", "/index.html"):
            f = WEB / "index.html"
        else:
            rel = path.lstrip("/")
            if not rel or "/" in rel or "\\" in rel or rel.startswith("."):
                return self._json(404, {"error": "not found"})
            f = (WEB / rel).resolve()
            if f.parent != WEB.resolve() or f.suffix.lower() not in (
                    ".html", ".css", ".js", ".mjs", ".map", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp",
                    ".ico", ".woff2", ".woff", ".ttf", ".json", ".txt", ".webmanifest"):
                return self._json(404, {"error": "not found"})
        if not f.is_file():
            return self._json(404, {"error": "not found"})
        ctypes = {"html": "text/html; charset=utf-8", "css": "text/css; charset=utf-8", "js": "application/javascript; charset=utf-8",
                  "mjs": "application/javascript; charset=utf-8", "map": "application/json; charset=utf-8", "json": "application/json; charset=utf-8",
                  "svg": "image/svg+xml", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
                  "webp": "image/webp", "ico": "image/x-icon", "woff2": "font/woff2", "woff": "font/woff", "ttf": "font/ttf",
                  "txt": "text/plain; charset=utf-8", "webmanifest": "application/manifest+json"}
        ctype = ctypes.get(f.suffix.lstrip(".").lower(), "application/octet-stream")
        body = f.read_bytes()
        self._send(200, body, ctype)


# ---------------------------------------------------------------- tunnel
NAMED_TUNNEL_CONFIG = HERE / "webchat_tunnel.yml"


def _named_tunnel() -> tuple[str, str] | None:
    """Read webchat_tunnel.yml -> (tunnel name, public hostname) if a named tunnel is configured."""
    if not NAMED_TUNNEL_CONFIG.is_file():
        return None
    text = NAMED_TUNNEL_CONFIG.read_text(encoding="utf-8", errors="replace")
    mt = re.search(r"(?m)^tunnel:\s*(\S+)", text)
    mh = re.search(r"hostname:\s*(\S+)", text)
    if mt and mh:
        return mt.group(1).strip(), mh.group(1).strip()
    return None


def start_tunnel(port: int) -> subprocess.Popen | None:
    exe = shutil.which("cloudflared") or shutil.which("cloudflared.exe")
    if not exe:
        log("cloudflared not found — install it to get a public URL (or share over your LAN with --lan)")
        return None
    named = _named_tunnel()
    if named:
        name, host = named
        proc = subprocess.Popen(
            [exe, "tunnel", "--config", str(NAMED_TUNNEL_CONFIG), "run", name],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
        )
        said: list[bool] = []

        def reader_named() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                if "Registered tunnel connection" in line and not said:
                    said.append(True)
                    log("public url: https://" + host)

        threading.Thread(target=reader_named, daemon=True).start()
        return proc
    proc = subprocess.Popen(
        [exe, "tunnel", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    found: list[str] = []

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            m = re.search(r"https://[a-z0-9\-]+\.trycloudflare\.com", line)
            if m and not found:
                found.append(m.group(0))
                log("public url: " + m.group(0))

    threading.Thread(target=reader, daemon=True).start()
    return proc


# ---------------------------------------------------------------- hot reload
def _watch_stamp() -> int:
    latest = 0
    files = [HERE / n for n in WATCH_FILES]
    try:
        files += [p for p in WEB.iterdir() if p.is_file()]
    except OSError:
        pass
    for p in files:
        try:
            latest = max(latest, p.stat().st_mtime_ns)
        except OSError:
            pass
    return latest


def run_supervisor(args: argparse.Namespace, host: str, code: str) -> int:
    """Keep the tunnel up in this parent process and restart the server child whenever code/web files change."""
    port = args.port
    tunnel = start_tunnel(port) if args.tunnel else None
    child_cmd = [sys.executable, "-u", str(Path(__file__).resolve()), "--port", str(port), "--code", code]
    if args.lan:
        child_cmd.append("--lan")
    elif host == "0.0.0.0":
        child_cmd += ["--host", "0.0.0.0"]
    env = os.environ.copy()
    env["GEEPSICK_WATCH_CHILD"] = "1"
    print("  watcher: hot-reload ON (edits to web/ or server code restart the server; tunnel stays up)", flush=True)
    print("  ------------------------------------------------------------", flush=True)
    child: subprocess.Popen | None = None
    try:
        while True:
            stamp = _watch_stamp()
            child = subprocess.Popen(child_cmd, env=env)
            log(f"watcher: server started (pid {child.pid})")
            reload = False
            while True:
                time.sleep(0.6)
                if child.poll() is not None:
                    log("watcher: server exited")
                    return int(child.returncode or 0)
                if _watch_stamp() != stamp:
                    log("watcher: change detected — reloading server")
                    reload = True
                    break
            if reload:
                try:
                    child.terminate()
                    child.wait(timeout=6)
                except Exception:  # noqa: BLE001
                    try:
                        child.kill()
                    except Exception:  # noqa: BLE001
                        pass
                time.sleep(0.4)
    except KeyboardInterrupt:
        pass
    finally:
        if child is not None and child.poll() is None:
            try:
                child.terminate()
            except Exception:  # noqa: BLE001
                pass
        if tunnel is not None:
            try:
                tunnel.terminate()
            except OSError:
                pass
    return 0


# ---------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="webchat.py", description="geepsick chat — web chat on your Perplexity/DeepSeek account")
    ap.add_argument("--port", type=int, default=8731)
    ap.add_argument("--host", default="")
    ap.add_argument("--lan", action="store_true", help="also listen on your local network (0.0.0.0)")
    ap.add_argument("--tunnel", action="store_true", help="also expose a public https URL with cloudflared")
    ap.add_argument("--code", default="", help="access code (generated if omitted)")
    ap.add_argument("--watch", action="store_true",
                    help="hot-reload: restart the server automatically when web/ or the server code changes (tunnel stays up)")
    args = ap.parse_args(argv)

    agent_mod.load_dotenv(HERE / ".env")
    code = (args.code or "").strip() or "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(8))
    Handler.code = code
    host = args.host or ("0.0.0.0" if (args.lan or args.tunnel) else "127.0.0.1")
    child_mode = os.environ.get("GEEPSICK_WATCH_CHILD") == "1"

    if args.watch and not child_mode:
        return run_supervisor(args, host, code)

    srv: ThreadingHTTPServer | None = None
    last_exc: Exception | None = None
    for _ in range(40):   # a reload can overlap the old process letting go of the port
        try:
            srv = ThreadingHTTPServer((host, args.port), Handler)
            break
        except OSError as exc:
            last_exc = exc
            time.sleep(0.25)
    if srv is None:
        print(f"cannot listen on {host}:{args.port}: {last_exc}", file=sys.stderr)
        return 2
    srv.daemon_threads = True
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}/?code={code}"

    if not child_mode:
        print("")
        print("  geepsick chat  —  chat only, no tools, no files")
        print("  ------------------------------------------------------------")
        print(f"  local:   {url}")
        if host == "0.0.0.0":
            ips = []
            try:
                import socket
                for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                    ip = info[4][0]
                    if ip not in ips and not ip.startswith("127."):
                        ips.append(ip)
            except OSError:
                pass
            for ip in ips[:4]:
                print(f"  lan:     http://{ip}:{port}/?code={code}")
        print(f"  code:    {code}")
        print("  ------------------------------------------------------------")
        print("  Ctrl+C to stop")
        print("")
    else:
        log(f"server reloaded — version {server_version()} — {url}")

    load_sessions()
    tunnel = start_tunnel(port) if (args.tunnel and not child_mode) else None
    gc_thread_stop = threading.Event()

    def gc_loop() -> None:
        while not gc_thread_stop.wait(300):
            gc_sessions()

    threading.Thread(target=gc_loop, daemon=True).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        gc_thread_stop.set()
        save_sessions()
        srv.server_close()
        if tunnel is not None:
            try:
                tunnel.terminate()
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
