"""Marking a stretch of a live recording by hand, and pausing the AI.

A range picked on the timeline becomes a clip carrying the heading typed
there; ranges that are too short or already discarded from the buffer are
refused, long ranges are allowed, and the end is clamped to what has been
recorded. Pausing stops AI checks without stopping the recording, and
resuming restarts the check schedule from the current position. The
published timeline state carries loudness and the kept range. No stream
or real AI is involved.
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-ltl-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import brain, live  # noqa: E402

failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


job_folder = Path(tempfile.mkdtemp(prefix="pc-ltl-job-"))
job = {
    "id": "lt",
    "dir": str(job_folder),
    "ai": {},
    "clips": [],
    "title": "Stream",
    "uploader": "someone",
    "creator": "",
    "options": {},
    "source": {"name": "x live", "url": "https://www.twitch.tv/someone"},
    "status": "live",
}
session = live.Session(job, {"buffer_min": 20, "auto_jump_pct": 100})
session.samples = 600 * live.SR  # ten minutes on the recording clock
session.segments = [("p00_00001.ts", 120.0, 600.0)]  # only from 120s is kept


def refusal_for(start, end):
    """The refusal message for a range, or empty text when it is accepted."""
    try:
        session.clip_range(start, end)
    except ValueError as error:
        return str(error)
    return ""


record("too short is refused", "at least 3" in refusal_for(500, 501))
record("there is no 3 minute limit", refusal_for(300, 560) == "")
record("a part no longer kept is refused", "no longer kept" in refusal_for(30, 60))

session.manual.clear()
session.clip_range(540, 575.5, "  The   best  bit ")
record(
    "a marked part is asked for, with the heading typed",
    session.manual
    == [
        {
            "start": 540.0,
            "end": 575.5,
            "why": "Marked on the timeline",
            "hook": "The best bit",
        }
    ],
    session.manual,
)
session.clip_range(590, 700)
record(
    "its end is never past what was recorded",
    session.manual[-1]["end"] == 600.0,
    session.manual[-1],
)

# Turning the queued ranges into clips: a typed heading wins, otherwise
# the AI's heading is used.
created_clips = []
session._add_clip = created_clips.append
session.t_done = 650
brain.describe = lambda *args, **kwargs: {
    "score": 70,
    "category": "funny",
    "hook": "AI's own",
    "title": "t",
    "description": "",
    "hashtags": [],
    "highlight_words": [],
}
session._manual_step()
record(
    "the marked part becomes a clip with the typed heading",
    created_clips
    and created_clips[0]["hook"] == "The best bit"
    and created_clips[0]["start"] == 540.0
    and created_clips[0]["reason"] == "Marked on the timeline",
    created_clips[:1],
)
record(
    "...one with no heading typed keeps the AI's",
    len(created_clips) == 2 and created_clips[1]["hook"] == "AI's own",
)

session._publish = lambda: None
session.set_ai_paused(True)
record("Pause AI is kept", session.ai_paused)
session.t_done, session.last_check = 900, 100
session.set_ai_paused(False)
record(
    "carrying on starts the AI's schedule again from now",
    not session.ai_paused and session.last_check == 900,
)

# Publishing exposes per-second loudness plus the kept window to the page.
# A bare session cannot finish publishing, so an early stop is tolerated;
# the timeline fields are written before that point.
session.db = [-30.0] * 700
del session._publish
try:
    session._publish()
except Exception as error:  # noqa: BLE001 - incomplete recording, by design
    print("  (publish stopped early:", error, ")")
timeline_state = job.get("live") or {}
record(
    "the page gets the timeline's loudness and what is still kept",
    len(timeline_state.get("tl_db", [])) == 600
    and timeline_state.get("tl_end") == 700
    and timeline_state.get("tl_from") == 120.0
    and timeline_state.get("ai_paused") is False,
    {key: timeline_state.get(key) for key in ("tl_end", "tl_from", "ai_paused")},
)

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
