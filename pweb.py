"""Perplexity web client for the geepsick agent (no API key needed).

Talks to https://www.perplexity.ai using the user's own signed-in session
cookie (the __Secure-next-auth.session-token value). Each new chat creates a
new thread in the user's Perplexity history; follow-ups continue the thread.

The cookie is read from the PPLX_COOKIE env var (a full `name=value` cookie
header) or PPLX_SESSION (just the session-token value). agent.py loads these
from the git-ignored .env file next to it.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

BASE = "https://www.perplexity.ai"
ASK_URL = BASE + "/rest/sse/perplexity_ask"
MODELS_URL = BASE + "/rest/models/config/v2"
SESSION_URL = BASE + "/api/auth/session"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
)
from paths import HOME as _HOME

MODELS_CACHE = _HOME / ".models_cache.json"
API_VERSION = "2.18"

# --- cancellation support (the GUI's Stop button) --------------------------
_ACTIVE_PROC: subprocess.Popen | None = None
_CANCEL_REQUESTED = False
BACKOFF_ENABLED = True   # retry rate-limited requests with backoff (bridge toggles via Settings)


def cancel_active() -> bool:
    """Stop the in-flight request, if any. Returns True if something was cancelled."""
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
    proc = subprocess.Popen(
        [_curl()] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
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

# Short list of well-known chat models shown first in the CLI chooser.
POPULAR = [
    ("claude55sonnet", "Claude Sonnet 5.5"),
    ("claude55opus", "Claude Opus 5.5"),
    ("geminineon", "Gemini 4 Neon"),
    ("gpt6_2_sol", "GPT-6.2 Sol"),
    ("gpt6_1_sol", "GPT-6.1 Sol"),
    ("pplx_pro", "Perplexity Pro (Best)"),
]


class WebError(RuntimeError):
    pass


class Cancelled(WebError):
    """Raised when the in-flight request is stopped with cancel_active()."""


# ------------------------------------------------------------------ cookie
def cookie_header() -> str:
    raw = (os.environ.get("PPLX_COOKIE") or "").strip()
    if raw:
        return raw
    tok = (os.environ.get("PPLX_SESSION") or "").strip()
    if tok:
        if tok.startswith("__Secure-next-auth.session-token="):
            return tok
        return "__Secure-next-auth.session-token=" + tok
    raise WebError(
        "No Perplexity session cookie. Set PPLX_SESSION (the __Secure-next-auth.session-token value) "
        "or PPLX_COOKIE (full cookie header) in the environment or agent/.env"
    )


def _curl() -> str:
    exe = shutil.which("curl") or shutil.which("curl.exe")
    if not exe:
        raise WebError("curl not found on PATH (needed to talk to perplexity.ai)")
    return exe


def _run_curl(args: list[str], timeout: int) -> tuple[int, bytes, bytes]:
    proc = subprocess.run(
        [_curl(), "-s", "-S", "--max-time", str(timeout)] + args,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=timeout + 20,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _header_files(cookie: str, extra_headers: list[str] | None = None) -> list[str]:
    out = ["-A", UA, "-H", f"Cookie: {cookie}", "-H", "Origin: " + BASE,
           "-H", "Referer: " + BASE + "/"]
    for h in extra_headers or []:
        out += ["-H", h]
    return out


def check_session() -> dict[str, Any]:
    """GET /api/auth/session; returns the parsed session (user id, email)."""
    cookie = cookie_header()
    rc, out, err = _run_curl(_header_files(cookie, ["Accept: application/json"]) + [SESSION_URL], 30)
    try:
        data = json.loads(out.decode("utf-8", "replace"))
    except ValueError:
        raise WebError(f"session check failed (curl rc={rc}): {err.decode('utf-8', 'replace')[:200] or out[:200]}")
    if not isinstance(data, dict) or not data.get("user"):
        raise WebError("session cookie is not signed in (re-copy the __Secure-next-auth.session-token cookie)")
    return data


# ------------------------------------------------------------------ models
def _mode_label(mode: str | None) -> str:
    return {"search": "chat", "asi": "computer", "research": "research"}.get(mode or "", mode or "")


def fetch_models(force: bool = False, timeout: int = 30) -> dict[str, Any]:
    """Return {id: {label, mode, provider, description}} for chat-capable models."""
    if not force and MODELS_CACHE.is_file():
        try:
            cached = json.loads(MODELS_CACHE.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("models"):
                return cached
        except (OSError, ValueError):
            pass
    cookie = cookie_header()
    rc, out, err = _run_curl(_header_files(cookie, ["Accept: application/json"]) + [MODELS_URL], timeout)
    try:
        data = json.loads(out.decode("utf-8", "replace"))
    except ValueError:
        raise WebError(f"could not fetch the model list (curl rc={rc}): {out[:200]!r} {err[:200]!r}")
    raw = data.get("models") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        raise WebError("unexpected model list response")
    media_hints = ("nanobanana", "nano_banana", "sora", "veo", "seedance", "seedream",
                   "minimax", "gptimage", "gpt_image", "veo31")
    models: dict[str, Any] = {}
    for mid, info in raw.items():
        if not isinstance(info, dict):
            continue
        if info.get("mode") not in ("search",):  # chat models (copilot/ask)
            continue
        low = mid.lower()
        label = str(info.get("label") or "").lower()
        if any(h in low or h.replace("_", " ") in label for h in media_hints):
            continue  # image/video generators are not chat models
        models[mid] = {
            "label": info.get("label") or mid,
            "mode": info.get("mode"),
            "provider": info.get("provider") or "",
            "description": info.get("description") or "",
        }
    result = {"models": models, "default_models": data.get("default_models"),
              "fetched": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")}
    try:
        MODELS_CACHE.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return result


def resolve_model(spec: str) -> str:
    """Accept an id, a label (case-insensitive) or a unique prefix."""
    if not spec:
        raise WebError("empty model")
    models = fetch_models()["models"]
    if spec in models:
        return spec
    low = spec.strip().lower()
    for mid, info in models.items():
        if (info.get("label") or "").lower() == low:
            return mid
    hits = [mid for mid, info in models.items()
            if low in mid.lower() or low in (info.get("label") or "").lower()]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise WebError(f"model {spec!r} is ambiguous: " + ", ".join(sorted(hits)[:10]))
    if spec in ("turbo", "best", "auto"):
        return "pplx_pro"
    raise WebError(f"unknown model {spec!r}; run --list-models")


def model_label(model_id: str) -> str:
    try:
        info = fetch_models()["models"].get(model_id)
        return info["label"] if info else model_id
    except WebError:
        return model_id


# ------------------------------------------------------------------ generated files (code interpreter)
def _collect_downloads(obj: Any, out: list[dict[str, Any]], seen: set[str]) -> None:
    """Walk a thread entry JSON and pull every downloadable file (download_info / pdf_file / ...)."""
    if isinstance(obj, dict):
        a_type = obj.get("asset_type")
        asset_id = obj.get("uuid") if a_type else None
        di = obj.get("download_info")
        if isinstance(di, list) and di:
            for d in di:
                if isinstance(d, dict) and d.get("url"):
                    url = str(d["url"])
                    if url in seen:
                        continue
                    seen.add(url)
                    name = str(d.get("filename") or d.get("name") or "file")
                    out.append({"name": name, "url": url, "size": int(d.get("size") or 0),
                                "type": str(a_type or "FILE"), "asset_id": str(asset_id or "")})
        # some asset types only carry the file object (pdf_file / docx_file / code_file ...)
        for key in ("pdf_file", "docx_file", "xlsx_file", "doc_file", "slide_file", "code_file",
                    "research_report", "generated_image", "generated_video", "audio_file", "screenshot"):
            f = obj.get(key)
            if isinstance(f, dict) and f.get("url"):
                url = str(f["url"])
                if url in seen:
                    continue
                seen.add(url)
                name = str(f.get("filename") or (str(f.get("name") or "file") + (("." + key.split("_")[0]) if key in ("pdf_file", "docx_file", "xlsx_file") else "")))
                out.append({"name": name, "url": url, "size": int(f.get("file_size") or 0),
                            "type": str(a_type or key.upper()), "asset_id": str(asset_id or "")})
        for v in obj.values():
            _collect_downloads(v, out, seen)
    elif isinstance(obj, list):
        for v in obj:
            _collect_downloads(v, out, seen)


def list_artifacts(context_uuid: str, entry_uuid: str | None = None) -> list[dict[str, Any]]:
    """Return files the model generated for the latest answer in a thread (PDF, docx, csv...)."""
    if not context_uuid:
        return []
    try:
        th = _json_request("GET", "/rest/thread/" + context_uuid)
    except WebError:
        return []
    entries = th.get("entries") if isinstance(th, dict) else None
    if not isinstance(entries, list) or not entries:
        return []
    entry = None
    if entry_uuid:
        for e in entries:
            if isinstance(e, dict) and (e.get("uuid") == entry_uuid or e.get("backend_uuid") == entry_uuid):
                entry = e
                break
    if entry is None:
        entry = entries[-1]
    try:
        steps = json.loads(entry.get("text") or "[]")
    except (ValueError, TypeError):
        return []
    out: list[dict[str, Any]] = []
    _collect_downloads(steps, out, set())
    # drop placeholder assets (an unnamed "file" with no size that the interpreter emits next to the real one)
    return [f for f in out if f.get("name") and ("." in str(f["name"]) or int(f.get("size") or 0) > 0)]


def sign_artifact(url: str, filename: str, asset_id: str | None = None) -> str:
    """Ask Perplexity for a temporary signed URL to download a generated file."""
    if not re.match(r"^https://[A-Za-z0-9._-]*\.s3\.amazonaws\.com/", url or ""):
        raise WebError("only generated-file URLs can be signed")
    body: dict[str, Any] = {"url": url, "filename": filename or "file"}
    if asset_id:
        body["asset_id"] = asset_id
    resp = _json_request("POST", "/rest/deeper-research/download-asset", body)
    file_url = resp.get("file_url") if isinstance(resp, dict) else None
    if not file_url:
        raise WebError("Perplexity did not return a signed download URL")
    return str(file_url)


# ------------------------------------------------------------------ uploads
MAX_UPLOAD_BYTES = 50 * 1024 * 1024


def _json_request(method: str, path: str, body: dict[str, Any] | None = None, timeout: int = 60) -> dict[str, Any]:
    args = ["-s", "-S", "--max-time", str(timeout), "-X", method, "-A", UA, "-H", "Cookie: " + cookie_header(),
            "-H", "Accept: application/json", "-H", "Origin: " + BASE, "-H", "Referer: " + BASE + "/"]
    files_to_clean = []
    if body is not None:
        fd, f = tempfile.mkstemp(suffix=".json", prefix="pplx_req_")
        os.close(fd)
        files_to_clean.append(f)
        Path(f).write_text(json.dumps(body), encoding="utf-8")
        args += ["-H", "Content-Type: application/json", "--data-binary", "@" + f]
    args.append(BASE + path)
    try:
        proc = subprocess.run([_curl()] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout + 10)
        text = proc.stdout.decode("utf-8", "replace")
        try:
            return json.loads(text)
        except ValueError:
            raise WebError(f"perplexity.ai returned non-JSON for {path}: {(text or proc.stderr.decode('utf-8', 'replace'))[:200]}")
    finally:
        for f in files_to_clean:
            try:
                os.remove(f)
            except OSError:
                pass


def upload_file(path: str | "os.PathLike[str]", filename: str | None = None,
                content_type: str | None = None, source: str = "default") -> dict[str, Any]:
    """Upload a file (image / pdf / txt / docx ...) to Perplexity.

    1. POST /rest/uploads/create_upload_url -> presigned S3 POST fields + file_uuid
    2. POST multipart to S3 -> returns the public object URL
    Returns {"url", "file_uuid", "name", "size", "content_type", "is_image"}.
    """
    import mimetypes
    import time as _time

    p = Path(path)
    if not p.is_file():
        raise WebError(f"file not found: {p}")
    size = p.stat().st_size
    if size > MAX_UPLOAD_BYTES:
        raise WebError(f"file is too large ({size} bytes; limit {MAX_UPLOAD_BYTES})")
    name = filename or p.name
    ctype = content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
    is_image = ctype.startswith("image/")
    resp: dict[str, Any] | None = None
    for attempt in range(3):
        resp = _json_request("POST", "/rest/uploads/create_upload_url", {
            "filename": name, "content_type": ctype, "source": source, "file_size": size,
            "force_image": bool(is_image), "skip_parsing": False,
        })
        if isinstance(resp, dict) and resp.get("rate_limited") and BACKOFF_ENABLED and attempt < 2:
            _time.sleep(2 * (attempt + 1))
            continue
        break
    if not isinstance(resp, dict) or resp.get("rate_limited"):
        raise WebError("Perplexity is rate-limiting uploads right now. Wait a minute and try again (or use DeepSeek).")
    if resp.get("error"):
        raise WebError(f"Perplexity upload refused: {resp['error']}")
    fields = resp.get("fields") or {}
    bucket = resp.get("s3_bucket_url")
    url = resp.get("s3_object_url")
    file_uuid = resp.get("file_uuid")
    if not fields or not bucket or not url:
        raise WebError("Perplexity did not return an upload URL")
    args = ["-s", "-S", "--max-time", "120", "-o", os.devnull, "-w", "%{http_code}", "-A", UA]
    for k, v in fields.items():
        if k == "file":
            continue
        args += ["--form-string", f"{k}={v}"]
    args += ["-F", f"file=@{p};type={ctype}", bucket]
    _rc, out, err = _run_proc(args, 140)
    code = out.decode("utf-8", "replace").strip()[-3:]
    if code not in ("200", "201", "204"):
        raise WebError(f"S3 upload failed (HTTP {code or '?'}): {err.decode('utf-8', 'replace')[:160]}")
    return {"url": url, "file_uuid": file_uuid, "name": name, "size": size, "content_type": ctype, "is_image": is_image}


# ------------------------------------------------------------------ ask
def _new_params(model: str) -> dict[str, Any]:
    fid = str(uuid.uuid4())
    now = _dt.datetime.now(_dt.timezone.utc).isoformat().replace("+00:00", "Z")
    return {
        "frontend_uuid": fid,
        "uuid": fid,
        "backend_uuid": "",
        "frontend_context_uuid": str(uuid.uuid4()),
        "context_uuid": "",
        "entry_created_datetime": now,
        "query_source": "default",
        "search_focus": "writing",
        "mode": "copilot",
        "display_model": model,
        "model_preference": model,
        "sources": {"sources": []},
        "attachments": [],
        "version": API_VERSION,
        "is_incognito": False,
        "language": "en",
        "timezone": "UTC",
    }


def _thread_params(model: str, thread: dict[str, Any]) -> dict[str, Any]:
    p = _new_params(model)
    p["context_uuid"] = thread.get("context_uuid") or ""
    p["frontend_context_uuid"] = thread.get("frontend_context_uuid") or ""
    p["backend_uuid"] = thread.get("backend_uuid") or ""
    p["last_backend_uuid"] = thread.get("backend_uuid") or ""
    if thread.get("thread_url_slug"):
        p["thread_url_slug"] = thread["thread_url_slug"]
    if thread.get("read_write_token"):
        p["read_write_token"] = thread["read_write_token"]
    return p


_TEXT_KEYS = ("answer",)


def _blocks_text(blocks: list[Any]) -> str:
    """Best text from a list of stream blocks (markdown_block.answer)."""
    best = ""
    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        mb = b.get("markdown_block") or {}
        if isinstance(mb, dict):
            ans = mb.get("answer")
            if isinstance(ans, str) and ans:
                best = ans
            else:
                chunks = mb.get("chunks") or []
                if chunks and not best:
                    best = "".join(str(c) for c in chunks)
    return best


def _entry_answer(entry: dict[str, Any]) -> str:
    """Extract the final answer text from one thread entry's steps JSON."""
    txt = entry.get("text")
    if not isinstance(txt, str) or not txt.strip():
        return ""
    try:
        steps = json.loads(txt)
    except (ValueError, TypeError):
        return ""
    if isinstance(steps, dict):
        steps = [steps]
    if not isinstance(steps, list):
        return ""
    best = ""
    for step in steps:
        if not isinstance(step, dict):
            continue
        content = step.get("content")
        if not isinstance(content, dict):
            continue
        ans = content.get("answer")
        cand = ""
        if isinstance(ans, str) and ans.strip():
            cand = ans
            try:
                obj = json.loads(ans)
                if isinstance(obj, dict):
                    a = obj.get("answer")
                    if isinstance(a, str) and a.strip():
                        cand = a
                    else:
                        chunks = obj.get("chunks")
                        if isinstance(chunks, list) and chunks:
                            cand = "".join(str(c) for c in chunks)
            except ValueError:
                pass
        if cand.strip():
            best = cand
    return best.strip()


def _thread_answer(context_uuid: str, timeout: int = 25) -> str:
    """Read the last answer of a thread from /rest/thread/<context_uuid> (fallback when SSE had no text)."""
    if not context_uuid:
        return ""
    try:
        th = _json_request("GET", "/rest/thread/" + context_uuid, timeout=timeout)
    except WebError:
        return ""
    entries = th.get("entries") if isinstance(th, dict) else None
    if not isinstance(entries, list):
        return ""
    for e in reversed(entries):
        if not isinstance(e, dict):
            continue
        ans = _entry_answer(e)
        if ans:
            return ans
    return ""


def wait_attachment_ready(file_uuid: str, timeout: int = 45) -> bool:
    """Perplexity parses uploads asynchronously. In practice a short grace period is enough for text/image
    attachments; the ask endpoint itself waits for parsing before answering. Returns True always."""
    import time as _time

    if file_uuid:
        _time.sleep(1.2)
    return True


def ask(
    query: str,
    model: str = "claude55sonnet",
    thread: dict[str, Any] | None = None,
    timeout: int = 240,
    on_progress: Callable[[str], None] | None = None,
    attachments: list[str] | None = None,
    file_attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Send one message. thread=None starts a new chat; a thread dict continues it.

    Streams the SSE response and returns {"text", "meta", "error", "status"}.
    attachments: uploaded file URLs (from upload_file(...)["url"]); file_attachments:
    [{"url": ..., "filename": ...}] for non-image files.
    """
    global _ACTIVE_PROC, _CANCEL_REQUESTED
    import time as _time

    if _CANCEL_REQUESTED:
        raise Cancelled("cancelled by user")
    cookie = cookie_header()
    params = _thread_params(model, thread) if thread else _new_params(model)
    if attachments:
        params["attachments"] = list(attachments)
    if file_attachments:
        params["fileAttachments"] = list(file_attachments)
    body = json.dumps({"query_str": query, "params": params}, ensure_ascii=False).encode("utf-8")
    fd, body_path = tempfile.mkstemp(suffix=".json", prefix="pplx_ask_")
    os.close(fd)
    try:
        with open(body_path, "wb") as fh:
            fh.write(body)
        args = [
            "-N", "-i", "--max-time", str(timeout),
            "--data-binary", "@" + body_path,
            "-H", "Content-Type: application/json",
            "-H", "Accept: text/event-stream",
        ] + _header_files(cookie) + [ASK_URL]
        proc = subprocess.Popen(
            [_curl(), "-s", "-S"] + args,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        _ACTIVE_PROC = proc
        if _CANCEL_REQUESTED:
            try:
                proc.kill()
            except OSError:
                pass
        status = 0
        in_headers = True
        raw_body: list[str] = []
        meta: dict[str, Any] = {}
        text = ""
        status_final = ""
        failure = ""
        events = 0
        last_progress = ""
        last_cb = 0.0
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if _CANCEL_REQUESTED:
                    break
                line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
                if in_headers:
                    if line.startswith("HTTP/"):
                        parts = line.split()
                        if len(parts) > 1 and parts[1].isdigit():
                            status = int(parts[1])
                    elif line == "":
                        in_headers = False
                    continue
                raw_body.append(line)
                if not line.startswith("data: "):
                    continue
                payload = line[6:]
                if payload.strip() == "[DONE]":
                    continue
                try:
                    ev = json.loads(payload)
                except ValueError:
                    continue
                if not isinstance(ev, dict) or not ev:
                    continue
                events += 1
                if not meta and ev.get("context_uuid"):
                    meta = {k: ev.get(k) for k in (
                        "context_uuid", "backend_uuid", "frontend_context_uuid",
                        "read_write_token", "thread_url_slug", "display_model", "mode", "search_mode",
                    )}
                blocks = ev.get("blocks") or []
                t = _blocks_text(blocks)
                if t:
                    text = t
                if isinstance(ev.get("text"), str) and ev["text"]:
                    text = ev["text"]
                if ev.get("error") and not failure:
                    failure = str(ev.get("error"))
                if ev.get("status") in ("BLOCKED", "FAILED", "ERROR"):
                    failure = failure or (f"status {ev.get('status')}:" + " " + str(ev.get("text") or "")[:200])
                if ev.get("status"):
                    status_final = str(ev.get("status"))
                if ev.get("final_sse_message"):
                    t2 = _blocks_text(blocks)
                    if t2:
                        text = t2
                if on_progress and text and len(text) != len(last_progress):
                    now = _time.monotonic()
                    if now - last_cb >= 0.25:
                        last_cb = now
                        last_progress = text
                        try:
                            on_progress(text)
                        except Exception:
                            pass
                if ev.get("final_sse_message"):
                    break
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
    if status and status != 200:
        detail = " ".join(raw_body)[:400] if raw_body else err[:300]
        raise WebError(f"perplexity.ai returned HTTP {status}: {detail}")
    if events == 0:
        raise WebError(f"no SSE events from perplexity.ai (curl rc={proc.returncode}): {err[:300] or ' '.join(raw_body)[:300]}")
    if failure and (not text or status_final in ("BLOCKED", "FAILED", "ERROR")):
        raise WebError("perplexity.ai error: " + (failure or text[:300]))
    if not meta:
        meta = {"context_uuid": params.get("context_uuid") or "", "backend_uuid": "",
                "frontend_context_uuid": params.get("frontend_context_uuid") or "",
                "thread_url_slug": "", "display_model": model, "mode": "COPILOT"}
    if meta.get("backend_uuid"):
        meta["last_backend_uuid"] = meta["backend_uuid"]
    if not text.strip():
        # SSE can end without a markdown block (status-only or early final event): pull the answer from the thread.
        ctx = str(meta.get("context_uuid") or params.get("context_uuid") or "")
        if ctx:
            for wait in (0.0, 0.6, 1.2):
                if wait:
                    _time.sleep(wait)
                recovered = _thread_answer(ctx)
                if recovered:
                    text = recovered
                    break
    if not text.strip():
        raise WebError("perplexity.ai returned an empty reply")
    result: dict[str, Any] = {"text": text.strip(), "meta": meta, "error": failure, "status": status_final or "COMPLETED"}
    # files the model generated with the code interpreter (PDF, docx, csv ...) are only in the thread,
    # not in the SSE stream -> fetch the finished thread entry once and list them
    ctx = meta.get("context_uuid") if isinstance(meta, dict) else None
    if ctx:
        try:
            files = list_artifacts(str(ctx))
        except Exception:
            files = []
        if files:
            result["files"] = files
    return result


def thread_url(meta: dict[str, Any]) -> str:
    slug = meta.get("thread_url_slug") or meta.get("backend_uuid") or meta.get("context_uuid") or ""
    return f"{BASE}/search/{slug}" if slug else BASE
