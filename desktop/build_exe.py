#!/usr/bin/env python3
"""Build the single-file gagaa desktop exe.

    python build_exe.py            # freeze bridge -> cargo/tauri build -> copy gagaa.exe
    python build_exe.py --bridge   # only re-freeze the python bridge (resources/gagaa_bridge.exe)

Pipeline:
  1. PyInstaller --onefile on ../bridge.py (with the DeepSeek PoW js + default config as data)
     -> src-tauri/resources/gagaa_bridge.exe   (the Tauri binary embeds these bytes)
  2. tauri build --no-bundle                  -> src-tauri/target/release/gagaa.exe
  3. copy                                     -> desktop/gagaa.exe  (one file, nothing else needed)
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

DESKTOP = Path(__file__).resolve().parent
AGENT = DESKTOP.parent
TAURI = DESKTOP / "src-tauri"
RESOURCES = TAURI / "resources"
BRIDGE_EXE = RESOURCES / "gagaa_bridge.exe"
WORK = DESKTOP / "build_tmp" / "pyi"

DATA_FILES = [
    "ds_pow.js",
    "ds_worker.js",
    "ds_worker_data.js",
    "config.json",
    "INSTRUCTIONS.md",
    "MEMORY.md",
]

SEP = ";" if os.name == "nt" else ":"


def run(cmd: list[str], cwd: Path) -> None:
    print(">", " ".join(str(c) for c in cmd), flush=True)
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    rc = subprocess.run(cmd, cwd=str(cwd), env=env).returncode
    if rc != 0:
        sys.exit(f"command failed ({rc}): {' '.join(str(c) for c in cmd)}")


def build_bridge() -> None:
    RESOURCES.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--console",
        "--name", "gagaa_bridge",
        "--distpath", str(RESOURCES),
        "--workpath", str(WORK),
        "--specpath", str(WORK),
        "--paths", str(AGENT),
        "--hidden-import", "tkinter",
        "--hidden-import", "tkinter.filedialog",
    ]
    for name in DATA_FILES:
        src = AGENT / name
        if not src.is_file():
            sys.exit(f"missing data file: {src}")
        cmd += ["--add-data", f"{src}{SEP}."]
    cmd.append(str(AGENT / "bridge.py"))
    run(cmd, AGENT)
    if not BRIDGE_EXE.is_file():
        sys.exit(f"PyInstaller did not produce {BRIDGE_EXE}")
    print(f"bridge: {BRIDGE_EXE}  ({BRIDGE_EXE.stat().st_size / 1024 / 1024:.1f} MB)")


def build_tauri() -> None:
    npm = "npm.cmd" if os.name == "nt" else "npm"
    if shutil.which(npm) is None:
        npm = "npm"
    run([npm, "run", "build"], DESKTOP)
    out = TAURI / "target" / "release" / "gagaa.exe"
    if not out.is_file():
        sys.exit(f"tauri build did not produce {out}")
    final = DESKTOP / "gagaa.exe"
    try:
        shutil.copy2(out, final)
    except PermissionError:
        sys.exit(f"cannot overwrite {final} — close the running gagaa.exe and retry")
    print(f"exe:    {final}  ({final.stat().st_size / 1024 / 1024:.1f} MB)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bridge", action="store_true", help="only re-freeze the python bridge")
    args = ap.parse_args()
    build_bridge()
    if not args.bridge:
        build_tauri()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
