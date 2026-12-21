"""Standalone recorder service: supervises the ffmpegs that record streams.

Run as ``python -m studio.recorder`` (the ``recorder`` service in
docker-compose.yml) and deliberately left running across app deploys, so
updating ClipVault Studio never interrupts a recording.

The service is intentionally narrow: it executes only ffmpeg commands the
app writes to ``DATA/recorder/<job>.json`` (protocol in studio/capture.py),
inside that recording's buffer folder, and reports each job in
``<job>.state.json``.  It knows nothing else about the app, which is why it
rarely needs updating -- and why the file protocol must stay stable.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path

from . import adskip, capture, config

POLL = 1.0          # seconds between scans of the exchange folder
BEAT_EVERY = 2.0    # seconds between heartbeat writes
_KILL_AFTER = 10    # seconds between terminate and kill for a stopping job


def _allowed(cmd, cwd: Path) -> bool:
    """Gate every request: ffmpeg only, inside the data folder only."""
    try:
        inside = Path(cwd).resolve().is_relative_to(config.DATA_DIR.resolve())
    except (OSError, ValueError):
        inside = False
    return (bool(cmd)
            and Path(str(cmd[0])).name in ("ffmpeg", "ffmpeg.exe")
            and inside
            and Path(cwd).is_dir())


def _gone(path: Path) -> None:
    """Best-effort delete; a file held open briefly is retried next round."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _report(folder: Path, jid: str, run, now: float, **extra) -> None:
    # Keep the historical key order (run, running, pid, beat, ...) so state
    # files stay byte-comparable with ones an older recorder wrote.
    state = {"run": run}
    for key in ("running", "pid"):
        if key in extra:
            state[key] = extra.pop(key)
    state["beat"] = now
    state.update(extra)
    capture._write(folder / f"{jid}.state.json", state)


def _launch(folder: Path, jid: str, run, cmd, cwd: Path,
            procs: dict, ending: dict, now: float) -> None:
    """Start one requested ffmpeg, or refuse it in its state file."""
    previous = procs.get(jid)
    if previous is not None:
        previous[1].terminate()  # a newer run supersedes the old process
    if not _allowed(cmd, cwd):
        _report(folder, jid, run, now, running=False, note="refused")
        _gone(folder / f"{jid}.json")
        procs.pop(jid, None)
        return
    # Twitch is read through the ad-skipping relay, next to ffmpeg.
    command = adskip.prepare(cmd)
    with open(cwd.parent / "ffmpeg.log", "ab") as errlog:
        proc = subprocess.Popen(command, cwd=cwd,
                                stdout=subprocess.DEVNULL, stderr=errlog)
    procs[jid] = (run, proc)
    ending.pop(jid, None)
    _report(folder, jid, run, now, running=True, pid=proc.pid, started=now)


def _scan_requests(folder: Path, procs: dict, ending: dict, now: float) -> None:
    for request in sorted(folder.glob("*.json")):
        if request.name.endswith(".state.json"):
            continue
        jid = request.stem
        want = capture._read(request)
        run = want.get("run")
        current = procs.get(jid)
        if not run or (current is not None and current[0] == run):
            continue
        _launch(folder, jid, run, want.get("cmd") or [],
                Path(want.get("cwd") or "."), procs, ending, now)


def _supervise(folder: Path, procs: dict, ending: dict, now: float) -> None:
    """Advance stop requests and reap finished processes, without waiting.

    Terminating is fire-and-forget (escalating to a kill after
    ``_KILL_AFTER`` seconds) so one stuck ffmpeg cannot stall the
    heartbeats of the others.
    """
    for jid, (run, proc) in list(procs.items()):
        stop_file = folder / f"{jid}.stop"
        forgotten = not (folder / f"{jid}.json").exists()
        if stop_file.exists() or forgotten or jid in ending:
            if proc.poll() is None:
                if jid not in ending:
                    proc.terminate()
                    ending[jid] = now
                elif now - ending[jid] > _KILL_AFTER:
                    proc.kill()
            _gone(stop_file)
        if proc.poll() is not None:
            if forgotten:
                _gone(folder / f"{jid}.state.json")
            else:
                _report(folder, jid, run, now,
                        running=False, code=proc.returncode)
            _gone(folder / f"{jid}.json")
            procs.pop(jid, None)
            ending.pop(jid, None)
    # Stop files for jobs that are already over have nothing to stop.
    for stop_file in folder.glob("*.stop"):
        if stop_file.stem not in procs:
            _gone(stop_file)


def _heartbeat(folder: Path, procs: dict, last_beat: float,
               born: float, now: float) -> float:
    if now - last_beat < BEAT_EVERY:
        return last_beat
    capture._write(folder / "recorder.ready",
                   {"pid": os.getpid(), "since": born, "beat": now})
    for jid, (run, proc) in procs.items():
        if proc.poll() is None:
            _report(folder, jid, run, now, running=True, pid=proc.pid)
    return now


def _round(folder: Path, procs: dict, ending: dict,
           last_beat: float, born: float) -> float:
    """One pass: launch requests, supervise processes, heartbeat."""
    now = time.time()
    _scan_requests(folder, procs, ending, now)
    _supervise(folder, procs, ending, now)
    return _heartbeat(folder, procs, last_beat, born, now)


def _fail_stale_requests(folder: Path, born: float) -> None:
    """Report recordings requested before this recorder started as ended.

    Their ffmpeg died with the previous recorder; telling the app lets it
    move on instead of waiting.  Requests made during startup are kept.
    """
    for request in folder.glob("*.json"):
        if request.name.endswith(".state.json"):
            continue
        if float(capture._read(request).get("asked") or 0) >= born - 1:
            continue
        state = capture._read(folder / f"{request.stem}.state.json")
        _report(folder, request.stem, state.get("run"), time.time(),
                running=False, note="recorder restarted")
        _gone(request)


def main() -> int:
    folder = capture.folder()
    procs: dict = {}    # job id -> (run id, Popen)
    ending: dict = {}   # job id -> when its ffmpeg was told to end
    born = time.time()
    _fail_stale_requests(folder, born)

    stopping: list = []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(1))
    capture._write(folder / "recorder.ready",
                   {"pid": os.getpid(), "since": born})
    print("[recorder] ready", flush=True)

    last_beat = 0.0
    while not stopping:
        try:
            last_beat = _round(folder, procs, ending, last_beat, born)
        except Exception:  # noqa: BLE001 - one bad file must not end recordings
            traceback.print_exc()
        time.sleep(POLL)

    # The recorder itself is stopping (only for its own update): end its
    # ffmpegs cleanly and withdraw the ready file so the app records
    # locally until the recorder returns.
    _gone(folder / "recorder.ready")
    for jid, (run, proc) in procs.items():
        if proc.poll() is None:
            proc.terminate()
        _report(folder, jid, run, time.time(),
                running=False, note="recorder stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
