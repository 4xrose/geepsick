"""DeepSeek web client for the geepsick agent (chat.deepseek.com) - no API key.

Auth is the DeepSeek web token that the site keeps in localStorage["userToken"]
(its ".value" field): put it in DEEPSEEK_TOKEN (environment or agent/.env).

Every completion call needs a proof-of-work header (X-DS-PoW-Response). The site
solves it with its own JS worker (DeepSeekHashV1); we run that same worker in
Node (ds_pow.js + ds_worker.js + ds_worker_data.js next to this file).
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
BASE = "https://chat.deepseek.com"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
)
COMPLETION_PATH = "/api/v0/chat/completion"

# Chat models offered on chat.deepseek.com (model_type + thinking switch).
MODELS: list[dict[str, Any]] = [
    {"id": "deepseek-chat", "label": "DeepSeek Chat", "provider": "DEEPSEEK", "model_type": "default", "thinking": False},
    {"id": "deepseek-deepthink", "label": "DeepSeek DeepThink", "provider": "DEEPSEEK", "model_type": "default", "thinking": True},
]


class WebError(RuntimeError):
    pass


class Cancelled(WebError):
    """Raised when the in-flight request is stopped with cancel_active()."""


# --- cancellation support (GUI Stop button) ---------------------------------
_ACTIVE_PROC: subprocess.Popen | None = None
_CANCEL_REQUESTED = False
BACKOFF_ENABLED = True   # cache proof-of-work headers + retry on stale PoW (bridge toggles via Settings)
_POW_CACHE: dict[str, tuple[str, float]] = {}
POW_CACHE_MAX_TTL = 60.0


def cancel_active() -> bool:
    global _CANCEL_REQUESTED
    _CANCEL_REQUESTED = True
    proc = _ACTIVE_PROC
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
        return True
    return False


def clear_cancel() -> None:
    """Arm the next request (called once at the start of every job, never mid-request)."""
    global _CANCEL_REQUESTED
    _CANCEL_REQUESTED = False


def _run_proc(args: list[str], timeout: int) -> tuple[int, bytes, bytes]:
    """Run curl with the Stop button wired in: cancel kills the child within 250 ms."""
    global _ACTIVE_PROC
    if _CANCEL_REQUESTED:
        raise Cancelled("cancelled by user")
    proc = subprocess.Popen([_curl()] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    _ACTIVE_PROC = proc
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                out, err = proc.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                if _CANCEL_REQUESTED:
                    proc.kill()
                    proc.communicate()
                    raise Cancelled("cancelled by user")
                if time.monotonic() > deadline:
                    proc.kill()
                    proc.communicate()
                    raise WebError(f"request timed out after {timeout}s")
    finally:
        _ACTIVE_PROC = None
        try:
            proc.kill()
        except OSError:
            pass
    if _CANCEL_REQUESTED:
        raise Cancelled("cancelled by user")
    return proc.returncode, out, err


# ---------------------------------------------------------------- models
def resolve_model(spec: str) -> str:
    spec = (spec or "").strip()
    if not spec:
        return MODELS[0]["id"]
    low = spec.lower()
    for m in MODELS:
        if low == m["id"].lower() or low == m["label"].lower():
            return m["id"]
    hits = [m["id"] for m in MODELS if low in m["id"].lower() or low in m["label"].lower()]
    if len(hits) == 1:
        return hits[0]
    # any deepseek* id from the shared model list maps to the chat model
    if low in ("deepseek", "deepseek-v3", "deepseek-v4", "deepseek-r1", "deepseek-reasoner"):
        return "deepseek-deepthink" if ("r1" in low or "reason" in low) else "deepseek-chat"
    raise WebError(f"unknown DeepSeek model {spec!r}; available: " + ", ".join(m["id"] for m in MODELS))


def model_info(model_id: str) -> dict[str, Any]:
    for m in MODELS:
        if m["id"] == model_id:
            return m
    return MODELS[0]


def model_label(model_id: str) -> str:
    return str(model_info(model_id)["label"])


# ---------------------------------------------------------------- transport
def token() -> str:
    tok = (os.environ.get("DEEPSEEK_TOKEN") or "").strip()
    if not tok:
        raise WebError(
            "No DeepSeek token saved. Paste your chat.deepseek.com userToken value."
        )
    return tok


def _curl() -> str:
    exe = shutil.which("curl") or shutil.which("curl.exe")
    if not exe:
        raise WebError("curl not found on PATH (needed to talk to chat.deepseek.com)")
    return exe


def _node() -> str:
    exe = shutil.which("node") or shutil.which("node.exe")
    if not exe:
        raise WebError("Node.js is needed for the DeepSeek proof-of-work solver (install Node, then retry)")
    return exe


def _headers(extra: dict[str, str] | None = None) -> list[str]:
    out = ["-A", UA, "-H", "Authorization: Bearer " + token(), "-H", "Origin: " + BASE, "-H", "Referer: " + BASE + "/"]
    for k, v in (extra or {}).items():
        out += ["-H", f"{k}: {v}"]
    return out


def _run(args: list[str], timeout: int) -> tuple[bytes, bytes]:
    proc = subprocess.run([_curl()] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout + 10)
    return proc.stdout, proc.stderr


def _post_json(path: str, body: dict[str, Any], timeout: int = 40) -> dict[str, Any]:
    fd, f = tempfile.mkstemp(suffix=".json", prefix="ds_body_")
    os.close(fd)
    try:
        Path(f).write_text(json.dumps(body), encoding="utf-8")
        out, err = _run(["-X", "POST", "--max-time", str(timeout)]
                        + _headers({"Content-Type": "application/json", "Accept": "application/json"})
                        + ["--data-binary", "@" + f, BASE + path], timeout)
        text = out.decode("utf-8", "replace")
        try:
            return json.loads(text)
        except ValueError:
            raise WebError(f"chat.deepseek.com returned non-JSON for {path}: {(text or err.decode('utf-8', 'replace'))[:200]}")
    finally:
        try:
            os.remove(f)
        except OSError:
            pass


def _unwrap(resp: dict[str, Any], what: str) -> dict[str, Any]:
    if not isinstance(resp, dict):
        raise WebError(f"{what}: empty response")
    code = resp.get("code")
    if code not in (0, None):
        msg = resp.get("msg") or f"code {code}"
        if code in (40002, 40003):
            raise WebError(f"DeepSeek session rejected ({msg}). Paste a fresh DeepSeek token.")
        raise WebError(f"DeepSeek {what}: {msg}")
    data = resp.get("data") or {}
    if data.get("biz_code") not in (0, None):
        raise WebError(f"DeepSeek {what}: {data.get('biz_msg') or data.get('biz_code')}")
    return data.get("biz_data") or {}


def check_token() -> dict[str, Any]:
    """GET /api/v0/users/current - returns the signed-in account (email, id)."""
    out, err = _run(["--max-time", "25", "-H", "Accept: application/json"] + _headers() + [BASE + "/api/v0/users/current"], 25)
    text = out.decode("utf-8", "replace")
    try:
        resp = json.loads(text)
    except ValueError:
        raise WebError(f"token check failed: {(text or err.decode('utf-8', 'replace'))[:200]}")
    bd = _unwrap(resp, "token check")
    return {"email": str(bd.get("email") or ""), "id": str(bd.get("id") or "")}


def create_session() -> str:
    bd = _unwrap(_post_json("/api/v0/chat_session/create", {}), "create session")
    session = bd.get("chat_session") or {}
    sid = str(session.get("id") or "")
    if not sid:
        raise WebError("DeepSeek did not return a chat session id")
    return sid


# ---------------------------------------------------------------- proof of work
def _solve_pow(challenge: dict[str, Any]) -> dict[str, Any]:
    """Run the site's own DeepSeekHashV1 worker under Node and return the answer object."""
    fd, f = tempfile.mkstemp(suffix=".json", prefix="ds_pow_")
    os.close(fd)
    try:
        ch = dict(challenge)
        ch["expireAt"] = ch.get("expire_at")
        ch["expireAfter"] = ch.get("expire_after")
        Path(f).write_text(json.dumps(ch), encoding="utf-8")
        proc = subprocess.run([_node(), str(HERE / "ds_pow.js"), f], capture_output=True, timeout=90)
        lines = [ln for ln in proc.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]
        if not lines:
            raise WebError("DeepSeek PoW solver produced no output: " + proc.stderr.decode("utf-8", "replace")[:200])
        res = json.loads(lines[-1])
        if res.get("error"):
            raise WebError("DeepSeek PoW solver failed: " + str(res["error"])[:200])
        ans = res.get("answer") or {}
        if not ans.get("answer") and ans.get("answer") != 0:
            raise WebError("DeepSeek PoW solver returned no answer")
        return ans
    finally:
        try:
            os.remove(f)
        except OSError:
            pass


def pow_header(target_path: str = COMPLETION_PATH) -> str:
    now = time.time()
    hit = _POW_CACHE.get(target_path)
    if hit and hit[1] > now:
        return hit[0]
    resp = _post_json("/api/v0/chat/create_pow_challenge", {"target_path": target_path})
    bd = _unwrap(resp, "pow challenge")
    challenge = bd.get("challenge") or {}
    ans = _solve_pow(challenge)
    payload = {
        "algorithm": ans["algorithm"], "challenge": ans["challenge"], "salt": ans["salt"],
        "answer": ans["answer"], "signature": ans["signature"], "target_path": target_path,
    }
    header = base64.b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()
    if BACKOFF_ENABLED:
        ttl = POW_CACHE_MAX_TTL
        try:
            exp = float(challenge.get("expire_at") or 0)
            if exp > 1e11:      # milliseconds
                exp = exp / 1000.0
            if exp > 0:
                ttl = max(0.0, min(POW_CACHE_MAX_TTL, exp - now - 3.0))
        except (TypeError, ValueError):
            pass
        if ttl > 3.0:
            _POW_CACHE[target_path] = (header, now + ttl)
    return header


# ---------------------------------------------------------------- ask (SSE)
def upload_file(path: str | "os.PathLike[str]", filename: str | None = None) -> dict[str, Any]:
    """Upload one file (image / pdf / docx / txt ...) to DeepSeek. Returns {"id", "name", "size", "status"}."""
    p = Path(path)
    if not p.is_file():
        raise WebError(f"file not found: {p}")
    header = pow_header('/api/v0/file/upload_file')
    form = f"file=@{p}" if not filename or filename == p.name else f"file=@{p};filename={filename}"
    _rc, out, err = _run_proc(
        ["-s", "-S", "--max-time", "120", "-A", UA, "-X", "POST",
         "-H", "Authorization: Bearer " + token(), "-H", "Origin: " + BASE, "-H", "Referer: " + BASE + "/",
         "-H", "Accept: application/json", "-H", "X-DS-PoW-Response: " + header,
         "-F", form, BASE + "/api/v0/file/upload_file"],
        140,
    )
    text = out.decode("utf-8", "replace")
    try:
        resp = json.loads(text)
    except ValueError:
        raise WebError("DeepSeek upload failed: " + (text or err.decode("utf-8", "replace"))[:200])
    bd = _unwrap(resp, "upload")
    fid = str(bd.get("id") or "")
    if not fid:
        raise WebError("DeepSeek upload returned no file id")
    return {"id": fid, "name": str(bd.get("file_name") or p.name), "size": int(bd.get("file_size") or p.stat().st_size),
            "status": str(bd.get("status") or ""), "is_image": bool(bd.get("is_image"))}


def fetch_files(file_ids: list[str]) -> list[dict[str, Any]]:
    """GET /api/v0/file/fetch_files — current status / metadata of uploaded files."""
    if not file_ids:
        return []
    from urllib.parse import quote

    qs = "&".join("file_ids=" + quote(str(i)) for i in file_ids)
    out, err = _run(["--max-time", "30"] + _headers() + [BASE + "/api/v0/file/fetch_files?" + qs], 30)
    try:
        resp = json.loads(out.decode("utf-8", "replace"))
    except ValueError:
        return []
    try:
        bd = _unwrap(resp, "fetch files")
    except WebError:
        return []
    return [f for f in (bd.get("files") or []) if isinstance(f, dict)]


def wait_file_ready(file_id: str, timeout: int = 45) -> dict[str, Any]:
    """Poll fetch_files until the upload has been parsed (status SUCCESS or an error)."""
    end = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < end:
        if _CANCEL_REQUESTED:
            raise Cancelled("cancelled by user")
        for f in fetch_files([file_id]):
            if str(f.get("id")) != str(file_id):
                continue
            last = f
            status = str(f.get("status") or "").upper()
            if status == "SUCCESS":
                return f
            if status in ("FAILED", "ERROR") or f.get("error_code"):
                raise WebError(f"DeepSeek could not process the file ({f.get('error_code') or status})")
        time.sleep(0.8)
    status = str(last.get("status") or "unknown")
    if status in ("FAILED", "ERROR") or last.get("error_code"):
        raise WebError(f"DeepSeek could not process the file ({last.get('error_code') or status})")
    return last


class _InvalidParent(WebError):
    """DeepSeek rejected parent_message_id (biz_code 26) - the thread pointer is stale."""


def _biz_error(j: dict[str, Any]) -> tuple[int | None, str]:
    """Pull the useful message out of a DeepSeek error envelope (biz_code / biz_msg / toast)."""
    data = j.get("data") if isinstance(j.get("data"), dict) else {}
    biz_code = data.get("biz_code")
    biz_msg = str(data.get("biz_msg") or "").strip()
    toast = data.get("biz_toast")
    toast_msg = str(toast.get("content") or "").strip() if isinstance(toast, dict) else ""
    msg = biz_msg or str(j.get("msg") or j.get("error") or "").strip() or toast_msg
    if not msg:
        code = biz_code if biz_code not in (0, None) else j.get("code")
        if code not in (0, None):
            msg = f"code {code}"
    if biz_msg and toast_msg and toast_msg.lower() not in biz_msg.lower():
        msg = f"{biz_msg} ({toast_msg})"
    return (biz_code if biz_code not in (0, None) else None), msg


def _get_json(path: str, timeout: int = 25) -> dict[str, Any]:
    out, err = _run(["--max-time", str(timeout), "-H", "Accept: application/json"] + _headers() + [BASE + path], timeout)
    text = out.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except ValueError:
        raise WebError(f"chat.deepseek.com returned non-JSON for {path}: {(text or err.decode('utf-8', 'replace'))[:200]}")


def _history_messages(session_id: str, timeout: int = 25) -> list[dict[str, Any]]:
    """The saved messages of a DeepSeek chat (oldest first), each with message_id / role / status."""
    resp = _get_json("/api/v0/chat/history_messages?chat_session_id=" + session_id, timeout)
    data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    biz = data.get("biz_data") if isinstance(data.get("biz_data"), dict) else {}
    msgs = biz.get("chat_messages") or biz.get("messages") or []
    return [m for m in msgs if isinstance(m, dict)] if isinstance(msgs, list) else []


def _last_message_id(session_id: str) -> int | None:
    """The id of the latest assistant reply in a session - the valid parent for the next message."""
    try:
        msgs = _history_messages(session_id)
    except WebError:
        return None
    best: int | None = None
    for m in msgs:
        role = str(m.get("role") or "").upper()
        mid = m.get("message_id")
        if role != "ASSISTANT" or not isinstance(mid, int):
            continue
        if best is None or mid > best:
            best = mid
    return best


def _fragment_text(msg: dict[str, Any]) -> tuple[str, str]:
    """Split a history message's fragments into (response text, thinking text)."""
    frags = msg.get("fragments")
    if not isinstance(frags, list):
        return "", ""
    resp: list[str] = []
    think: list[str] = []
    for f in frags:
        if not isinstance(f, dict):
            continue
        content = str(f.get("content") or "")
        if str(f.get("type") or "").upper() == "THINK":
            think.append(content)
        else:
            resp.append(content)
    return "".join(resp).strip(), "".join(think).strip()


def _history_reply(session_id: str, response_id: Any = None, tries: int = 3) -> tuple[str, str]:
    """Read the saved assistant reply back from history when the SSE stream delivered no text."""
    for i in range(max(1, tries)):
        try:
            msgs = _history_messages(session_id)
        except WebError:
            msgs = []
        pick: dict[str, Any] | None = None
        if response_id is not None:
            for m in msgs:
                if str(m.get("message_id")) == str(response_id):
                    pick = m
                    break
        if pick is None:
            for m in reversed(msgs):
                if str(m.get("role") or "").upper() == "ASSISTANT":
                    pick = m
                    break
        if pick is not None:
            r_text, r_think = _fragment_text(pick)
            if r_text or r_think:
                return r_text, r_think
        if i + 1 < tries:
            time.sleep(0.5)
    return "", ""


def ask(
    prompt: str,
    model: str = "deepseek-chat",
    thread: dict[str, Any] | None = None,
    timeout: int = 240,
    on_progress: Callable[[str], None] | None = None,
    ref_file_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Send one message. thread=None starts a new DeepSeek chat; a thread dict continues it.

    Returns {"text", "meta": {"session_id", "message_id", "request_id"}, ...}.
    ref_file_ids: ids from upload_file() to attach to this message.
    The caller's thread dict is kept up to date in place, so a cancelled or failed call
    still leaves the DeepSeek session id behind and the next message stays in the same chat.
    If DeepSeek rejects the stored parent (biz_code 26, "invalid message id") the real last
    assistant message id is looked up from the chat history and the send is retried once,
    then the same session is retried with no parent; only a session that stays rejected
    opens a fresh DeepSeek chat.
    """
    if _CANCEL_REQUESTED:
        raise Cancelled("cancelled by user")
    if thread is None:
        thread = {}
    sid = str(thread.get("session_id") or "")
    parent = thread.get("message_id")
    last_err = ""
    tried_null = False
    pow_retried = False
    for attempt in range(4):
        if not sid:
            sid = create_session()
            parent = None
            thread["session_id"] = sid   # persist immediately: a cancel mid-answer must not lose the chat
        try:
            try:
                res = _ask_once(prompt, model, sid, parent, timeout, on_progress, ref_file_ids)
            except _InvalidParent:
                raise
            except WebError as exc:
                msg = str(exc).lower()
                if BACKOFF_ENABLED and not pow_retried and any(k in msg for k in ("pow", "signature", "proof", "challenge")):
                    pow_retried = True
                    _POW_CACHE.clear()
                    res = _ask_once(prompt, model, sid, parent, timeout, on_progress, ref_file_ids)
                else:
                    raise
            meta = res.get("meta") or {}
            merged_sid = meta.get("session_id") or sid
            if merged_sid:
                thread["session_id"] = merged_sid
            if meta.get("message_id") not in (None, ""):
                thread["message_id"] = meta["message_id"]
            if meta.get("request_id") not in (None, ""):
                thread["request_id"] = meta["request_id"]
            return res
        except _InvalidParent as exc:
            last_err = str(exc)
            if not tried_null:
                tried_null = True
                recovered = _last_message_id(sid) if sid else None
                if recovered is not None and str(recovered) != str(parent):
                    parent = recovered
                else:
                    parent = None
                continue
            # the session itself is unusable (deleted / broken): last resort, one fresh session
            if attempt < 3:
                sid = ""
                parent = None
                thread.pop("session_id", None)
                continue
            raise WebError(last_err)
    raise WebError(last_err or "DeepSeek request failed")


def _ask_once(
    prompt: str,
    model: str,
    sid: str,
    parent: Any,
    timeout: int,
    on_progress: Callable[[str], None] | None,
    ref_file_ids: list[str] | None,
) -> dict[str, Any]:
    global _ACTIVE_PROC, _CANCEL_REQUESTED
    if _CANCEL_REQUESTED:
        raise Cancelled("cancelled by user")
    info = model_info(model)

    header = pow_header(COMPLETION_PATH)

    body = {
        "chat_session_id": sid,
        "parent_message_id": parent,
        "model_type": info["model_type"],
        "prompt": prompt or "Continue.",
        "ref_file_ids": [str(x) for x in (ref_file_ids or []) if x],
        "thinking_enabled": bool(info["thinking"]),
        "search_enabled": False,
        "preempt": False,
    }
    fd, body_path = tempfile.mkstemp(suffix=".json", prefix="ds_ask_")
    os.close(fd)
    raw_parts: list[str] = []
    text = ""
    thinking = ""
    request_id = None
    response_id = None
    status = ""
    error_text = ""
    try:
        Path(body_path).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        args = ["-s", "-N", "--max-time", str(timeout), "--data-binary", "@" + body_path]
        args += _headers({"Content-Type": "application/json", "Accept": "text/event-stream", "X-DS-PoW-Response": header})
        args.append(BASE + COMPLETION_PATH)
        proc = subprocess.Popen([_curl()] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _ACTIVE_PROC = proc
        if _CANCEL_REQUESTED:
            try:
                proc.kill()
            except OSError:
                pass
        events = 0
        last_cb = 0.0
        last_len = 0
        frags: list[dict[str, str]] = []   # [{"type": "THINK"|"RESPONSE", "content": ...}]

        def rebuild() -> None:
            nonlocal text, thinking
            text = "".join(f["content"] for f in frags if f["type"] != "THINK")
            thinking = "".join(f["content"] for f in frags if f["type"] == "THINK")

        def publish() -> None:
            nonlocal last_cb, last_len
            if on_progress and (len(text) + len(thinking)) != last_len:
                now = time.monotonic()
                if now - last_cb >= 0.15:
                    last_cb = now
                    last_len = len(text) + len(thinking)
                    try:
                        on_progress(text if text else thinking)
                    except Exception:
                        pass

        def apply_fragments(new_frags: list[Any]) -> None:
            frags.clear()
            for fr in new_frags or []:
                if not isinstance(fr, dict):
                    continue
                kind = str(fr.get("type") or "RESPONSE").upper()
                frags.append({"type": "THINK" if kind == "THINK" else "RESPONSE", "content": str(fr.get("content") or "")})
            rebuild()

        def append_to_active(delta: str) -> None:
            if not frags:
                frags.append({"type": "RESPONSE", "content": ""})
            frags[-1]["content"] += delta
            rebuild()

        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if _CANCEL_REQUESTED:
                    break
                line = raw_line.decode("utf-8", "replace").strip()
                if not line:
                    continue
                raw_parts.append(line)
                if not line.startswith("data: "):
                    continue
                payload = line[6:].strip()
                if payload in ("[DONE]", ""):
                    continue
                try:
                    obj = json.loads(payload)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                events += 1
                # ready event: {"request_message_id":1,"response_message_id":2,...}
                if "request_message_id" in obj or "response_message_id" in obj:
                    request_id = obj.get("request_message_id", request_id)
                    response_id = obj.get("response_message_id", response_id)
                    continue
                # full snapshot: {"v": {"response": {"fragments": [...]}}}
                if isinstance(obj.get("v"), dict) and isinstance(obj["v"].get("response"), dict):
                    resp = obj["v"]["response"]
                    if isinstance(resp.get("fragments"), list):
                        apply_fragments(resp["fragments"])
                    if obj.get("v", {}).get("response", {}).get("status"):
                        status = str(resp["status"])
                    publish()
                    continue
                p = obj.get("p")
                if p == "response/fragments" and isinstance(obj.get("v"), list):
                    apply_fragments(obj["v"])
                    publish()
                    continue
                if isinstance(p, str) and p.startswith("response/fragments") and p.endswith("/content") and isinstance(obj.get("v"), str):
                    append_to_active(obj["v"])
                    publish()
                    continue
                if p is None and isinstance(obj.get("v"), str):
                    # shorthand delta: append to the newest fragment
                    append_to_active(obj["v"])
                    publish()
                    continue
                if p == "response/status" and isinstance(obj.get("v"), str):
                    status = obj["v"]
                    continue
                if obj.get("error"):
                    error_text = str(obj.get("error"))
            try:
                proc.wait(timeout=timeout + 10)
            except subprocess.TimeoutExpired:
                proc.kill()
        finally:
            _ACTIVE_PROC = None
            try:
                proc.kill()
            except OSError:
                pass
            err = (proc.stderr.read().decode("utf-8", "replace") if proc.stderr else "")
    finally:
        try:
            os.remove(body_path)
        except OSError:
            pass

    if _CANCEL_REQUESTED:
        raise Cancelled("cancelled by user")
    if events == 0:
        joined = " ".join(raw_parts)[:400]
        # an error (not SSE) usually comes back as a JSON object
        try:
            j = json.loads(joined)
            if isinstance(j, dict):
                biz_code, msg = _biz_error(j)
                text_err = "DeepSeek error: " + (msg or joined[:160])[:200]
                if biz_code == 26 or "invalid message id" in msg.lower():
                    raise _InvalidParent(text_err)
                raise WebError(text_err)
        except ValueError:
            pass
        raise WebError("DeepSeek returned no events: " + (joined or err[:200] or "empty response"))
    if error_text:
        low = error_text.lower()
        if "invalid message id" in low or '"biz_code":26' in low or "biz_code': 26" in low:
            raise _InvalidParent("DeepSeek error: " + error_text[:200])
        raise WebError("DeepSeek error: " + error_text[:200])
    result_text = text.strip()
    if not result_text and sid:
        # SSE sometimes ends with only status/fragment metadata: read the saved reply back.
        h_text, h_think = _history_reply(sid, response_id)
        if h_text:
            result_text = h_text
            text = h_text
        if not thinking.strip() and h_think:
            thinking = h_think
    if not result_text and thinking.strip():
        result_text = thinking.strip()
    if not result_text:
        raise WebError("DeepSeek returned an empty reply")
    next_id = response_id if response_id is not None else parent
    if next_id is None and sid:
        next_id = _last_message_id(sid)
    meta = {"session_id": sid, "message_id": next_id, "request_id": request_id}
    return {"text": result_text, "meta": meta, "thinking": thinking.strip(), "status": status or "FINISHED"}
