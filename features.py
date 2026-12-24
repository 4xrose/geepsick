"""Feature toggles for geepsick.

Every optional behavior is switchable from Settings and persisted in gui_prefs.json
under "options". Backend code (bridge / agent / tools) reads them through cfg["features"].
"""
from __future__ import annotations

from typing import Any

DEFAULTS: dict[str, bool] = {
    "checkpoints": True,        # snapshot files before edits + rewind
    "diffs": True,              # inline +/- diff preview for edited files
    "ignore": True,             # .geepsickignore guardrails on .env / lockfiles / node_modules
    "backoff": True,            # rate-limit backoff retries + DeepSeek PoW cache
    "health": True,             # titlebar health dots + auto-failover on a dead session
    "sync_history": True,       # rebuild a transcript from provider history
    "search": True,             # full-text search across chats
    "export": True,             # export a chat to Markdown / JSON
    "share": True,              # read-only share link
    "profiles": True,           # multiple account profiles (cookie sets)
    "steer": True,              # type a follow-up while the agent runs
    "attachments": True,        # composer attachments uploaded to the provider
    "plan_panel": True,         # sticky session plan panel in the sidebar
    "api_sessions": True,       # /v1/sessions + /v1/tasks + /v1/events on the local API
    "ext_sync": True,           # extension sync status + request-sync button
    "palette": True,            # Ctrl+K command palette
    "timestamps": True,         # relative timestamps + sticky date separators
    "icon_rail": True,          # collapsed sidebar becomes a slim icon rail
    "retry_tool": True,         # retry button on failed tool calls
    "usage": True,              # approximate token usage per chat
    "chat_org": True,           # rename / pin / archive chats
    "send_to_workspace": True,  # save generated files into the workspace
}


def normalize(raw: Any) -> dict[str, bool]:
    """Return a complete options dict: defaults overlaid with known keys from raw."""
    out = dict(DEFAULTS)
    if isinstance(raw, dict):
        for k in DEFAULTS:
            if k in raw:
                out[k] = bool(raw[k])
    return out


def enabled(cfg: Any, key: str, default: bool = True) -> bool:
    """True unless cfg['features'][key] is explicitly false."""
    if isinstance(cfg, dict):
        feats = cfg.get("features")
        if isinstance(feats, dict) and key in feats:
            return bool(feats[key])
    return default
