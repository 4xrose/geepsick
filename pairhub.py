"""Loopback pairing hub: lets the geepsick browser extension push fresh sessions into the running app.

The extension discovers the hub on 127.0.0.1:8791-8799, pairs once (Origin must be
chrome-extension://), then POSTs {"perplexity": ..., "deepseek": ...} to /sync with the
X-Geepsick-Token header. Tokens are live-verified by the bridge before anything is written to .env.

Endpoints (JSON only, bounded bodies):
  GET  /ping    -> {"app":"geepsick","ok":true}                     (no auth; discovery)
  POST /pair    -> {"token":"...","port":N}                      (extension Origin only)
  POST /sync    -> {"results":{provider:{ok,user,error}}}        (X-Geepsick-Token)
  GET  /status  -> {"app":"geepsick","port":N,"paired":bool,"last_sync":{...}}  (X-Geepsick-Token)
"""
from __future__ import annotations

import hmac
import http.server
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

from paths import HOME as STATE_HOME

PORT_FIRST = 8791
PORT_LAST = 8799
PAIR_PATH = STATE_HOME / "pair.json"
MAX_BODY = 64 * 1024
ALLOWED_HEADERS = "Content-Type, X-Geepsick-Token"


def _load_pair_file() -> dict[str, Any]:
    try:
        data = json.loads(PAIR_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _write_pair_file(data: dict[str, Any]) -> None:
    try:
        PAIR_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PAIR_PATH.with_name("pair.json.tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(PAIR_PATH)
    except OSError:
        pass


def load_or_create_token() -> tuple[str, bool]:
    """Persisted per-install pairing token so the extension stays paired across restarts."""
    data = _load_pair_file()
    tok = str(data.get("token") or "").strip()
    if len(tok) >= 24:
        return tok, bool(data.get("paired"))
    tok = secrets.token_hex(24)
    _write_pair_file({"token": tok, "paired": False})
    return tok, False


class _PairHandler(http.server.BaseHTTPRequestHandler):
    server_version = "geepsick-pair/1"

    def log_message(self, fmt: str, *args: Any) -> None:  # keep stderr quiet
        return

    # ------------------------------------------------------------ helpers
    def _origin(self) -> str:
        return str(self.headers.get("Origin") or "").strip()

    def _from_extension(self) -> bool:
        return self._origin().startswith("chrome-extension://")

    def _cors(self) -> None:
        if self._from_extension():
            self.send_header("Access-Control-Allow-Origin", self._origin())
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", ALLOWED_HEADERS)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Max-Age", "600")

    def _json(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length <= 0 or length > MAX_BODY:
            return None
        try:
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _authorized(self) -> bool:
        got = str(self.headers.get("X-Geepsick-Token") or "")
        return bool(got) and hmac.compare_digest(got, self.server.token)  # type: ignore[attr-defined]

    # ------------------------------------------------------------ routes
    def do_OPTIONS(self) -> None:  # noqa: N802
        if self._from_extension():
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._json(403, {"error": "extension origin required"})

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/ping":
            self._json(200, {"app": "geepsick", "ok": True, "port": self.server.server_address[1]})
            return
        if path == "/status":
            if not self._authorized():
                self._json(401, {"error": "bad token"})
                return
            self._json(200, self.server.snapshot())  # type: ignore[attr-defined]
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/pair":
            if not self._from_extension():
                self._json(403, {"error": "extension origin required"})
                return
            self.server.mark_paired()  # type: ignore[attr-defined]
            self._json(200, {"token": self.server.token, "port": self.server.server_address[1]})  # type: ignore[attr-defined]
            return
        if path == "/sync":
            if not self._authorized():
                self._json(401, {"error": "bad token"})
                return
            body = self._body()
            if body is None:
                self._json(400, {"error": "expected a JSON object body under 64 KiB"})
                return
            tokens: dict[str, str] = {}
            for prov in ("perplexity", "deepseek"):
                val = body.get(prov)
                if isinstance(val, str) and val.strip():
                    tokens[prov] = val.strip()
            if not tokens:
                self._json(400, {"error": "nothing to sync — send perplexity and/or deepseek"})
                return
            try:
                results = self.server.apply_cb(tokens)  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001
                self._json(500, {"error": f"sync failed: {type(exc).__name__}"})
                return
            snap = {"at": time.time(), "trigger": str(body.get("trigger") or ""), "results": results}
            self.server.record_sync(snap)  # type: ignore[attr-defined]
            self._json(200, {"results": results, "at": snap["at"]})
            return
        self._json(404, {"error": "not found"})


class PairHub(http.server.ThreadingHTTPServer):
    """One hub per running geepsick bridge; binds the first free loopback port in [PORT_FIRST, PORT_LAST]."""

    daemon_threads = True
    allow_reuse_address = False  # on Windows SO_REUSEADDR lets two sockets share a port — refuse that

    def __init__(self, port: int, token: str, paired: bool, apply_cb: Callable[[dict[str, str]], dict[str, Any]]):
        super().__init__(("127.0.0.1", port), _PairHandler)
        self.token = token
        self.paired = paired
        self.apply_cb = apply_cb
        self.last_sync: dict[str, Any] | None = None
        self.sync_requested = 0.0
        self._lock = threading.Lock()

    def mark_paired(self) -> None:
        with self._lock:
            self.paired = True
            data = _load_pair_file()
            data.update({"token": self.token, "paired": True, "paired_at": time.time()})
            _write_pair_file(data)

    def record_sync(self, snap: dict[str, Any]) -> None:
        with self._lock:
            self.last_sync = snap

    def request_sync(self) -> None:
        """Ask the extension to push fresh sessions on its next poll."""
        with self._lock:
            self.sync_requested = time.time()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "app": "geepsick",
                "ok": True,
                "port": self.server_address[1],
                "paired": self.paired,
                "last_sync": self.last_sync,
                "sync_requested": self.sync_requested,
            }


def start(apply_cb: Callable[[dict[str, str]], dict[str, Any]]) -> PairHub:
    """Bind the first free loopback port, start serving in a daemon thread, return the hub."""
    token, paired = load_or_create_token()
    last_exc: OSError | None = None
    for port in range(PORT_FIRST, PORT_LAST + 1):
        try:
            hub = PairHub(port, token, paired, apply_cb)
        except OSError as exc:
            last_exc = exc
            continue
        threading.Thread(target=hub.serve_forever, name="geepsick-pairhub", daemon=True).start()
        return hub
    raise OSError(f"no free pairing port in {PORT_FIRST}-{PORT_LAST}: {last_exc}")
