"""Minimal OpenAI-compatible Chat Completions client (stdlib only).

Works with Perplexity's Orchestrator API (base_url
https://api.perplexity.ai/orchestrator/v1) and with any other
OpenAI-compatible endpoint (OpenAI, OpenRouter, Ollama, LM Studio, ...).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

RETRY_STATUSES = {408, 409, 425, 429, 500, 502, 503, 504}


class LLMError(RuntimeError):
    """Raised when the chat completion call fails."""

    def __init__(self, message: str, status: int | None = None, body: str | None = None):
        super().__init__(message)
        self.status = status
        self.body = body


def _error_message(body: str) -> str:
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return (body or "").strip()[:400] or "empty response"
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        parts = [str(err.get("message") or "")]
        if err.get("type"):
            parts.append(f"type={err['type']}")
        if err.get("param"):
            parts.append(f"param={err['param']}")
        if err.get("code") not in (None, ""):
            parts.append(f"code={err['code']}")
        return "; ".join(p for p in parts if p)
    if isinstance(err, str):
        return err
    return (body or "").strip()[:400]


def _retry_delay(attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            return max(0.0, min(60.0, float(retry_after)))
        except ValueError:
            pass
    return min(20.0, 1.5 * (2 ** attempt))


def chat_completion(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | dict[str, Any] = "auto",
    max_tokens: int | None = None,
    temperature: float | None = None,
    timeout: int = 600,
    max_retries: int = 4,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """POST /chat/completions and return the parsed JSON response."""
    url = base_url.rstrip("/") + "/chat/completions"
    payload: dict[str, Any] = {"model": model, "messages": messages}
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice
    if max_tokens:
        payload["max_completion_tokens"] = int(max_tokens)
    if temperature is not None:
        payload["temperature"] = float(temperature)
    if extra:
        payload.update(extra)

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "geepsick-agent/1.0",
    }

    last_err: LLMError | None = None
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
            try:
                return json.loads(raw)
            except ValueError:
                raise LLMError(f"API returned non-JSON: {raw[:300]}")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            last_err = LLMError(
                f"HTTP {exc.code}: {_error_message(body)}", status=exc.code, body=body
            )
            if exc.code not in RETRY_STATUSES or attempt == max_retries:
                raise last_err
            delay = _retry_delay(attempt, exc.headers.get("Retry-After") if exc.headers else None)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last_err = LLMError(f"network error: {exc}")
            if attempt == max_retries:
                raise last_err
            delay = _retry_delay(attempt, None)
        time.sleep(delay)

    raise last_err or LLMError("request failed")
