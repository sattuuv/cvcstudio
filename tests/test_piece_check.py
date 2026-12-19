"""A long video's clip stretch that comes back as a scrap (a 2-second stub of a live recording) is never cut into a
clip; a stretch that came whole is used as before."""
import os, sys, tempfile
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-piece-"); os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from pathlib import Path   # noqa: E402
import numpy as np   # noqa: E402
from studio import jobs, media   # noqa: E402
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


got_len = {"v": 2.0}
media.download_section = lambda url, out_dir, stem, a, b, q, exact=False: (
    Path(out_dir).mkdir(parents=True, exist_ok=True), (Path(out_dir) / f"{stem}.mp4").write_bytes(b"v" * 1000),
    Path(out_dir) / f"{stem}.mp4")[2]
media.extract_audio = lambda src, wav: Path(wav).write_bytes(b"")
media.load_audio = lambda wav: np.zeros(10, dtype=np.int16)
media.probe = lambda p: {"duration": got_len["v"], "width": 1920, "height": 1080}
media.find_offset = lambda full, part, want, search=20.0: want


def job_with_clip():
    d = Path(tempfile.mkdtemp())
    clip = {"id": "clip01", "start": 1026.84, "end": 1070.0, "status": "queued"}
    return {"dir": str(d), "options": {"quality": 1080}, "duration": 4502.0,
            "source": {"type": "url", "url": "https://youtube.com/live/stub"}, "clips": [clip]}, clip, d


job, clip, d = job_with_clip()
jobs._fetch_piece_once(job, clip, np.zeros(10, dtype=np.int16))
check("a 2-second scrap: the clip fails to fetch (and is tried again), its times untouched",
      clip["status"] == "error" and (clip["start"], clip["end"]) == (1026.84, 1070.0) and "src" not in clip, clip)
check("...and the scrap is not left in the job", not list((d / "clips").glob("clip01.src*")))

got_len["v"] = 80.0
job, clip, d = job_with_clip()
jobs._fetch_piece_once(job, clip, np.zeros(10, dtype=np.int16))
check("a whole stretch: used as before", clip.get("src") and clip["start"] == 1026.84 and clip["end"] == 1070.0, clip)

print(f"\n{len(fails)} FAILED: {fails}" if fails else "\nall passed")
sys.exit(1 if fails else 0)
