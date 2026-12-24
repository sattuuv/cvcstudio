"""Live recording with no recorder service behind it.

The encoder then runs as the application's own child process. A stream
that drops and returns must stay a single recording on a single clock,
transcribed audio must be deleted as it is consumed, and the recording
must wrap itself up when the stream finally ends.

The fake stream is a tone whose pitch rises 10 Hz per second, split into
two files either side of the drop. The stand-in speech model reports which
second each piece of audio came from, mirroring test_recorder_restart.py.
"""

import os
import subprocess
import sys
import tempfile
import threading
import time

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-reclocal-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_RECORDER="0",
                  CLIPVAULT_STUDIO_VERIFY_EMAIL="0")
sys.path.insert(0, ".")

import numpy as np  # noqa: E402
from studio import alerts, auth, capture, config, creators, ctx, db, jobs, live, transcribe  # noqa: E402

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


BEFORE_DROP = 14
AFTER_DROP = 14
stream_parts = []
for index, (offset, length) in enumerate(((0, BEFORE_DROP), (BEFORE_DROP, AFTER_DROP))):
    part_file = config.DATA_DIR / f"stream{index}.ts"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
         "-f", "lavfi",
         "-i", f"aevalsrc=0.5*sin(2*PI*(300*(t+{offset})+5*(t+{offset})*(t+{offset}))):s=44100",
         "-t", str(length), "-c:v", "libx264", "-preset", "ultrafast", "-g", "10",
         "-c:a", "aac", str(part_file)],
        check=True)
    stream_parts.append(part_file)


def pretend_hearing(audio, on_progress=None, lang=None):
    samples = np.asarray(audio)
    duration = len(samples) / 16000
    if duration < 0.3:
        return []
    negative = samples < 0
    pitch = int(np.count_nonzero(negative[1:] != negative[:-1])) / (2 * duration)
    return [{"w": f"{(pitch - 300) / 10:.2f}", "s": 0.0, "e": round(duration, 2)}]


resolve_attempts = []


def pretend_resolve(url, height=720):
    resolve_attempts.append(time.time())
    if len(resolve_attempts) > len(stream_parts):
        raise live.NotLive("This channel is not live right now.")
    part = stream_parts[len(resolve_attempts) - 1]
    return {"urls": [str(part)], "title": "Test stream", "uploader": "Tester"}


genuine_start = capture.start
capture_kinds = []
peak_audio_files = [0]


def start_without_reconnect(job_id, command, cwd):
    # Local files need no reconnect handling, and must be read in real time.
    trimmed = list(command)
    for option in ("-reconnect", "-reconnect_streamed", "-reconnect_delay_max"):
        position = trimmed.index(option)
        del trimmed[position:position + 2]
    capture_handle = genuine_start(job_id, trimmed[:3] + ["-re"] + trimmed[3:], cwd)
    capture_kinds.append(type(capture_handle).__name__)
    return capture_handle


transcribe.transcribe = pretend_hearing
transcribe.model_ready = lambda: True
capture.start = start_without_reconnect
live.resolve = pretend_resolve
live.Session._ai_check = lambda self, window=None, why=None: None
alerts.notify = lambda *args, **kwargs: None
threading.Thread(target=jobs._live_worker, daemon=True).start()

owner, _ = auth._create("local@example.com", "local", password_hash="x")
with ctx.as_user(owner.id):
    creator = creators.create({"name": "Tester", "channel": "https://kick.com/teststream"})
    job = live.start_session(creator, "https://kick.com/teststream")
session = live.SESSIONS[job["id"]]
check("the recording is its own", type(session).__name__, "Session")


def track_buffer_peak():
    while not session.finished:
        peak_audio_files[0] = max(peak_audio_files[0],
                                  len(list(session.buf.glob("p*_a*.pcm"))))
        time.sleep(0.5)


threading.Thread(target=track_buffer_peak, daemon=True).start()
check("the recording wraps up by itself when the stream ends",
      wait_until(lambda: session.finished, 120))

transcript = [[word["w"], word["s"], word["e"]] for word in session.words]
check("ffmpeg ran as the app's own child, once before the drop and once after",
      capture_kinds, ["Local", "Local"])
check("the stream was asked for again after it dropped, then found to be over",
      len(resolve_attempts), 3)
check("both halves were recorded, on one clock", session.samples / 16000,
      lambda total: abs(total - (BEFORE_DROP + AFTER_DROP)) < 1.5)

seams = [round(transcript[i + 1][1] - transcript[i][2], 2)
         for i in range(len(transcript) - 1)]
check("the transcript has no gap and no repeat, across the drop too",
      [seam for seam in seams if abs(seam) > 0.02], [])

drift = [round(float(word) - (start + end) / 2, 2) for word, start, end in transcript]
check("every piece of sound is from the moment the clock says",
      [offset for offset in drift if abs(offset) > 0.6], [])

check("all of it was transcribed", (transcript[-1][2] if transcript else 0),
      lambda end: abs(end - session.samples / 16000) < 0.1)
check("loudness is one value a second", len(session.db),
      lambda count: abs(count - session.samples / 16000) < 2)
check("transcribed sound was deleted as it went (never more than a few files)",
      peak_audio_files[0], lambda count: 1 <= count <= 4)
check("it ended as a finished recording",
      (job["status"], job["stage"]), ("done", "Stream ended"))
check("the buffer is emptied at the end",
      wait_until(lambda: not session.buf.exists() or not any(session.buf.glob("*")), 15))

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
