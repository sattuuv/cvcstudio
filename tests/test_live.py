"""Live-session edge cases, exercised in-process against a throwaway data folder.

Three situations are pinned down: a provider answer that claims to be live yet
carries no playable address, a stop request landing while that address is
still being looked up, and an encoder process that ignores a polite stop.
No network call and no real encoder process is ever started.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-live-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

import yt_dlp  # noqa: E402
from studio import auth, creators, ctx, db, jobs, live  # noqa: E402

db.init()
# Session teardown work is drained by this worker, so it has to be running.
threading.Thread(target=jobs._live_worker, daemon=True).start()

failures = []
CHANNEL = "https://www.twitch.tv/somebody"
PLAYABLE = {"urls": ["http://127.0.0.1:9/x.m3u8"], "title": "t", "uploader": "u"}


def check(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


def wait_until(predicate, seconds=4.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


owner, _ = auth._create("live@example.com", "Live", password_hash="x")

# A live answer whose format list holds no address must surface as NotLive.
yt_dlp.YoutubeDL.extract_info = (
    lambda self, url, download=False: {"is_live": True, "requested_formats": [{}]}
)
try:
    live.resolve(CHANNEL)
    raised_not_live = False
except live.NotLive:
    raised_not_live = True
except Exception as err:  # noqa: BLE001 - reported, then counted as a failure
    raised_not_live = False
    print("  got", type(err).__name__, err)
check("a live answer with no stream address raises NotLive, not KeyError", raised_not_live)


def queued_live_job(creator_id, name):
    job = jobs.create(
        {"type": "live", "url": CHANNEL, "name": name}, {},
        enqueue=False, creator=creator_id, kind="live",
    )
    job.update(status="live", stage="Connecting to the stream")
    jobs.save(job)
    return job


with ctx.as_user(owner.id):
    creator = creators.create({"name": "Streamer", "channel": CHANNEL})
    genuine_popen = live.subprocess.Popen

    # Stop arrives mid-lookup: once the lookup finally answers, nothing may
    # be launched for a session that is already shutting down.
    lookup_entered = threading.Event()
    release_lookup = threading.Event()
    launch_attempts = []

    def blocking_resolve(url, *args, **kwargs):
        lookup_entered.set()
        release_lookup.wait(4)
        return dict(PLAYABLE)

    def forbidden_launch(*args, **kwargs):
        launch_attempts.append(args)
        raise FileNotFoundError("ffmpeg missing")

    live.resolve = blocking_resolve
    live.subprocess.Popen = forbidden_launch
    try:
        session = live.Session(queued_live_job(creator["id"], "y live"), creator)
        session.start()
        lookup_entered.wait(4)
        session.stop()
        release_lookup.set()
        settled = wait_until(lambda: session.ended and session.finished)
    finally:
        live.subprocess.Popen = genuine_popen
    check("ffmpeg is never started when stop came during the lookup",
          not launch_attempts, f"Popen calls={len(launch_attempts)}")
    check("a session stopped during the lookup ends", settled,
          f"ended={session.ended} finished={session.finished}")

    # An encoder that never exits on terminate() must be force-killed once
    # the wait for it times out.
    kill_calls = []

    class UnresponsiveEncoder:
        class _SilentPipe:
            def read(self, size):
                return b""

            def close(self):
                pass

        stdout = _SilentPipe()

        def poll(self):
            return 0 if kill_calls else None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            if timeout is not None and not kill_calls:
                raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=timeout)
            return 0

        def kill(self):
            kill_calls.append(True)

    live.resolve = lambda url, *args, **kwargs: dict(PLAYABLE)
    holder = {}

    def launch_then_stop(*args, **kwargs):
        holder["session"].stop_flag.set()
        return UnresponsiveEncoder()

    live.subprocess.Popen = launch_then_stop
    try:
        stuck = live.Session(queued_live_job(creator["id"], "z live"), creator)
        holder["session"] = stuck
        stuck.start()
        forced = wait_until(lambda: stuck.ended and bool(kill_calls), 30)
    finally:
        live.subprocess.Popen = genuine_popen
    check("a hung ffmpeg process is force-killed after wait timeout",
          bool(kill_calls) and forced, f"killed={kill_calls} ended={stuck.ended}")

print("ALL PASSED" if not failures else f"{len(failures)} failed")
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if failures else 0)
