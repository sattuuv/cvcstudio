"""Live recordings surviving a jumping stream clock and unreadable sound.

When Twitch's opening ad makes timestamps leap, the affected buffer piece
is measured from its actual frames so the recording clock stays honest,
and segment cutting follows the wall clock. Separately, if the audio
cannot be transcribed the job card explains why while recording continues;
if that persists, the recording stops with the reason and the owner is
notified. A server with no speech model refuses to start at all.
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-liverec-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_VERIFY_EMAIL="0")
sys.path.insert(0, ".")

from studio import alerts, auth, creators, ctx, db, jobs, live, transcribe  # noqa: E402

db.init()
failures = []


def record(label, actual, expected=True):
    """Compare directly, or through a predicate when expected is callable."""
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


# A two-second buffer piece whose listed timestamps will later pretend the
# stream clock jumped by hours.
recording_folder = Path(os.environ["CLIPVAULT_STUDIO_DATA"]) / "rec"
(recording_folder / "buffer").mkdir(parents=True)
jump_piece = recording_folder / "buffer" / "jump.ts"
subprocess.run(
    [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
        "-t", "2",
        "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p",
        "-f", "mpegts", str(jump_piece),
    ],
    check=True,
)
record(
    "a piece's real length is read from its frames",
    abs(live.piece_seconds(jump_piece) - 2.0) < 0.1,
)
record(
    "a file that isn't video has no length",
    live.piece_seconds(recording_folder / "buffer" / "nothing.ts"),
    -1.0,
)
record(
    "pieces are cut by the wall clock, so a jump in the stream's clock can't stop the cutting",
    '"-segment_atclocktime", "1"' in Path("studio/live.py").read_text(encoding="utf-8"),
)

# Capture saves and notifications instead of performing them.
saved_stages = []
notifications = []
jobs.save = lambda entry: saved_stages.append(entry.get("stage"))
alerts.notify = lambda message: notifications.append(message)

job = {
    "id": "j1",
    "dir": str(recording_folder),
    "ai": {},
    "clips": [],
    "source": {"name": "Tfue live", "url": "https://www.twitch.tv/tfue"},
    "status": "live",
    "stage": "Recording",
}
session = live.Session(job, {"buffer_min": 20})

record(
    "an ordinary piece keeps the length ffmpeg listed",
    session._piece_len("p01_00001.ts", "6.067000", "12.067333"),
    lambda value: abs(value - 6.0) < 0.01,
)
record(
    "the piece the clock jumped in is measured instead (listed as 0.02 s)",
    abs(session._piece_len("jump.ts", "32357.233", "32357.253") - 2.0) < 0.1,
)
record(
    "...and one listed as hours long too, from what was measured before",
    abs(session._piece_len("jump.ts", "30.3", "32400.0") - 2.0) < 0.1,
)
record("the measured length is kept with the recording", list(session.fixed), ["jump.ts"])
session._save_state()
record(
    "...and saved, so a restart reads the same clock",
    list(job["live_state"]["fixed"]),
    ["jump.ts"],
)
record(
    "the short tail of the ad stays short",
    session._piece_len("gone_tail.ts", "30.067000", "30.334333"),
    lambda value: abs(value - 0.267) < 0.01,
)
record(
    "a jumped piece that is gone counts as one piece",
    session._piece_len("gone.ts", "100.0", "50000.0"),
    6.0,
)

# Unreadable sound: the card explains, the clock keeps counting, and a
# recovery restores the plain recording stage.
session.samples = 16000 * 42
session._trouble(FileNotFoundError("No speech model files in D:/nowhere"))
record(
    "the card says what is wrong, and keeps counting",
    (job["stage"], job["live"]["elapsed"], job["status"]),
    ("Recording, but clips are held up: the speech model is missing on this server", 42, "live"),
)
session._trouble(None)
record(
    "when it works again the card goes back to Recording",
    (job["stage"], session.trouble_since),
    ("Recording", None),
)
session._trouble(RuntimeError("decoder blew up"))
record(
    "any other failure is named in plain words",
    job["stage"],
    "Recording, but clips are held up: the sound of the stream could not be read",
)

# Trouble that outlasts the grace period ends the recording with a reason.
session.trouble_since = time.time() - live.Session.TROUBLE_STOP - 5
session._trouble(RuntimeError("decoder blew up"))
record(
    "if it stays broken the recording ends with the reason",
    (job["status"], job["stage"], session.user_stopped),
    ("done", "Stopped: the sound of the stream could not be read", True),
)
record(
    "...and the person is told",
    len(notifications) == 1
    and "Tfue live" in notifications[0]
    and "stopped" in notifications[0],
)

# Starting is refused outright when transcription could never run here.
user, _ = auth._create("rec@example.com", "rec", password_hash="x")
transcribe.model_ready, transcribe.REMOTE = (lambda: False), ""
with ctx.as_user(user.id):
    creator = creators.create({"name": "Tfue", "channel": "https://www.twitch.tv/tfue"})
    try:
        live.start_session(creator)
        outcome = "started"
    except ValueError as error:
        outcome = str(error)
record(
    "a server without its speech model refuses to start a recording, and says why",
    "speech model is missing" in outcome,
)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
