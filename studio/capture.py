"""Owns the ffmpeg process that records one live stream.

Two placements, one interface (``alive()`` / ``stop()``):

* :class:`Local` -- ffmpeg is a child of the app.  Simple, and a restart of
  the app ends the recording.
* :class:`Remote` -- ffmpeg runs in the separate recorder service
  (``CLIPVAULT_STUDIO_RECORDER=1``, see studio/recorder.py), so deploying a
  new app never cuts a recording; the new app re-attaches via
  :func:`running`.

App and recorder exchange small JSON files under ``DATA/recorder``:
``<job>.json`` requests a run, ``<job>.stop`` (or removing the request)
ends it, and ``<job>.state.json`` reports back with a heartbeat.  That file
protocol is a compatibility surface -- the recorder is not restarted on
deploy, so an older recorder must still understand a newer app.  Do not
rename keys or files here.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import config

# Seconds without a heartbeat before the recorder counts as gone.
BEAT_STALE = 20


def remote() -> bool:
    """Whether recordings are delegated to the recorder service."""
    return config.RECORDER


def folder() -> Path:
    """The exchange folder, created on demand."""
    path = config.DATA_DIR / "recorder"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write(path: Path, data: dict) -> bool:
    """Publish ``data`` as JSON atomically; never raise.

    The payload goes to a per-process temp file first and is renamed over
    the target, so a reader never sees a half-written file.  On Windows the
    rename can be refused while the other side holds the file open, so it
    is retried briefly; giving up is safe because the next heartbeat a
    second or two later carries the same news.
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data), encoding="utf-8")
        for _attempt in range(8):
            try:
                tmp.replace(path)
                return True
            except PermissionError:
                time.sleep(0.05)
    except OSError:
        pass
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass
    return False


def _read(path: Path) -> dict:
    """Read a JSON exchange file, treating missing/corrupt as empty."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _fresh(state: dict) -> bool:
    """Whether a state/ready payload's heartbeat is still recent."""
    return time.time() - float(state.get("beat") or 0) < BEAT_STALE


class Local:
    """ffmpeg running as a child of this process."""

    def __init__(self, cmd, cwd: Path):
        from . import adskip, media

        # Twitch is read through the ad-skipping relay (studio/adskip.py).
        command = adskip.prepare(cmd)
        log_path = Path(cwd).parent / "ffmpeg.log"
        with open(log_path, "ab") as errlog:
            self.proc = subprocess.Popen(
                command, cwd=cwd, stdout=subprocess.DEVNULL,
                stderr=errlog, creationflags=media.NO_WINDOW,
            )

    def alive(self) -> bool:
        return self.proc.poll() is None

    def stop(self) -> None:
        """Terminate ffmpeg without blocking the caller.

        A helper thread escalates to a kill if the process is still around
        five seconds later.
        """
        if not self.alive():
            return
        self.proc.terminate()
        threading.Thread(target=self._reap, daemon=True,
                         name="ffmpeg_stop").start()

    def _reap(self) -> None:
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass


class Remote:
    """Handle to an ffmpeg running in the recorder service."""

    def __init__(self, jid: str, run: str, asked: float):
        self.jid, self.run, self.asked = jid, run, asked

    def state(self) -> dict:
        return _read(folder() / f"{self.jid}.state.json")

    def _asked_for(self) -> bool:
        """Whether our request file is still the current one for this job."""
        return _read(folder() / f"{self.jid}.json").get("run") == self.run

    def alive(self) -> bool:
        state = self.state()
        if state.get("run") != self.run:
            # Not picked up yet: the recorder polls every second, so allow
            # a grace period while the request stands.
            return self._asked_for() and time.time() - self.asked < BEAT_STALE
        return bool(state.get("running")) and _fresh(state)

    def stop(self) -> None:
        if not self._asked_for():
            # Already finished; a stop file now would only linger.
            return
        try:
            (folder() / f"{self.jid}.stop").write_text(self.run, encoding="utf-8")
        except OSError:
            pass


def recorder_up() -> bool:
    """Whether the recorder service has heartbeat recently."""
    state = _read(folder() / "recorder.ready")
    stamp = float(state.get("beat") or state.get("since") or 0)
    return time.time() - stamp < BEAT_STALE


def start(jid: str, cmd: list, cwd: Path):
    """Start recording, in the recorder when available, else locally.

    Falling back to :class:`Local` keeps recording working (it just ends
    with the app) when the recorder service is absent or down.
    """
    if not remote() or not recorder_up():
        return Local(cmd, cwd)
    run = uuid.uuid4().hex[:12]
    (folder() / f"{jid}.stop").unlink(missing_ok=True)
    _write(folder() / f"{jid}.json", {
        "run": run,
        "cmd": [str(part) for part in cmd],
        "cwd": str(cwd),
        "asked": time.time(),
    })
    return Remote(jid, run, time.time())


def running(jid: str):
    """Re-attach to a recorder ffmpeg still running for ``jid``, or None."""
    if not remote():
        return None
    state = _read(folder() / f"{jid}.state.json")
    if state.get("running") and _fresh(state):
        return Remote(jid, state.get("run", ""), 0.0)
    return None


def forget(jid: str) -> None:
    """Remove every exchange file for a finished recording.

    Deleting the request also tells the recorder to stop that ffmpeg, so
    this doubles as the hard-stop path when the app drops a recording.
    """
    base = folder()
    targets = [base / f"{jid}.json", base / f"{jid}.stop",
               base / f"{jid}.state.json", *base.glob(f"{jid}.*.tmp")]
    for target in targets:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
