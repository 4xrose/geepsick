"""Where gagaa keeps read-only resources vs writable state.

Source checkout: both are this folder.
Frozen single-exe: resources come from the PyInstaller temp dir (sys._MEIPASS),
writable state (chats, sessions, prefs, .env) comes from GAGAA_HOME.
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
HOME = Path(os.environ.get("GAGAA_HOME") or HERE).expanduser()
try:
    HOME.mkdir(parents=True, exist_ok=True)
except OSError:
    pass
