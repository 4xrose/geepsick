"""OpenAI-compatible local API for geepsick (toggleable from the desktop Settings modal).

Any agentic client that speaks the OpenAI Chat Completions protocol (opencode, kilocode,
Cursor, Continue, Aider, plain curl) can point at this endpoint and use geepsick's Perplexity /
DeepSeek sessions as an ordinary model provider.

Endpoints (all behind `Authorization: Bearer <api_key>` except /v1/health):
  GET  /v1/health              -> {"ok": true, "app": "geepsick", "model": "..."}
  GET  /v1/models              -> OpenAI model list (current model first)
  GET  /v1/models/<id>         -> one model object
  POST /v1/chat/completions    -> OpenAI chat completion (stream true/false)

The OpenAI protocol is stateless: clients resend the whole message history on every call,
so the transcript is flattened into one prompt per request (web clients are single-threaded).
Requests are serialised (one web session at a time). No tool-calling: assistant `tool_calls`
are not produced; tool result messages are folded into the transcript text.
"""
from __future__ import annotations

import hmac
import http.server
import json
import threading
import time
import uuid
from typing import Any, Callable

MAX_BODY = 2 * 1024 * 1024
DEFAULT_PORT = 8790


def _err(message: str, status: int, etype: str = "invalid_request_error", code: str = "") -> tuple[int, dict[str, Any]]:
    return status, {"error": {"message": message, "type": etype, "param": None, "code": code or None}}


def _content_text(content: Any) -> str:
    """OpenAI message content is a string or a list of parts (text/image_url/...)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out: list[str] = []
        for part in content:
            if isinstance(part, str):
                out.append(part)
            elif isinstance(part, dict):
                if part.get("type") in ("text", "input_text") and isinstance(part.get("text"), str):
                    out.append(part["text"])
                elif part.get("type") in ("image_url", "input_image"):
                    out.append("[image omitted - this endpoint is text only]")
        return "\n".join(out)
    if content is None:
        return ""
    return str(content)


def flatten_messages(messages: Any) -> str:
    """Turn an OpenAI messages array into one prompt for a single-shot web chat."""
    if not isinstance(messages, list) or not messages:
        return ""
    system_parts: list[str] = []
    turns: list[tuple[str, str]] = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").lower()
        text = _content_text(m.get("content")).strip()
        if role in ("system", "developer"):
            if text:
                system_parts.append(text)
            continue
        if role == "tool":
            name = str(m.get("name") or m.get("tool_call_id") or "tool")
            turns.append((f"tool result {name}", text))
            continue
        if not text and role == "assistant":
            # assistant turns with tool_calls carry no text; name them so the transcript stays readable
            calls = m.get("tool_calls")
            if isinstance(calls, list) and calls:
                bits = []
                for c in calls:
                    fn = (c or {}).get("function") or {}
                    bits.append(str(fn.get("name") or "tool") + "(" + str(fn.get("arguments") or "") + ")")
                text = "called " + ", ".join(bits)
        if text:
            turns.append((role, text))
    if not turns:
        return "\n\n".join(system_parts)
    system = "\n\n".join(system_parts).strip()
    # single user turn: prompt is system + user, no transcript ceremony
    if len(turns) == 1 and turns[0][0] == "user":
        return (system + "\n\n" + turns[0][1]).strip() if system else turns[0][1]
    lines: list[str] = []
    if system:
        lines.append("[system]\n" + system)
    for role, text in turns:
        lines.append(f"[{role}]\n{text}")
    lines.append("[instruction]\nReply as the assistant to the last user message. Output only the reply text, no role marker.")
    return "\n\n".join(lines)


class ApiServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, addr: tuple[str, int], key: str, route_cb: Callable[[str], tuple[str, str]],
                 ask_cb: Callable[[str, str, str, Callable[[str], None] | None, int], dict[str, Any]],
                 models_cb: Callable[[], list[dict[str, Any]]] | None = None,
                 extra_cb: Callable[[str, str, dict[str, Any] | None], tuple[int, dict[str, Any]] | None] | None = None):
        super().__init__(addr, _ApiHandler)
        self.api_key = key
        self.route_cb = route_cb
        self.ask_cb = ask_cb
        self.models_cb = models_cb or (lambda: [])
        self.extra_cb = extra_cb
        self.ask_lock = threading.Lock()   # web clients share one cancel slot -> one call at a time
        self.started_at = time.time()


class _ApiHandler(http.server.BaseHTTPRequestHandler):
    server: ApiServer
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    # ---------------------------------------------------------------- plumbing
    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _json(self, status: int, obj: Any) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self._cors()
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _read_json(self) -> tuple[Any, tuple[int, dict[str, Any]] | None]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None, _err("bad Content-Length", 400)
        if length <= 0:
            return None, _err("empty body", 400)
        if length > MAX_BODY:
            return None, _err(f"body too large (max {MAX_BODY} bytes)", 413)
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8", "replace")), None
        except ValueError:
            return None, _err("body is not valid JSON", 400)

    def _authorized(self) -> bool:
        auth = self.headers.get("Authorization") or ""
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else (self.headers.get("X-Api-Key") or "").strip()
        return bool(token) and hmac.compare_digest(token, self.server.api_key)

    # ---------------------------------------------------------------- verbs
    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        raw_path = self.path or "/"
        path = raw_path.split("?", 1)[0].rstrip("/") or "/"
        if path in ("/v1/health", "/health"):
            self._json(200, {"ok": True, "app": "geepsick", "uptime": round(time.time() - self.server.started_at, 1)})
            return
        if not self._authorized():
            st, obj = _err("missing or invalid API key (Authorization: Bearer <key>)", 401, "authentication_error")
            self._json(st, obj)
            return
        if self.server.extra_cb is not None and (path.startswith("/v1/sessions") or path.startswith("/v1/events") or path.startswith("/v1/tasks")):
            try:
                res = self.server.extra_cb("GET", raw_path, None)
            except Exception as exc:  # noqa: BLE001
                res = _err(f"session control failed: {type(exc).__name__}: {exc}", 500, "server_error")
            if res is not None:
                self._json(res[0], res[1])
                return
        if path == "/v1/models":
            self._json(200, {"object": "list", "data": self.server.models_cb()})
            return
        if path.startswith("/v1/models/"):
            mid = path[len("/v1/models/"):]
            for m in self.server.models_cb():
                if m.get("id") == mid:
                    self._json(200, m)
                    return
            st, obj = _err(f"model not found: {mid}", 404, "not_found_error")
            self._json(st, obj)
            return
        st, obj = _err(f"unknown route: {path}", 404, "not_found_error")
        self._json(st, obj)

    def do_POST(self) -> None:  # noqa: N802
        raw_path = self.path or "/"
        path = raw_path.split("?", 1)[0].rstrip("/") or "/"
        extra_route = path.startswith("/v1/sessions") or path.startswith("/v1/tasks") or path.startswith("/v1/events")
        if path != "/v1/chat/completions" and not extra_route:
            st, obj = _err(f"unknown route: {path}", 404, "not_found_error")
            self._json(st, obj)
            return
        if not self._authorized():
            st, obj = _err("missing or invalid API key (Authorization: Bearer <key>)", 401, "authentication_error")
            self._json(st, obj)
            return
        if extra_route:
            body: Any = None
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length > 0:
                body, bad = self._read_json()
                if bad is not None:
                    self._json(bad[0], bad[1])
                    return
            if self.server.extra_cb is None:
                st, obj = _err(f"unknown route: {path}", 404, "not_found_error")
                self._json(st, obj)
                return
            try:
                res = self.server.extra_cb("POST", raw_path, body if isinstance(body, dict) else {})
            except Exception as exc:  # noqa: BLE001
                res = _err(f"session control failed: {type(exc).__name__}: {exc}", 500, "server_error")
            if res is not None:
                self._json(res[0], res[1])
                return
            st, obj = _err(f"unknown route: {path}", 404, "not_found_error")
            self._json(st, obj)
            return
        body, bad = self._read_json()
        if bad is not None:
            self._json(bad[0], bad[1])
            return
        if not isinstance(body, dict):
            st, obj = _err("body must be a JSON object", 400)
            self._json(st, obj)
            return
        prompt = flatten_messages(body.get("messages"))
        if not prompt.strip():
            st, obj = _err("messages is empty or has no text content", 400)
            self._json(st, obj)
            return
        requested = str(body.get("model") or "auto").strip() or "auto"
        try:
            provider, model = self.server.route_cb(requested)
        except Exception as exc:  # noqa: BLE001
            st, obj = _err(f"cannot resolve model '{requested}': {exc}", 400)
            self._json(st, obj)
            return
        stream = bool(body.get("stream"))
        timeout = 240
        if stream:
            self._stream(provider, model, prompt, timeout)
        else:
            self._complete(provider, model, prompt, timeout)

    # ---------------------------------------------------------------- completion paths
    def _complete(self, provider: str, model: str, prompt: str, timeout: int) -> None:
        t0 = time.time()
        try:
            self._clear_cancel(provider)
            with self.server.ask_lock:
                res = self.server.ask_cb(provider, model, prompt, None, timeout)
        except Exception as exc:  # noqa: BLE001
            st, obj = _err(f"upstream error: {type(exc).__name__}: {exc}", 500, "upstream_error")
            self._json(st, obj)
            return
        text = str(res.get("text") or "")
        usage = _usage(prompt, text)
        self._json(200, {
            "id": "chatcmpl-" + uuid.uuid4().hex[:24],
            "object": "chat.completion",
            "created": int(time.time()),
            "model": f"{model}",
            "provider": provider,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }],
            "usage": usage,
            "x_geepsick": {"provider": provider, "model": model, "seconds": round(time.time() - t0, 2),
                        "thread": str(((res.get("meta") or {}).get("backend_uuid") or (res.get("meta") or {}).get("context_uuid") or ""))},
        })

    def _stream(self, provider: str, model: str, prompt: str, timeout: int) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self._cors()
        self.end_headers()
        self.close_connection = True
        cid = "chatcmpl-" + uuid.uuid4().hex[:24]
        created = int(time.time())
        state = {"sent": 0, "dead": False, "aborted": False}
        lock = threading.Lock()

        def write_chunk(payload: dict[str, Any]) -> bool:
            if state["dead"]:
                return False
            try:
                self.wfile.write(("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
                return True
            except (BrokenPipeError, ConnectionResetError, OSError):
                state["dead"] = True
                state["aborted"] = True
                self._cancel(provider)
                return False

        def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
            return {
                "id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                "provider": provider,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }

        write_chunk(chunk({"role": "assistant", "content": ""}))

        def on_progress(snapshot: str) -> None:
            with lock:
                text = str(snapshot or "")
                sent = int(state["sent"])
                if len(text) <= sent:
                    if sent and not text.startswith(state.get("last", "")[:1]):
                        pass
                    return
                if sent:
                    prev = state.get("last", "")
                    if text.startswith(prev):
                        delta = text[len(prev):]
                    else:
                        # provider switched channels (DeepSeek thinking -> answer): stream only the new tail
                        delta = text[sent:]
                else:
                    delta = text
                state["last"] = text
                state["sent"] = len(text)
                if delta:
                    write_chunk(chunk({"content": delta}))

        state["last"] = ""
        t0 = time.time()
        try:
            self._clear_cancel(provider)
            with self.server.ask_lock:
                res = self.server.ask_cb(provider, model, prompt, on_progress, timeout)
        except Exception as exc:  # noqa: BLE001
            if not state["dead"]:
                write_chunk({"error": {"message": f"{type(exc).__name__}: {exc}", "type": "upstream_error"}})
                try:
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except OSError:
                    pass
            return
        # final tail: provider return value may hold text the progress callback never saw
        final = str(res.get("text") or "")
        with lock:
            last = state.get("last", "")
            if final and len(final) > len(last):
                delta = final[len(last):] if final.startswith(last) else final[len(last):]
                if delta:
                    state["last"] = final
                    state["sent"] = len(final)
                    write_chunk(chunk({"content": delta}))
        if not state["dead"]:
            write_chunk(chunk({}, finish="stop"))
            usage = _usage(prompt, str(res.get("text") or ""))
            try:
                self.wfile.write(("data: " + json.dumps({
                    "id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                    "provider": provider, "choices": [], "usage": usage,
                    "x_geepsick": {"provider": provider, "model": model, "seconds": round(time.time() - t0, 2)},
                }) + "\n\n").encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except OSError:
                pass

    def _cancel(self, provider: str) -> None:
        try:
            if provider == "deepseek":
                import dweb
                dweb.cancel_active()
            else:
                import pweb
                pweb.cancel_active()
        except Exception:  # noqa: BLE001
            pass

    def _clear_cancel(self, provider: str) -> None:
        try:
            if provider == "deepseek":
                import dweb
                dweb.clear_cancel()
            else:
                import pweb
                pweb.clear_cancel()
        except Exception:  # noqa: BLE001
            pass


def _usage(prompt: str, completion: str) -> dict[str, int]:
    p = max(1, len(prompt) // 4)
    c = max(1, len(completion) // 4)
    return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}


def start(port: int, key: str, route_cb: Callable[[str], tuple[str, str]],
          ask_cb: Callable[[str, str, str, Callable[[str], None] | None, int], dict[str, Any]],
          models_cb: Callable[[], list[dict[str, Any]]] | None = None,
          extra_cb: Callable[[str, str, dict[str, Any] | None], tuple[int, dict[str, Any]] | None] | None = None) -> ApiServer:
    """Bind 127.0.0.1:<port>; raises OSError if the port is taken."""
    srv = ApiServer(("127.0.0.1", int(port)), key, route_cb, ask_cb, models_cb, extra_cb)
    threading.Thread(target=srv.serve_forever, daemon=True, name="geepsick-api").start()
    return srv


def stop(srv: ApiServer | None) -> None:
    if srv is None:
        return
    try:
        srv.shutdown()
    except Exception:  # noqa: BLE001
        pass
    try:
        srv.server_close()
    except Exception:  # noqa: BLE001
        pass
