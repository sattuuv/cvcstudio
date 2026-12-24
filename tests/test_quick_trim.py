"""Re-trimming a clip inside the margin already drawn around it.

A clip is first drawn with extra seconds on both sides, where its
captions are known. Moving its start or end within that margin should
only cut the existing drawing, never draw again. Reaching past the
margin, or changing something visible such as the heading, must draw it
afresh. This runs real ffmpeg on a synthetic video; no AI is called.
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-trim-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import jobs, media, render, templates  # noqa: E402

failures = []


def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(label)


job_dir = Path(tempfile.mkdtemp(prefix="pc-trim-job-"))
(job_dir / "clips").mkdir()

source_video = job_dir / "source.mp4"
subprocess.run(
    [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440",
        "-t", "60", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
        str(source_video),
    ],
    check=True,
)

# A minute of evenly spaced made-up words for the captions.
spoken_words = [
    {"w": word, "s": 2.0 + index * 0.5, "e": 2.4 + index * 0.5}
    for index, word in enumerate(("this is a made up line of words " * 12).split())
]

chosen_look = templates.pick(None)[1]
clip = {
    "id": "clip01",
    "start": 20.0,
    "end": 32.0,
    "hook": "A made up heading",
    "title": "t",
    "description": "",
    "hashtags": [],
    "score": 80,
    "status": "queued",
    "look": chosen_look,
    "layout": chosen_look["layout"],
    "template": "b-bounce",
    "heard": {
        "a": 10.0,
        "b": 50.0,
        "words": [word for word in spoken_words if 10 <= word["s"] < 50],
        "lang": "en",
    },
}
job = {
    "id": "j1",
    "dir": str(job_dir),
    "creator": None,
    "duration": 60.0,
    "width": 640,
    "height": 360,
    "source_path": str(source_video),
    "source": {"type": "upload", "path": str(source_video)},
    "options": {"quality": 720},
    "clips": [clip],
}

# Nothing in this test should persist the job, listen, or write a log.
jobs.save = lambda job_record: None
jobs.can_listen = lambda: False
jobs.creators.log = lambda *args, **kwargs: None


def clip_duration():
    return media.probe(job_dir / "clips" / "clip01.mp4")["duration"]


jobs.render_one(job, clip, spoken_words)
wide_drawing = clip.get("full") or {}
verify(
    "a clip is made",
    clip["status"] == "done" and (job_dir / "clips" / "clip01.mp4").is_file(),
    clip.get("error"),
)
verify(
    "...cut from a drawing 10 s wider each side",
    (wide_drawing.get("a"), wide_drawing.get("b")) == (10.0, 42.0)
    and (job_dir / "clips" / wide_drawing.get("file", "x")).is_file(),
    wide_drawing,
)
verify("...and the clip itself is just its own length", abs(clip_duration() - 12.0) < 0.3)

# Count every fresh drawing from here on; plain cuts must not add to it.
drawings = []
real_render_clip = render.render_clip


def counting_render_clip(*args, **kwargs):
    drawings.append(1)
    return real_render_clip(*args, **kwargs)


render.render_clip = counting_render_clip

clip.update(start=14.0, end=38.0, status="queued")
started_at = time.time()
jobs.render_one(job, clip, spoken_words)
verify(
    "a longer clip inside those seconds is only cut: nothing drawn again",
    clip["status"] == "done" and not drawings and clip["version"] == 2,
)
verify("...and it is the new length", abs(clip_duration() - 24.0) < 0.3)

clip.update(start=22.0, end=27.0, status="queued")
jobs.render_one(job, clip, spoken_words)
verify("a shorter one too", not drawings and abs(clip_duration() - 5.0) < 0.3)

clip.update(start=5.0, end=27.0, status="queued")
jobs.render_one(job, clip, spoken_words)
verify("going past those seconds draws it again", bool(drawings) and clip["status"] == "done")

drawings.clear()
clip.update(hook="Another heading", status="queued")
jobs.render_one(job, clip, spoken_words)
verify("a new heading draws it again", bool(drawings) and clip["status"] == "done")
verify(
    "...and a clip that starts before its known captions gets no wider drawing, the old one removed",
    not clip.get("full") and not (job_dir / "clips" / "clip01-full.mp4").exists(),
)

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
