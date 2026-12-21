"""Putting a ClipVault Studio icon on the desktop.

Settings -> App offers an icon so ClipVault Studio opens like any other
program instead of a website address to remember. The icon runs the
launcher (studio.launch), which starts the server if needed and opens
its own window.

Each system gets the shortcut in its native shape: a .lnk on the desktop
and in the Start menu on Windows, a double-clickable .command file on a
Mac, and a .desktop entry in the applications menu on Linux. Whatever
the shape, it carries the port -- and, when this run was pointed at
particular data or models folders, those folders too, so the icon opens
the same ClipVault Studio the person is looking at now.
"""
import os
import shlex
import subprocess
import sys
from pathlib import Path

from . import config

__all__ = ["ICON", "create"]

ICON = config.ROOT / "web" / "brand" / "clipvault-studio.ico"

# The Windows shortcut is made through PowerShell's WScript.Shell, the
# supported way to write a .lnk. Every value it needs arrives through an
# environment variable, never interpolated into the script text, so a
# folder name with spaces, quotes or dollar signs in it can never be
# read as part of a command. PC_FOLDERS is a "|"-separated list; an
# empty entry means the usual places, desktop and Start menu both.
_WINDOWS = r"""
$ErrorActionPreference = 'Stop'
$wscript = New-Object -ComObject WScript.Shell
$written = @()
foreach ($entry in $env:PC_FOLDERS.Split('|')) {
  if ($entry) {
    $targets = @($entry)
  } else {
    $targets = @([Environment]::GetFolderPath('Desktop'),
                 [Environment]::GetFolderPath('Programs'))
  }
  foreach ($dir in $targets) {
    $lnkPath = Join-Path $dir 'ClipVault Studio.lnk'
    $shortcut = $wscript.CreateShortcut($lnkPath)
    $shortcut.TargetPath = $env:PC_TARGET
    $shortcut.Arguments = $env:PC_ARGS
    $shortcut.WorkingDirectory = $env:PC_ROOT
    $shortcut.IconLocation = $env:PC_ICON
    $shortcut.Description = 'ClipVault Studio'
    $shortcut.Save()
    $written += $lnkPath
  }
}
$written -join "`n"
"""

# Folders that may have been given to this run only. When one is set in
# the environment but not written in .env, the icon has to carry it
# explicitly (as the matching launcher flag) or it would open a fresh,
# empty ClipVault Studio with none of the videos or keys.
_FOLDER_SETTINGS = (("CLIPVAULT_STUDIO_DATA", "--data"),
                    ("CLIPVAULT_STUDIO_MODELS", "--models"))


def _target() -> str:
    """The program the icon runs: pythonw.exe when there is one.

    The windowless interpreter keeps a black console window from
    flashing up every time the icon is clicked; the launcher starts the
    server itself under the plain interpreter.
    """
    here = Path(sys.executable)
    quiet = here.with_name("pythonw.exe")
    return str(quiet if quiet.is_file() else here)


def _arguments(port: int) -> list:
    """What the icon runs: the launcher, on this port, on these folders."""
    args = ["-m", "studio.launch", "--port", str(int(port))]
    try:
        written_down = (config.ROOT / ".env").read_text(encoding="utf-8")
    except OSError:
        written_down = ""
    for name, flag in _FOLDER_SETTINGS:
        value = os.environ.get(name, "")
        if value and name not in written_down:
            args += [flag, str(Path(value).resolve())]
    return args


def _create_windows(parts: list, folder: str) -> list:
    """Desktop and Start-menu .lnk files, via the script above."""
    env = {**os.environ,
           "PC_FOLDERS": folder,
           "PC_TARGET": _target(),
           "PC_ARGS": subprocess.list2cmdline(parts),
           "PC_ROOT": str(config.ROOT),
           "PC_ICON": str(ICON)}
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive",
         "-Command", _WINDOWS],
        env=env, capture_output=True, text=True, timeout=60,
        creationflags=subprocess.CREATE_NO_WINDOW)
    if done.returncode != 0:
        raise RuntimeError(
            "Windows didn't let ClipVault Studio make the icon.")
    return [line.strip() for line in done.stdout.splitlines()
            if line.strip()]


def _shell_command(parts: list) -> str:
    """The launcher invocation as one shell line, safely quoted.

    Folder names come from the person's own computer and can contain
    spaces or quotes; every piece is quoted rather than trusted.
    """
    return (f"cd {shlex.quote(str(config.ROOT))} && "
            f"exec {shlex.quote(sys.executable)} {shlex.join(parts)}")


def _create_posix(parts: list, folder: str) -> list:
    """A .command file on a Mac, a .desktop entry on Linux."""
    run = _shell_command(parts)
    if sys.platform == "darwin":
        out = (Path(folder) if folder else Path.home() / "Desktop") \
            / "ClipVault Studio.command"
        out.write_text(f"#!/bin/sh\n{run}\n", encoding="utf-8")
    else:
        out = (Path(folder) if folder
               else Path.home() / ".local/share/applications") \
            / "clipvault-studio.desktop"
        out.parent.mkdir(parents=True, exist_ok=True)
        # Comment and Categories are what application menus search and
        # sort by; without them the entry is harder to find than the
        # website address it replaces.
        out.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=ClipVault Studio\n"
            "Comment=Turn long videos and streams into short clips\n"
            f"Exec=sh -c {shlex.quote(run)}\n"
            f"Icon={config.ROOT / 'web/brand/favicon.svg'}\n"
            "Terminal=false\n"
            "Categories=AudioVideo;Video;\n",
            encoding="utf-8")
    out.chmod(0o755)
    return [str(out)]


def create(port: int, folder: str = "") -> list:
    """Make the icon; returns the paths it was put at.

    `folder` overrides where it goes and exists for testing, so the
    test suite never writes to anyone's real desktop.
    """
    parts = _arguments(port)
    if os.name == "nt":
        return _create_windows(parts, folder)
    return _create_posix(parts, folder)
