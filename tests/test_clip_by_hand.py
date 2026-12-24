"""Cutting a clip by hand: marking a stretch of a finished video on its timeline produces a clip just
like an AI-picked one. Marks that are too brief, too long, or on a video still being made are turned
away, and a vanished upload can still be cut inside the stretch an earlier clip kept. Timeline
thumbnails are generated a single time. Uses real ffmpeg on a synthetic video; the AI is stubbed."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-hand-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import brain, jobs  # noqa: E402

problems = []


def verify(label, condition, extra=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {extra}" if extra and not condition else ""))
    if not condition:
        problems.append(label)


job_dir = Path(tempfile.mkdtemp(prefix="pc-hand-job-"))
(job_dir / "clips").mkdir()
source_file = job_dir / "source.mp4"
subprocess.run(
    ["ffmpeg", "-y", "-v", "error",
     "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
     "-f", "lavfi", "-i", "sine=frequency=440",
     "-t", "60", "-g", "30", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
     str(source_file)],
    check=True,
)
# A minute of made-up speech, one word every half second starting at two seconds.
transcript = [
    {"w": word, "s": 2.0 + index * 0.5, "e": 2.4 + index * 0.5}
    for index, word in enumerate(("here is a line said out loud " * 14).split())
]
(job_dir / "words.json").write_text(json.dumps(transcript), encoding="utf-8")

video = {
    "id": "h1", "dir": str(job_dir), "creator": None, "duration": 60.0, "status": "done",
    "title": "Video", "uploader": "x", "source_path": str(source_file),
    "source": {"type": "upload", "path": str(source_file)},
    "options": {"style": "bold"}, "clips": [],
}
jobs._jobs["h1"] = video

save_calls, queue_calls = [], []
jobs.save = lambda job: save_calls.append(1)
jobs._q.put = lambda item, **kwargs: queue_calls.append(item)
brain.describe = lambda *args, **kwargs: {
    "title": "From the AI", "hook": "AI heading", "description": "d",
    "hashtags": ["x"], "category": "funny",
}


def refusal(start, end, **kwargs):
    """The error message from a rejected mark, or empty text if it was accepted."""
    try:
        jobs.add_range("h1", start, end, **kwargs)
    except ValueError as error:
        return str(error)
    return ""


def find_clip(clip_id):
    return next(entry for entry in video["clips"] if entry["id"] == clip_id)


verify("too short is refused", "at least 3" in refusal(10, 11))
video["duration"] = 20000.0
verify("too long is refused", "3 hours" in refusal(0, 12000))
video["duration"] = 60.0
verify("bad times are refused", "valid" in refusal("x", 5))

# Ends given back-to-front are sorted out, and the typed heading is tidied.
first_id = jobs.add_range("h1", 30, 12.5, hook="  My  own heading ")
first = find_clip(first_id)
verify("a marked part becomes a clip, its ends in order",
       (first["start"], first["end"], first["hand"], first["status"]) == (12.5, 30.0, True, "queued"), first)
verify("...with the heading typed", first["hook"] == "My own heading")
verify("...and is put in line to be made", queue_calls[-1] == ("clip", "h1", first_id))
time.sleep(0.3)
verify("...the AI writes its title, not over the typed heading",
       first["title"] == "From the AI" and first["hook"] == "My own heading")

second_id = jobs.add_range("h1", 40, 70)
second = find_clip(second_id)
verify("an end past the video stops at its end, and a new id is used",
       second["end"] == 60.0 and second_id != first_id, (second_id, second["end"]))

video["status"] = "running"
verify("a video not ready yet is refused", "Wait until" in refusal(1, 10))
video["status"] = "done"

board = jobs.storyboard(video)
verify("the timeline's pictures are made from the video",
       board.get("n", 0) >= 1 and (job_dir / "sb" / "0.jpg").is_file(), board)
verify("...once", jobs.storyboard(video) is video["sb"])

# Remove the upload: only marks covered by a kept stretch can still be rendered.
kept_piece = job_dir / "piece.mp4"
kept_piece.write_bytes(b"x")
video["clips"].append({
    "id": "clip09", "start": 20, "end": 28, "status": "done",
    "src": str(kept_piece), "src_offset": 18.0, "src_end": 30.0,
})
source_file.replace(Path(tempfile.mkdtemp(prefix="pc-hand-gone-")) / "source.mp4")
for entry in video["clips"]:
    if entry.get("status") == "queued":
        entry["status"] = "done"
verify("the video gone: a mark outside what's kept is refused", "no longer here" in refusal(40, 50))
third_id = jobs.add_range("h1", 19, 29)
third = find_clip(third_id)
verify("...one inside a clip's kept stretch is made from it",
       third.get("src") == str(kept_piece) and third["src_offset"] == 18.0, third)

print("\nALL PASS" if not problems else f"\n{len(problems)} FAILED: {problems}")
sys.exit(1 if problems else 0)
