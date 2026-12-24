"""Automatic expiry of full-length source videos.

With no retention period chosen, nothing is removed. Once the owner picks
one of the allowed periods, a finished video whose clips are ready loses
its full source file after that period, while each clip keeps a saved copy
of its own range for later re-trimming. Videos without clips, or whose
clips are still rendering, are left alone. Uses real ffmpeg media and no AI.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-keep-")
os.environ["DATABASE_URL"] = ""
os.environ.pop("CLIPVAULT_STUDIO_TIDY", None)
sys.path.insert(0, ".")

from studio import jobs  # noqa: E402

failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


def make_finished_video(job_id, clips):
    """Create a 40-second synthetic source and register it as a done job."""
    folder = Path(tempfile.mkdtemp(prefix="pc-keep-job-"))
    (folder / "clips").mkdir()
    source = folder / "source.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=440:beep_factor=4",
            "-t", "40", "-g", "30",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-c:a", "aac", str(source),
        ],
        check=True,
    )
    entry = {
        "id": job_id,
        "user": "local",
        "dir": str(folder),
        "duration": 40.0,
        "status": "done",
        "kind": "video",
        "source_path": str(source),
        "source": {"type": "upload", "path": str(source)},
        "created": time.time() - 3 * 86400,
        "took": 60,
        "done_at": time.time() - 2 * 86400,
        "clips": clips,
    }
    jobs._jobs[job_id] = entry
    return entry, source


jobs.save = lambda entry: None

# Default state: retention is off, so there is no deadline and no deletion.
record("nothing is deleted by default", jobs.keep_hours() == 0)
kept_job, kept_source = make_finished_video(
    "k1", [{"id": "c1", "status": "done", "start": 10.0, "end": 20.0}]
)
record(
    "...so a video shows no countdown",
    jobs.gone_at(kept_job) is None and jobs.kept(kept_job)["until"] is None,
)
record(
    "...and the timed pass leaves it",
    jobs.expire_videos() == 0 and kept_source.exists(),
)

# Only the offered retention periods may be stored.
try:
    jobs.set_keep_hours(5)
except ValueError:
    record("a time that isn't one of the choices is refused", True)
else:
    record("a time that isn't one of the choices is refused", False)

record("a time is saved", jobs.set_keep_hours(72) == 72 and jobs.keep_hours() == 72)
stored = json.loads(
    (Path(os.environ["CLIPVAULT_STUDIO_DATA"]) / "keep.json").read_text()
)
record("...and read back from the data folder", stored["hours"] == 72)

deadline = jobs.gone_at(kept_job)
record(
    "a video's countdown starts when its clips were made",
    deadline and abs(deadline - (kept_job["done_at"] + 72 * 3600)) < 1,
    deadline,
)
record("...and the timeline is told when", jobs.kept(kept_job)["until"] == round(deadline))

# Three more videos: no clips, a clip still rendering, and one past expiry.
no_clips_job, _no_clips_source = make_finished_video("k2", [])
rendering_job, rendering_source = make_finished_video(
    "k3", [{"id": "c3", "status": "rendering", "start": 5.0, "end": 12.0}]
)
expired_job, expired_source = make_finished_video(
    "k4", [{"id": "c4", "status": "done", "start": 5.0, "end": 12.0}]
)
expired_job["done_at"] = time.time() - 4 * 86400
rendering_job["done_at"] = time.time() - 4 * 86400

record("a video with no clips has no countdown", jobs.gone_at(no_clips_job) is None)
removed = jobs.expire_videos()
record(
    "only the video whose time is up is deleted",
    removed == 1
    and not expired_source.exists()
    and kept_source.exists()
    and rendering_source.exists(),
    removed,
)
expired_clip = expired_job["clips"][0]
record(
    "...keeping its clip's own stretch, to re-trim",
    expired_clip.get("src") and Path(expired_clip["src"]).is_file(),
    expired_clip,
)
record(
    "...and it has no countdown any more",
    jobs.gone_at(expired_job) is None and jobs.kept(expired_job)["here"] is False,
)

# Manual slimming works even without a retention period; an unforced call
# must not remove anything.
record(
    "Delete it now works with automatic tidying off",
    jobs.slim(kept_job, force=True) > 0 and not kept_source.exists(),
)
record(
    "...but nothing is deleted without being asked",
    jobs.slim(rendering_job) == 0 and rendering_source.exists(),
)
jobs.set_keep_hours(0)
record(
    "Keep them turns it off again",
    jobs.keep_hours() == 0 and jobs.gone_at(rendering_job) is None,
)

print("ALL PASS" if not failures else f"FAILED: {', '.join(failures)}")
sys.exit(1 if failures else 0)
