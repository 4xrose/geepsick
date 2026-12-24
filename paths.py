"""Where geepsick keeps read-only resources vs writable state.

Source checkout: resources come from this folder.
Frozen single-exe: resources come from the PyInstaller temp dir (sys._MEIPASS),
writable state (chats, sessions, prefs, .env) comes from GEEPSICK_HOME
(legacy: GEEPSICK_HOME).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def resource_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


HERE = resource_dir()
_FALLBACK_HOME = (
    Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "geepsick"
    if getattr(sys, "frozen", False)
    else HERE
)
HOME = Path(
    os.environ.get("GEEPSICK_HOME") or os.environ.get("GEEPSICK_HOME") or _FALLBACK_HOME
).expanduser()
try:
    HOME.mkdir(parents=True, exist_ok=True)
except OSError:
    pass


def is_resource_path(p: Path) -> bool:
    """True for the bundled resource dir (the _MEI temp dir when frozen) or anything inside it."""
    try:
        rp = p.resolve()
        hp = HERE.resolve()
    except OSError:
        return False
    if any(part.upper().startswith("_MEI") for part in rp.parts):
        return True
    if getattr(sys, "frozen", False) and (rp == hp or hp in rp.parents):
        return True
    return False


def default_workspace() -> Path:
    """Empty scratch folder for new chats - never the app's own resource/temp dir."""
    ws = HOME / "workspace"
    try:
        ws.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return ws
