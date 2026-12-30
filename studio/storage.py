"""The one folder ClipVault Studio keeps everything in, and moving it.

Videos, clips, recordings, creator lists, the database and speech models
all live under a single data folder the owner can see and relocate.  A new
location chosen in Settings is recorded in ``storage.json`` and takes
effect at the next start (config.py performs the move then, before any
file is open); nothing moves while the app is running.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config, load

# Cache for used_bytes(): walking the whole tree is done at most minutely.
_used = {"at": 0.0, "bytes": 0}


def _size(folder: Path) -> int:
    """Total bytes under ``folder``, skipping files that vanish mid-walk."""
    total = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def used_bytes() -> int:
    """Bytes held by the data folder, refreshed at most once a minute."""
    if time.time() - _used["at"] > 60:
        _used.update(at=time.time(), bytes=_size(config.DATA_DIR))
    return _used["bytes"]


def drive_of(path: Path) -> str:
    """The drive/root a path lives on, for plain-language messages."""
    resolved = Path(path).resolve()
    return resolved.drive or resolved.anchor or str(resolved)


def shutil_free(path: Path) -> float:
    """Free space on ``path``'s drive, in GB."""
    return shutil.disk_usage(path).free / 1e9


def full_message() -> str:
    """User-facing explanation when there is no room for a new video."""
    try:
        free = shutil_free(config.DATA_DIR)
    except OSError:
        free = 0.0
    return (
        f"The drive ClipVault Studio saves to ({drive_of(config.DATA_DIR)}) "
        f"is almost full: {free:.1f} GB free, and ClipVault Studio needs "
        f"at least {load.MIN_FREE_DISK_GB:g} GB to make clips safely. "
        f"Free up some space on that drive, or move ClipVault Studio's "
        f"folder to a bigger drive in Settings, Storage."
    )


def pending() -> str:
    """A chosen folder awaiting the next start, or ``""`` if none."""
    try:
        chosen = json.loads(config.STORAGE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(chosen, dict):
        return ""
    path = str(chosen.get("path") or "")
    if path and Path(path).resolve() != config.DATA_DIR.resolve():
        return path
    return ""


def info(local: bool) -> dict:
    """Storage summary for Settings: location, usage, headroom, state."""
    try:
        usage = shutil.disk_usage(config.DATA_DIR)
        free, total = usage.free / 1e9, usage.total / 1e9
    except OSError:
        free, total = 0.0, 0.0
    return {
        "path": str(config.DATA_DIR.resolve()),
        "drive": drive_of(config.DATA_DIR),
        "free_gb": round(free, 1),
        "total_gb": round(total, 1),
        "used_gb": round(used_bytes() / 1e9, 2),
        "min_free_gb": load.MIN_FREE_DISK_GB,
        "full": free < load.MIN_FREE_DISK_GB,
        "fixed": config.DATA_FROM == "env",
        "pending": pending(),
        # Folder windows only make sense on the machine running the app.
        "local": bool(local),
    }


def open_folder() -> None:
    """Reveal the data folder in the OS file manager."""
    path = str(config.DATA_DIR.resolve())
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - the owner's own folder, locally
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


# Run in a child interpreter so a GUI toolkit is never imported into the
# server process (and a hung dialog cannot wedge it).
_PICK_SCRIPT = (
    "import tkinter as tk\n"
    "from tkinter import filedialog\n"
    "root = tk.Tk()\n"
    "root.withdraw()\n"
    "root.attributes('-topmost', True)\n"
    "print(filedialog.askdirectory("
    "title='Choose where ClipVault Studio keeps its videos and clips') or '')\n"
)


_PICK = _PICK_SCRIPT  # historical alias


def pick_folder() -> str:
    """Show the OS folder picker; return the choice or ``""``."""
    try:
        result = subprocess.run(
            [sys.executable, "-c", _PICK_SCRIPT], capture_output=True,
            text=True, timeout=600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    lines = (result.stdout or "").strip().splitlines()
    if result.returncode == 0 and lines and lines[-1].strip():
        return str(Path(lines[-1]))
    return ""


def _validate_target(raw_path: str) -> Path:
    """Resolve and sanity-check a proposed data folder."""
    raw = str(raw_path or "").strip().strip('"')
    if not raw:
        raise ValueError("Choose a folder.")
    candidate = Path(os.path.expanduser(raw))
    if not candidate.is_absolute():
        raise ValueError(
            "Give the whole path of the folder, for example "
            "D:\\ClipVault Studio.")
    new, old = candidate.resolve(), config.DATA_DIR.resolve()
    if new == old:
        raise ValueError("That is the folder ClipVault Studio already uses.")
    if old in new.parents or new in old.parents:
        raise ValueError(
            "Choose a folder that is not inside ClipVault Studio's current "
            "folder (or the other way round).")
    return new


def _ensure_writable(new: Path) -> None:
    try:
        new.mkdir(parents=True, exist_ok=True)
        probe = new / ".clipvault-studio-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError:
        raise ValueError(
            "ClipVault Studio can't write to that folder. Choose another "
            "one, or check the drive is connected.") from None


def _ensure_room(new: Path, move: bool) -> None:
    old = config.DATA_DIR.resolve()
    # Moving within one drive is a rename; across drives the contents must
    # fit alongside the safety floor.
    need = used_bytes() / 1e9 if move and drive_of(new) != drive_of(old) else 0.0
    if shutil_free(new) < need + load.MIN_FREE_DISK_GB:
        raise ValueError(
            f"There isn't enough room there: {shutil_free(new):.1f} GB "
            f"free, and ClipVault Studio needs about "
            f"{need + load.MIN_FREE_DISK_GB:.1f} GB.")


def change(path: str, move: bool = True) -> dict:
    """Choose a new data folder, effective at the next start.

    The target is validated now (absolute, not nested with the current
    folder, writable, roomy enough); the choice is written atomically to
    ``storage.json`` for config.py to act on at startup.  With ``move``,
    the current contents travel to the new folder at that point.
    """
    if config.DATA_FROM == "env":
        raise ValueError(
            "The folder is set with CLIPVAULT_STUDIO_DATA in the .env file. "
            "Change it there, or remove that line to choose it here.")
    new = _validate_target(path)
    _ensure_writable(new)
    _ensure_room(new, move)
    record = {"path": str(new)}
    if move:
        record["move_from"] = str(config.DATA_DIR.resolve())
    tmp = config.STORAGE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, indent=1), encoding="utf-8")
    tmp.replace(config.STORAGE_FILE)
    return {"path": str(new), "move": bool(move)}


def cancel_change() -> None:
    """Forget a pending folder choice that has not taken effect yet."""
    if not pending():
        return
    if config.DATA_FROM == "chosen":
        # Keep pointing at the folder already in use.
        config.STORAGE_FILE.write_text(
            json.dumps({"path": str(config.DATA_DIR.resolve())}, indent=1),
            encoding="utf-8")
    else:
        config.STORAGE_FILE.unlink(missing_ok=True)
