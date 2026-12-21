"""Is there a newer ClipVault Studio? Checked quietly, once a minute.

The running version is the git commit this folder was on when ClipVault
Studio started, read straight from ``.git`` (no git program needed for
that). In the background, once a minute, GitHub is asked which commit
the project is on now -- one small request to the same address ``git``
itself uses, which has no hourly allowance to run out of. Only when
that commit changes does the GitHub API get asked what was added, so
the notice can show what changed before anyone decides. Nothing about
this computer or its users is sent, and only the owner ever sees the
notice: which version is running, which is newest, the list of changes,
and whether a restart alone would finish the job.

    CLIPVAULT_STUDIO_UPDATE_REPO     where to look (default: the project's own repository; a fork points at itself)
    CLIPVAULT_STUDIO_UPDATE_BRANCH   which branch (default: main)
    CLIPVAULT_STUDIO_UPDATE_CHECK=0  never look

Updating from the dashboard (**Update now**) is always the owner's
choice; **Update automatically** is off unless switched on. Either way
it is ``git pull``, the requirements if they changed, then ClipVault
Studio starts itself again -- only while nothing is recording or making
clips, and if the new version cannot start, the old one is put back.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

from . import config

REPO = (config.env("CLIPVAULT_STUDIO_UPDATE_REPO") or "sattuuv/clipvault-studio").strip().strip("/")
BRANCH = (config.env("CLIPVAULT_STUDIO_UPDATE_BRANCH") or "main").strip()
ON = config.env("CLIPVAULT_STUDIO_UPDATE_CHECK", "1") != "0" and bool(
    re.fullmatch(r"[\w.\-]+/[\w.\-]+", REPO))
EVERY = 60  # seconds between looks
UA = {"User-Agent": "ClipVault Studio-update-check"}

_SHA = re.compile(r"[0-9a-f]{40}")
_state = {"checked": 0.0, "result": None, "seen": "", "notes": None}
_lock = threading.Lock()
_started = False


# --------------------------------------------------------------------------
# Which version is here
# --------------------------------------------------------------------------

def _git_dir() -> Path:
    """The folder holding HEAD and the refs, following the pointer file a
    worktree or submodule leaves in place of a real .git folder."""
    git = config.ROOT / ".git"
    if git.is_file():
        pointer = git.read_text(encoding="utf-8").split(":", 1)[1].strip()
        git = (config.ROOT / pointer).resolve()
    return git


def _ref_value(git: Path, ref: str) -> str:
    """A branch ref's commit, from its loose file or from packed-refs. A
    worktree keeps its branches in the main repository's folder, named
    by the commondir file."""
    places = [git]
    commondir = git / "commondir"
    if commondir.is_file():
        places.append((git / commondir.read_text(encoding="utf-8").strip()).resolve())
    for place in places:
        loose = place / ref
        if loose.is_file():
            return loose.read_text(encoding="utf-8").strip()
        packed = place / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
    return ""


def current() -> str:
    """The commit this folder is on now, or "" when it was not installed
    with git (a downloaded zip, for example)."""
    try:
        git = _git_dir()
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head if _SHA.fullmatch(head) else ""
        return _ref_value(git, head.split(":", 1)[1].strip())
    except (OSError, IndexError):
        return ""


RUNNING = current()  # the code in memory, until ClipVault Studio is restarted


# --------------------------------------------------------------------------
# Which version is newest
# --------------------------------------------------------------------------

def newest() -> str:
    """The commit the project is on right now, from the address git itself
    asks. "" if it cannot be told."""
    r = httpx.get(f"https://github.com/{REPO}.git/info/refs",
                  params={"service": "git-upload-pack"}, headers=UA, timeout=15)
    if r.status_code != 200:
        return ""  # a private repository, or GitHub is having a moment
    match = re.search(rb"([0-9a-f]{40}) refs/heads/" + re.escape(BRANCH).encode() + rb"[\x00\n]",
                      r.content)
    return match.group(1).decode() if match else ""


def _what_changed(here: str):
    """(how many commits newer, their first lines, newest first), or None
    if GitHub's API will not say right now."""
    r = httpx.get(f"https://api.github.com/repos/{REPO}/compare/{here}...{BRANCH}",
                  timeout=20, headers={"Accept": "application/vnd.github+json", **UA})
    if r.status_code != 200:
        return None
    data = r.json()
    notes = []
    for commit in reversed(data.get("commits") or []):
        lines = str((commit.get("commit") or {}).get("message") or "").strip().splitlines()
        committer = (commit.get("commit") or {}).get("committer") or {}
        notes.append({"sha": str(commit.get("sha") or "")[:7],
                      "title": (lines[0] if lines else "")[:140],
                      "date": str(committer.get("date") or "")[:10]})
    return int(data.get("ahead_by") or 0), notes[:20]


def check(force: bool = False):
    """Look once. Returns what the dashboard should say, or None when this
    copy is up to date (or it cannot be told). A look inside the same
    minute asks nothing and repeats the last answer."""
    if not ON:
        return None
    with _lock:
        now = time.time()
        if not force and now - _state["checked"] < EVERY:
            return _state["result"]
        _state["checked"] = now
        here, on_disk = RUNNING, current()
        try:
            top = newest() if here else ""
        except Exception:  # noqa: BLE001 - offline: what was known stays, asked again in a minute
            return _state["result"]
        if not top or top == here:
            _state.update(result=None, seen=top)
            return None
        if top != _state["seen"] or _state["notes"] is None:
            # A commit not seen before: ask what it brought, once.
            _state["seen"] = top
            try:
                _state["notes"] = _what_changed(here)
            except Exception:  # noqa: BLE001
                _state["notes"] = None
        notes = _state["notes"]
        if notes and notes[0] == 0:
            _state["result"] = None  # this copy has its own newer commits: nothing to fetch
            return None
        _state["result"] = {
            "current": here[:7], "latest": top[:7],
            "behind": notes[0] if notes else None,
            "notes": notes[1] if notes else [],
            "url": f"https://github.com/{REPO}/commits/{BRANCH}",
            # The new files are already in the folder (git pull was run):
            # only a restart is left.
            "restart": on_disk == top,
        }
        return _state["result"]


def latest():
    """For the pages: what the last look found. Never waits on GitHub."""
    return _state["result"] if ON else None


# --------------------------------------------------------------------------
# Updating from the dashboard
# --------------------------------------------------------------------------

# What the update is doing now, why the last one failed, and which one.
_inst = {"doing": "", "error": "", "failed": ""}
_idle = lambda: True  # noqa: E731 - set by the server: is nothing recording or being made?
_inst_lock = threading.Lock()
STEPS = (("Getting ready", 8), ("Waiting", 12), ("Downloading", 30),
         ("Installing", 55), ("Checking", 75), ("Restarting", 90))


def _settings_file():
    return config.DATA_DIR / "update.json"


def auto_on() -> bool:
    try:
        return bool(json.loads(_settings_file().read_text(encoding="utf-8")).get("auto"))
    except (OSError, ValueError, AttributeError):
        return False


def set_auto(on: bool):
    _settings_file().write_text(json.dumps({"auto": bool(on)}), encoding="utf-8")
    if on:
        # An update already waiting is installed now, not at the next look.
        threading.Thread(target=_act_now, daemon=True).start()


def _act_now():
    try:
        found = check(force=True)
        if found and not _inst["doing"] and can_install()[0]:
            install()
    except Exception:  # noqa: BLE001 - the once-a-minute check tries again
        pass


def state() -> dict:
    ok, why = can_install()
    return {"can": ok, "why": why, "auto": auto_on(),
            "doing": _inst["doing"], "error": _inst["error"],
            "percent": next((n for start, n in STEPS if _inst["doing"].startswith(start)), 0),
            "version": (RUNNING or "")[:7]}


# --------------------------------------------------------------------------
# "ClipVault Studio was updated": the version that last ran is remembered,
# so a new one is noticed however it got here.
# --------------------------------------------------------------------------

_updated = {}


def note_version(used_before: bool):
    """Called once at start. ``used_before``: this copy already has
    someone's work, so no record means it was updated from a version
    that kept none."""
    if not RUNNING:
        return
    record_file = config.DATA_DIR / "version.json"
    try:
        had = json.loads(record_file.read_text(encoding="utf-8"))
        had = had if isinstance(had, dict) else {}
    except (OSError, ValueError):
        had = {}
    if had.get("version") != RUNNING:
        # The version that ran before is kept too, so "See what's new"
        # can list what came in between.
        had = {"version": RUNNING,
               "updated": time.time() if had.get("version") or used_before else 0,
               "from": str(had.get("version") or "")}
        try:
            record_file.write_text(json.dumps(had), encoding="utf-8")
        except OSError:
            pass
    _updated.clear()
    if had.get("updated") and time.time() - had["updated"] < 7 * 86400:
        _updated.update(version=RUNNING[:7], at=had["updated"],
                        since=str(had.get("from") or ""))


def updated():
    """The version this copy was updated to in the last week, and when
    ("since": the one before, for the page)."""
    if not _updated:
        return None
    return {k: (v[:7] if k == "since" else v) for k, v in _updated.items()}


# --------------------------------------------------------------------------
# The update itself: pull, install, prove it starts, restart -- or put
# the old version back.
# --------------------------------------------------------------------------

def _git(*args, timeout=300) -> str:
    r = subprocess.run(["git", *args], cwd=config.ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout,
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:] or "git failed")
    return r.stdout.strip()


def can_install():
    """(can this copy update itself, and if not, why in plain words)."""
    if not ON:
        return False, "Update checks are switched off on this copy."
    if Path("/.dockerenv").exists():
        return False, "This copy runs in Docker. Update it with: git pull && docker compose up -d --build"
    if not current() or not shutil.which("git"):
        return False, "This copy wasn't installed with git, so it can't update itself. Download the new version from GitHub."
    try:
        if _git("rev-parse", "--abbrev-ref", "HEAD", timeout=30) != BRANCH:
            return False, f"This folder is on another branch than {BRANCH}, so it is left alone."
        if _git("status", "--porcelain", "--untracked-files=no", timeout=60):
            return False, "Files in the ClipVault Studio folder were changed by hand, so updating by itself could lose them."
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return False, "git didn't answer in the ClipVault Studio folder."
    return True, ""


def _starts_ok():
    """Does the new code at least load? Tried in a separate process with
    an empty, throwaway data folder."""
    with tempfile.TemporaryDirectory(prefix="pc-update-", ignore_cleanup_errors=True) as d:
        r = subprocess.run(
            [sys.executable, "-c", "import studio.server"], cwd=config.ROOT,
            capture_output=True, text=True, timeout=180,
            env={**os.environ, "CLIPVAULT_STUDIO_DATA": d,
                 "CLIPVAULT_STUDIO_UPDATE_CHECK": "0", "DATABASE_URL": ""})
    if r.returncode != 0:
        raise RuntimeError("The new version did not start, so the one you had was kept.")


def _download() -> bool:
    """Fetch the new version and what it needs. Puts the old one back if
    anything fails. True when something changed (or only a restart is
    left because the new files were already downloaded earlier)."""
    old = _git("rev-parse", "HEAD", timeout=30)
    _inst["doing"] = "Downloading the new version"
    _git("pull", "--ff-only", "--quiet")
    new = _git("rev-parse", "HEAD", timeout=30)
    if new == old:
        return new != RUNNING
    try:
        if _git("diff", "--name-only", old, new, "--", "requirements.txt", timeout=60):
            _inst["doing"] = "Installing what it needs"
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-r", "requirements.txt"],
                               cwd=config.ROOT, capture_output=True, text=True, timeout=1800)
            if r.returncode != 0:
                raise RuntimeError("Installing the requirements failed: "
                                   + (r.stderr or "").strip()[-200:])
        _inst["doing"] = "Checking the new version"
        _starts_ok()
    except Exception:
        _git("reset", "--keep", old)  # back to the version that works; keeps hand-made changes
        raise
    return True


def _restart():
    """Start ClipVault Studio again, with the same Python, and end this one."""
    if config.env("CLIPVAULT_STUDIO_AUTO_RELOAD") == "1":
        return  # it restarts itself when the files change
    args = [sys.executable, "-m", "studio.server"]
    env = {**os.environ, "CLIPVAULT_STUDIO_RESTARTING": "1"}
    if os.name != "nt":
        os.chdir(config.ROOT)
        os.execve(sys.executable, args, env)
    import ctypes
    seen = bool(ctypes.windll.kernel32.GetConsoleWindow()) and bool(sys.stdout and sys.stdout.isatty())
    subprocess.Popen(args, cwd=config.ROOT, env=env,
                     creationflags=subprocess.CREATE_NEW_CONSOLE if seen else subprocess.CREATE_NO_WINDOW)
    os._exit(0)


def _wait_for_idle(label: str, pause: int):
    while not _idle():
        if label:
            _inst["doing"] = label
        time.sleep(pause)


def install():
    """Update now. One at a time; waits for recordings and videos to
    finish before restarting."""
    if not _inst_lock.acquire(blocking=False):
        return
    target = (_state["result"] or {}).get("latest", "")
    try:
        _inst.update(error="", doing="Getting ready")
        ok, why = can_install()
        if not ok:
            raise RuntimeError(why)
        _wait_for_idle("Waiting for recordings and videos to finish", 15)
        if _download():
            _inst["doing"] = "Restarting ClipVault Studio"
            _wait_for_idle("", 10)
            time.sleep(2)
            _restart()
        _inst["doing"] = ""
    except Exception as e:  # noqa: BLE001
        _inst.update(doing="", error=str(e)[:300], failed=target)
    finally:
        _inst_lock.release()


def install_soon():
    _inst.update(error="", doing="Getting ready")
    threading.Thread(target=install, daemon=True).start()


def start(idle=None):
    """Look every minute, in the background, for as long as ClipVault
    Studio runs; update by itself only if the owner asked for that."""
    global _started, _idle
    if idle:
        _idle = idle
    if not ON or _started:
        return
    _started = True

    def loop():
        while True:
            try:
                found = check()
                if (found and auto_on() and found["latest"] != _inst["failed"]
                        and not _inst["doing"] and _idle() and can_install()[0]):
                    install()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(EVERY)

    threading.Thread(target=loop, daemon=True).start()
