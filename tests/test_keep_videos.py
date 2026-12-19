"""Full videos deleted after a set time (Settings, Storage): off unless the owner picks a time; then a finished
video's full file is deleted once its time is up, keeping each clip's own stretch so it can still be re-trimmed.
A video with no clips, or still being made, is left alone. Real ffmpeg on a made-up video; no AI is called."""
import json, os, subprocess, sys, tempfile, time
from pathlib import Path
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-keep-"); os.environ["DATABASE_URL"] = ""
os.environ.pop("CLIPVAULT_STUDIO_TIDY", None)
sys.path.insert(0, ".")
from studio import jobs   # noqa: E402
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


def video(name, clips):
    root = Path(tempfile.mkdtemp(prefix="pc-keep-job-")); (root / "clips").mkdir()
    src = root / "source.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30", "-f", "lavfi", "-i",
                    "sine=frequency=440:beep_factor=4", "-t", "40", "-g", "30", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    job = {"id": name, "user": "local", "dir": str(root), "duration": 40.0, "status": "done", "kind": "video",
           "source_path": str(src), "source": {"type": "upload", "path": str(src)}, "created": time.time() - 3 * 86400,
           "took": 60, "done_at": time.time() - 2 * 86400, "clips": clips}
    jobs._jobs[name] = job
    return job, src


jobs.save = lambda j: None
check("nothing is deleted by default", jobs.keep_hours() == 0)
a, a_src = video("k1", [{"id": "c1", "status": "done", "start": 10.0, "end": 20.0}])
check("...so a video shows no countdown", jobs.gone_at(a) is None and jobs.kept(a)["until"] is None)
check("...and the timed pass leaves it", jobs.expire_videos() == 0 and a_src.exists())

try:
    jobs.set_keep_hours(5)
    check("a time that isn't one of the choices is refused", False)
except ValueError:
    check("a time that isn't one of the choices is refused", True)
check("a time is saved", jobs.set_keep_hours(72) == 72 and jobs.keep_hours() == 72)
check("...and read back from the data folder", json.loads((Path(os.environ["CLIPVAULT_STUDIO_DATA"]) / "keep.json").read_text())["hours"] == 72)
g = jobs.gone_at(a)
check("a video's countdown starts when its clips were made", g and abs(g - (a["done_at"] + 72 * 3600)) < 1, g)
check("...and the timeline is told when", jobs.kept(a)["until"] == round(g))

b, b_src = video("k2", [])
c, c_src = video("k3", [{"id": "c3", "status": "rendering", "start": 5.0, "end": 12.0}])
d, d_src = video("k4", [{"id": "c4", "status": "done", "start": 5.0, "end": 12.0}])
d["done_at"] = time.time() - 4 * 86400
c["done_at"] = time.time() - 4 * 86400
check("a video with no clips has no countdown", jobs.gone_at(b) is None)
n = jobs.expire_videos()
check("only the video whose time is up is deleted", n == 1 and not d_src.exists() and a_src.exists() and c_src.exists(), n)
clip = d["clips"][0]
check("...keeping its clip's own stretch, to re-trim", clip.get("src") and Path(clip["src"]).is_file(), clip)
check("...and it has no countdown any more", jobs.gone_at(d) is None and jobs.kept(d)["here"] is False)

check("Delete it now works with automatic tidying off", jobs.slim(a, force=True) > 0 and not a_src.exists())
check("...but nothing is deleted without being asked", jobs.slim(c) == 0 and c_src.exists())
jobs.set_keep_hours(0)
check("Keep them turns it off again", jobs.keep_hours() == 0 and jobs.gone_at(c) is None)

print("ALL PASS" if not fails else f"FAILED: {', '.join(fails)}")
sys.exit(1 if fails else 0)
