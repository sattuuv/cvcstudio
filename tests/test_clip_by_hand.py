"""Clip it yourself: a part of a finished video marked by hand on its timeline becomes a clip, made like the AI's;
marks too short, too long or on a video not ready are refused; an uploaded video that is gone can still be clipped
inside a clip's kept stretch. The timeline's pictures are made once from the video. Real ffmpeg on a made-up video;
no AI is called."""
import json, os, subprocess, sys, tempfile
from pathlib import Path
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-hand-"); os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import brain, jobs   # noqa: E402
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


root = Path(tempfile.mkdtemp(prefix="pc-hand-job-")); (root / "clips").mkdir()
src = root / "source.mp4"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i",
                "sine=frequency=440", "-t", "60", "-g", "30", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(src)], check=True)
said = [{"w": w, "s": 2.0 + i * 0.5, "e": 2.4 + i * 0.5} for i, w in enumerate(("here is a line said out loud " * 14).split())]
(root / "words.json").write_text(json.dumps(said), encoding="utf-8")
job = {"id": "h1", "dir": str(root), "creator": None, "duration": 60.0, "status": "done", "title": "Video", "uploader": "x",
       "source_path": str(src), "source": {"type": "upload", "path": str(src)}, "options": {"style": "bold"}, "clips": []}
jobs._jobs["h1"] = job
saved, queued = [], []
jobs.save = lambda j: saved.append(1)
jobs._q.put = lambda item, **k: queued.append(item)
brain.describe = lambda *a, **k: {"title": "From the AI", "hook": "AI heading", "description": "d", "hashtags": ["x"], "category": "funny"}


def refused(a, b, **kw):
    try:
        jobs.add_range("h1", a, b, **kw)
        return ""
    except ValueError as e:
        return str(e)


check("too short is refused", "at least 3" in refused(10, 11))
job["duration"] = 20000.0
check("too long is refused", "3 hours" in refused(0, 12000))
job["duration"] = 60.0
check("bad times are refused", "valid" in refused("x", 5))
cid = jobs.add_range("h1", 30, 12.5, hook="  My  own heading ")
c = next(c for c in job["clips"] if c["id"] == cid)
check("a marked part becomes a clip, its ends in order", (c["start"], c["end"], c["hand"], c["status"]) == (12.5, 30.0, True, "queued"), c)
check("...with the heading typed", c["hook"] == "My own heading")
check("...and is put in line to be made", queued[-1] == ("clip", "h1", cid))
import time; time.sleep(0.3)
check("...the AI writes its title, not over the typed heading", c["title"] == "From the AI" and c["hook"] == "My own heading")
cid2 = jobs.add_range("h1", 40, 70)
c2 = next(c for c in job["clips"] if c["id"] == cid2)
check("an end past the video stops at its end, and a new id is used", c2["end"] == 60.0 and cid2 != cid, (cid2, c2["end"]))

job["status"] = "running"
check("a video not ready yet is refused", "Wait until" in refused(1, 10))
job["status"] = "done"

sb = jobs.storyboard(job)
check("the timeline's pictures are made from the video", sb.get("n", 0) >= 1 and (root / "sb" / "0.jpg").is_file(), sb)
check("...once", jobs.storyboard(job) is job["sb"])

# the uploaded video is gone: only marks inside a clip's kept stretch can be made
kept = root / "piece.mp4"; kept.write_bytes(b"x")
job["clips"].append({"id": "clip09", "start": 20, "end": 28, "status": "done", "src": str(kept), "src_offset": 18.0, "src_end": 30.0})
src.replace(Path(tempfile.mkdtemp(prefix="pc-hand-gone-")) / "source.mp4")   # no longer in its folder
for c_ in job["clips"]:
    if c_.get("status") == "queued":
        c_["status"] = "done"
check("the video gone: a mark outside what's kept is refused", "no longer here" in refused(40, 50))
cid3 = jobs.add_range("h1", 19, 29)
c3 = next(c for c in job["clips"] if c["id"] == cid3)
check("...one inside a clip's kept stretch is made from it", c3.get("src") == str(kept) and c3["src_offset"] == 18.0, c3)

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
