"""Restarting the app while it is recording a stream itself (no separate
recorder service) must not restart the recording at 0:00. The interrupted
recording is picked up again: earlier audio is taken in, the stream is
recorded into the same job, and clock, transcript and clips carry on.

The pretend stream is a tone whose pitch rises 10 Hz each second. The fake
speech model reports which second a piece of audio came from, as in
test_recorder_local.py."""
import copy
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-resume-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_RECORDER="0", CLIPVAULT_STUDIO_VERIFY_EMAIL="0")
sys.path.insert(0, ".")
import numpy as np   # noqa: E402
from studio import alerts, auth, capture, config, creators, ctx, db, jobs, live, transcribe   # noqa: E402

db.init()
failures = []


def check(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


def wait_until(predicate, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.3)
    return False


BEFORE, AFTER = 40, 12   # stream seconds offered before the restart (partly recorded) and after it
stream_files = []
for number, (offset, seconds) in enumerate(((0, BEFORE), (100, AFTER))):
    target = config.DATA_DIR / f"stream{number}.ts"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
                    "-f", "lavfi",
                    "-i", f"aevalsrc=0.5*sin(2*PI*(300*(t+{offset})+5*(t+{offset})*(t+{offset}))):s=44100",
                    "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-g", "10",
                    "-c:a", "aac", str(target)], check=True)
    stream_files.append(target)


def fake_transcribe(audio, on_progress=None, lang=None):
    samples = np.asarray(audio)
    duration = len(samples) / 16000
    if duration < 0.3:
        return []
    negative = samples < 0
    crossings = int(np.count_nonzero(negative[1:] != negative[:-1]))
    pitch = crossings / (2 * duration)
    return [{"w": f"{(pitch - 300) / 10:.2f}", "s": 0.0, "e": round(duration, 2)}]


lookups = []


def fake_resolve(url, height=720):
    lookups.append(time.time())
    if len(lookups) > len(stream_files):
        raise live.NotLive("This channel is not live right now.")
    return {"urls": [str(stream_files[len(lookups) - 1])], "title": "Test stream", "uploader": "Tester"}


real_capture_start = capture.start


def realtime_start(job_id, command, cwd):
    # A local file needs none of the network reconnect options, and -re makes
    # ffmpeg read it at playing speed like a real stream.
    command = list(command)
    for option in ("-reconnect", "-reconnect_streamed", "-reconnect_delay_max"):
        position = command.index(option)
        del command[position:position + 2]
    return real_capture_start(job_id, command[:3] + ["-re"] + command[3:], cwd)


transcribe.transcribe = fake_transcribe
transcribe.model_ready = lambda: True
capture.start = realtime_start
live.resolve = fake_resolve
live.Session._ai_check = lambda self, window=None, why=None: None
alerts.notify = lambda *a, **k: None
threading.Thread(target=jobs._live_worker, daemon=True).start()

account, _ = auth._create("resume@example.com", "resume", password_hash="x")
with ctx.as_user(account.id):
    creator = creators.create({"name": "Tester", "channel": "https://kick.com/teststream"})
    job = live.start_session(creator, "https://kick.com/teststream")
session = live.SESSIONS[job["id"]]
check("the recording is under way",
      wait_until(lambda: session.t_done >= 12 and (session.job.get("live_state") or {}).get("afiles"), 90))

# The app stops. A real restart kills the process, so nothing is tidied:
# keep the job exactly as last saved and leave the stream buffer on disk.
saved_job = copy.deepcopy(job)
session._cleanup = lambda: None
session.cap.stop()
session.stop_flag.set()
live.SESSIONS.pop(job["id"], None)
wait_until(lambda: session.finished, 30)
recorded_before = saved_job["live_state"]["pending_base"] / 16000
saved_job.update(status="done", stage="Recording paused by a server update")

# The app returns while the stream is still on: resume that same recording.
with ctx.as_user(account.id):
    resumed = live.resume(saved_job)
resumed_session = live.SESSIONS.get(saved_job["id"])
check("the same recording is carried on, not a new one",
      (resumed, resumed_session is not None and resumed_session.job is saved_job, saved_job["status"]),
      (True, True, "live"))
check("its clock carries on from where the transcript had got to, not from 0:00",
      resumed_session.samples / 16000, lambda t: t >= recorded_before - 0.1)
check("it records to the end of the stream", wait_until(lambda: resumed_session.finished, 120))
total_recorded = resumed_session.samples / 16000
check("everything recorded before the stop is in, and the stream after it",
      total_recorded, lambda t: t >= recorded_before + AFTER - 1.5)
word_rows = [[word["w"], word["s"], word["e"]] for word in resumed_session.words]
gaps = [round(word_rows[i + 1][1] - word_rows[i][2], 2) for i in range(len(word_rows) - 1)]
check("one transcript on one clock: no gap, no repeat, across the restart too",
      [gap for gap in gaps if abs(gap) > 0.02], [])
check("the sound after the restart is the stream after the restart",
      float(word_rows[-1][0]), lambda p: p >= 100)
misplaced = [word for word in word_rows
             if word[2] <= recorded_before and abs(float(word[0]) - (word[1] + word[2]) / 2) > 0.6]
check("everything from before the restart is from the moment the clock says", misplaced, [])
part_names = sorted(path.name for path in resumed_session.buf.glob("p*.csv")) or ["(emptied)"]
check("the stream was recorded again as a new part of the same recording", part_names,
      lambda names: names == ["(emptied)"] or "p02.csv" in names)
check("it ends as one finished recording", (saved_job["status"], saved_job["stage"]),
      ("done", "Stream ended"))
print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
