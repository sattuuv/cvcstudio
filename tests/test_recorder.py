"""The separate recorder process: a live capture survives the main app going away. A genuine ffmpeg
records a locally generated signal through the recorder (no network involved); looking again, the way
a restarted app would, still finds it running, its video segments and audio keep growing, and it can
be stopped cleanly."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-rec-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_RECORDER="1")
sys.path.insert(0, ".")
from studio import capture, config  # noqa: E402

problems = []


def verify(label, actual, expected=True):
    print(("PASS " if actual == expected else "FAIL ") + label
          + ("" if actual == expected else f"   got {actual!r}"))
    if actual != expected:
        problems.append(label)


def eventually(predicate, timeout):
    """Poll until the predicate holds or the deadline passes."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.3)
    return False


recorder = subprocess.Popen(
    [sys.executable, "-m", "studio.recorder"],
    env={**os.environ}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
)
try:
    verify("the recorder starts",
           eventually(lambda: (capture.folder() / "recorder.ready").exists(), 15))

    buffer_dir = config.DATA_DIR / "users" / "u1" / "rec" / "buffer"
    buffer_dir.mkdir(parents=True)

    # Stand-in for a stream: a brief test clip, replayed at natural speed and copied as-is.
    feed = config.DATA_DIR / "src.ts"
    subprocess.run(
        ["ffmpeg", "-v", "error",
         "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
         "-t", "40", "-c:v", "libx264", "-preset", "ultrafast", "-g", "10", "-c:a", "aac",
         str(feed)],
        check=True,
    )
    command = [
        "ffmpeg", "-v", "error", "-re", "-i", str(feed),
        "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", "-f", "segment",
        "-segment_time", "2", "-reset_timestamps", "1", "-segment_format", "mpegts",
        "-segment_list", "p01.csv", "-segment_list_type", "csv", "p01_%05d.ts",
        "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        "-f", "segment", "-segment_time", "2", "-segment_format", "s16le",
        "-segment_format_options", "flush_packets=1", "p01_a%05d.pcm",
    ]

    def audio_bytes():
        return sum(piece.stat().st_size for piece in buffer_dir.glob("p01_a*.pcm"))

    handle = capture.start("job1", command, buffer_dir)
    verify("the recording is running in the recorder",
           eventually(lambda: capture.running("job1") is not None, 15))
    verify("the audio is being written as it comes",
           eventually(lambda: audio_bytes() > 16000 * 2, 15))

    # Simulate the app restarting: rediscover the capture from its files alone.
    rediscovered = capture.running("job1")
    bytes_before = audio_bytes()
    time.sleep(3)
    verify("after the 'restart' it is still found running",
           rediscovered is not None and rediscovered.alive())
    verify("the audio kept growing meanwhile", audio_bytes() > bytes_before + 16000 * 2)
    verify("in short files, not one that grows for ever",
           len(list(buffer_dir.glob("p01_a*.pcm"))) >= 2)
    verify("video pieces are being cut",
           eventually(lambda: len(list(buffer_dir.glob("p01_*.ts"))) >= 2, 15))

    rediscovered.stop()
    verify("stopping it works", eventually(lambda: capture.running("job1") is None, 20))
    verify("its state says it ended",
           capture._read(capture.folder() / "job1.state.json").get("running"), False)

    # Only ffmpeg may be run this way; anything else is turned down.
    capture.start("job2", ["notepad.exe"], buffer_dir)
    verify("anything other than ffmpeg is refused",
           eventually(
               lambda: capture._read(capture.folder() / "job2.state.json").get("note") == "refused", 10))
    capture.forget("job1")
    capture.forget("job2")
    verify("a finished recording's files are tidied", not any(capture.folder().glob("job1*")))

    # Dropping a capture that is still going must halt its ffmpeg and clear its traces.
    third = capture.start("job3", command, buffer_dir)
    verify("a third recording starts",
           eventually(lambda: capture.running("job3") is not None, 15))
    capture.forget("job3")
    verify("forgetting a running recording stops it",
           eventually(lambda: not third.alive() and not any(capture.folder().glob("job3*")), 20))
    verify("the app knows the recorder is up", capture.recorder_up())
finally:
    recorder.terminate()
    try:
        recorder.wait(15)
    except subprocess.TimeoutExpired:
        recorder.kill()

print("ALL PASSED" if not problems else f"{len(problems)} FAILED")
sys.exit(1 if problems else 0)
