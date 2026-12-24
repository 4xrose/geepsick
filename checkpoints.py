"""File checkpoints for geepsick's rewind feature.

Before a mutating tool call (write_file / edit_file) the agent snapshots the file into
    <HOME>/checkpoints/<chat_id>/<seq>/before.bin + manifest.json
Rewinding to an earlier message restores every snapshot taken after that point
(reverse order) and deletes files that did not exist before the change.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from paths import HOME

CHECKPOINTS_DIR = HOME / "checkpoints"


def _safe(name: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(name or "")).strip("_") or "chat"


class Checkpointer:
    def __init__(self, chat_id: str = "") -> None:
        self.chat_id = chat_id
        self._seq: int | None = None

    # ------------------------------------------------------------ paths
    @property
    def root(self) -> Path:
        return CHECKPOINTS_DIR / _safe(self.chat_id)

    def _dirs(self) -> list[Path]:
        r = self.root
        if not r.is_dir():
            return []
        try:
            out = [d for d in r.iterdir() if d.is_dir() and re.match(r"^\d+$", d.name)]
        except OSError:
            return []
        return sorted(out, key=lambda d: int(d.name))

    def next_seq(self) -> int:
        if self._seq is None:
            dirs = self._dirs()
            self._seq = int(dirs[-1].name) + 1 if dirs else 1
        seq = self._seq
        self._seq += 1
        return seq

    # ------------------------------------------------------------ capture / restore
    def capture(self, ws: Any, tool: str, args: dict[str, Any]) -> int | None:
        """Snapshot the target file before a mutating tool runs. Returns the checkpoint seq or None."""
        path = args.get("path")
        if not isinstance(path, str) or not path.strip():
            return None
        try:
            p = ws.resolve(path)
            rel = ws._rel(p)
        except Exception:  # noqa: BLE001
            return None
        seq = self.next_seq()
        d = self.root / f"{seq:04d}"
        existed = p.is_file()
        manifest = {
            "seq": seq,
            "at": datetime.now().isoformat(timespec="seconds"),
            "tool": tool,
            "path": rel,
            "existed": existed,
            "root": str(ws.root),
        }
        try:
            d.mkdir(parents=True, exist_ok=True)
            if existed:
                shutil.copy2(p, d / "before.bin")
            (d / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        except OSError:
            return None
        return seq

    def list(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for d in self._dirs():
            try:
                rec = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(rec, dict):
                out.append(rec)
        return out

    def restore_after(self, keep_seq: int = 0) -> list[str]:
        """Undo every snapshot with seq > keep_seq, newest first. Returns the restored paths."""
        restored: list[str] = []
        dirs = [d for d in self._dirs() if int(d.name) > int(keep_seq)]
        for d in reversed(dirs):
            try:
                m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
                root_raw = str(m.get("root") or "")
                rel = str(m.get("path") or "")
                if not root_raw or not rel:
                    shutil.rmtree(d, ignore_errors=True)
                    continue
                root = Path(root_raw).resolve()
                target = (root / rel).resolve()
                if target != root and root not in target.parents:
                    shutil.rmtree(d, ignore_errors=True)
                    continue
                backup = d / "before.bin"
                if m.get("existed") and backup.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(backup, target)
                    restored.append(rel)
                elif not m.get("existed") and target.is_file():
                    target.unlink()
                    restored.append(rel)
                shutil.rmtree(d, ignore_errors=True)
            except (OSError, ValueError):
                continue
        return restored
