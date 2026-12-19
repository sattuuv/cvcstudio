"""Re-trimming a clip inside the seconds drawn around it is only a cut: the clip is drawn once with some seconds
either side (where its captions are known), and a new start or end inside them is cut out of that drawing, with
nothing drawn again. Anything else that changes the drawing (its heading, its look) draws it again. Real ffmpeg on
a made-up video; no AI is called."""
import json, os, subprocess, sys, tempfile, time
from pathlib import Path
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-trim-"); os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import jobs, media, render, templates   # noqa: E402
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


root = Path(tempfile.mkdtemp(prefix="pc-trim-job-")); (root / "clips").mkdir()
src = root / "source.mp4"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i",
                "sine=frequency=440", "-t", "60", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(src)], check=True)
said = [{"w": w, "s": 2.0 + i * 0.5, "e": 2.4 + i * 0.5} for i, w in enumerate(("this is a made up line of words " * 12).split())]
job = {"id": "j1", "dir": str(root), "creator": None, "duration": 60.0, "width": 640, "height": 360, "source_path": str(src),
       "source": {"type": "upload", "path": str(src)}, "options": {"quality": 720}, "clips": []}
look = templates.pick(None)[1]
clip = {"id": "clip01", "start": 20.0, "end": 32.0, "hook": "A made up heading", "title": "t", "description": "", "hashtags": [],
        "score": 80, "status": "queued", "look": look, "layout": look["layout"], "template": "b-bounce",
        "heard": {"a": 10.0, "b": 50.0, "words": [w for w in said if 10 <= w["s"] < 50], "lang": "en"}}
job["clips"].append(clip)
jobs.save = lambda j: None
jobs.can_listen = lambda: False
jobs.creators.log = lambda *a, **k: None

jobs.render_one(job, clip, said)
full = clip.get("full") or {}
check("a clip is made", clip["status"] == "done" and (root / "clips" / "clip01.mp4").is_file(), clip.get("error"))
check("...cut from a drawing 10 s wider each side", (full.get("a"), full.get("b")) == (10.0, 42.0) and (root / "clips" / full.get("file", "x")).is_file(), full)
check("...and the clip itself is just its own length", abs(media.probe(root / "clips" / "clip01.mp4")["duration"] - 12.0) < 0.3)

drew = []
real = render.render_clip
render.render_clip = lambda *a, **k: drew.append(1) or real(*a, **k)
clip.update(start=14.0, end=38.0, status="queued")
t = time.time(); jobs.render_one(job, clip, said)
check("a longer clip inside those seconds is only cut: nothing drawn again", clip["status"] == "done" and not drew and clip["version"] == 2)
check("...and it is the new length", abs(media.probe(root / "clips" / "clip01.mp4")["duration"] - 24.0) < 0.3)
clip.update(start=22.0, end=27.0, status="queued"); jobs.render_one(job, clip, said)
check("a shorter one too", not drew and abs(media.probe(root / "clips" / "clip01.mp4")["duration"] - 5.0) < 0.3)
clip.update(start=5.0, end=27.0, status="queued"); jobs.render_one(job, clip, said)
check("going past those seconds draws it again", drew and clip["status"] == "done")
drew.clear()
clip.update(hook="Another heading", status="queued"); jobs.render_one(job, clip, said)
check("a new heading draws it again", drew and clip["status"] == "done")
check("...and a clip that starts before its known captions gets no wider drawing, the old one removed",
      not clip.get("full") and not (root / "clips" / "clip01-full.mp4").exists())

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
