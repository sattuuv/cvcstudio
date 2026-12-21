"""Finding ffmpeg and ffprobe, and saying so plainly when they are missing.

ClipVault Studio does all of its video work through these two programs,
which are not part of ClipVault Studio and have to be on the computer.
When they are missing, Windows reports only "[WinError 2] The system
cannot find the file specified" -- true, and useless. So this module
looks for them itself, including in the folders installers put them in
before a running program's PATH has caught up, puts that folder on the
PATH for everything ClipVault Studio runs, and when they really are not
there, explains in plain words what to install, before any video is
started.

It imports nothing from the rest of ClipVault Studio, on purpose: the
error-translation code reaches for it while reporting failures, and it
must stay importable even when everything else is broken.
"""
import os
import shutil
import sys
import time
from pathlib import Path

__all__ = ["NEEDED", "HELP", "setup", "missing", "explain"]

NEEDED = ("ffmpeg", "ffprobe")

# What to tell the person, per system: the one command that installs
# ffmpeg there, and the restart that lets ClipVault Studio see it.
_INSTALL = {
    "win32": "Open a terminal and run:  winget install Gyan.FFmpeg",
    "darwin": "Run:  brew install ffmpeg",
}
HELP = ("ClipVault Studio needs ffmpeg to work on video, and it isn't "
        "installed on this computer yet. "
        + _INSTALL.get(sys.platform, "Run:  sudo apt install ffmpeg")
        + "  Then close ClipVault Studio and start it again.")

# The last look: when it happened, and what was missing then. Starts
# pessimistic so the first missing() call always checks for real if the
# import-time setup() below has somehow not run.
_seen = {"at": 0.0, "missing": list(NEEDED)}

# While something is missing, look again this often: installing ffmpeg
# mid-session is then noticed without a restart, whenever it landed in
# one of the usual folders.
_RECHECK_AFTER = 20


def _bundled_places() -> list:
    """Folders inside or beside the ClipVault Studio install itself."""
    root = Path(__file__).resolve().parent.parent
    return [root / "ffmpeg" / "bin", root / "bin", root]


def _windows_places() -> list:
    """Where Windows installers leave ffmpeg before PATH catches up.

    winget, Chocolatey and Scoop each have their own corner, and a
    manual unzip usually lands in an "ffmpeg" folder under Program
    Files or the system drive.
    """
    env = os.environ.get
    places = []
    local = Path(env("LOCALAPPDATA") or "")
    if str(local) not in ("", "."):
        winget = local / "Microsoft" / "WinGet"
        places.append(winget / "Links")
        packages = winget / "Packages"
        if packages.is_dir():
            for package in packages.glob("*FFmpeg*"):
                places += [package / "bin", *package.glob("*/bin")]
    for base in (env("ProgramFiles"), env("ProgramFiles(x86)"),
                 env("SystemDrive", "C:") + "\\"):
        if base:
            places += [Path(base) / "ffmpeg" / "bin", Path(base) / "ffmpeg"]
    if env("ProgramData"):
        places.append(Path(env("ProgramData")) / "chocolatey" / "bin")
    if env("USERPROFILE"):
        home = Path(env("USERPROFILE"))
        places += [home / "scoop" / "shims", home / "ffmpeg" / "bin"]
    return places


def _places() -> list:
    """Folders to search for ffmpeg, best first, without repeats.

    An explicitly configured folder (CLIPVAULT_STUDIO_FFMPEG_DIR, for
    ffmpeg living somewhere unusual) outranks every guess.
    """
    ordered = []
    configured = os.environ.get("CLIPVAULT_STUDIO_FFMPEG_DIR")
    if configured:
        ordered.append(Path(configured))
    ordered += _bundled_places()
    if sys.platform == "win32":
        ordered += _windows_places()
    else:
        ordered += [Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
                    Path("/usr/bin"), Path("/snap/bin")]
    # The same folder can arrive by several routes (the install folder
    # is also /usr/local/bin on some setups); searching it twice would
    # only risk putting it on the PATH twice.
    places = []
    for place in ordered:
        if place not in places:
            places.append(place)
    return places


def _adopt(folder: Path):
    """Put `folder` at the front of the PATH for everything run from here."""
    os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")


def setup() -> list:
    """Make ffmpeg and ffprobe reachable; returns the ones not found.

    A program already on the PATH is left alone. One found in a usual
    folder has that folder adopted onto the PATH, so every later
    subprocess finds it by name. Safe to call again -- missing() does,
    while something is still missing.
    """
    suffix = ".exe" if sys.platform == "win32" else ""
    not_found = []
    for name in NEEDED:
        if shutil.which(name):
            continue
        for folder in _places():
            try:
                present = (folder / (name + suffix)).is_file()
            except OSError:
                present = False
            if present:
                _adopt(folder)
                break
        if not shutil.which(name):
            not_found.append(name)
    _seen.update(at=time.time(), missing=not_found)
    return not_found


def missing() -> list:
    """What is still missing, re-checked every so often while any is.

    The re-check is what lets a person install ffmpeg, come back to the
    already-open ClipVault Studio, and simply carry on.
    """
    if _seen["missing"] and time.time() - _seen["at"] > _RECHECK_AFTER:
        setup()
    return list(_seen["missing"])


def explain(e) -> str:
    """The plain-words version of "the program could not be found".

    Returns HELP when the error is that failure -- recognised by type,
    by Windows' error number, or by the shell's wording naming one of
    the two programs -- and "" for anything else, so unrelated errors
    keep their own message. A bare "file not found" only counts when
    ffmpeg really is missing or the message names it: a missing video
    file must not be reported as a missing ffmpeg.
    """
    text = str(e)
    not_found = (isinstance(e, FileNotFoundError)
                 or "WinError 2" in text
                 or "No such file or directory: 'ff" in text)
    if not not_found:
        return ""
    if missing() or "ffmpeg" in text or "ffprobe" in text \
            or "WinError 2" in text:
        return HELP
    return ""


# Look once at import, so the PATH is already right before the first
# video is started and the dashboard can warn immediately.
setup()
