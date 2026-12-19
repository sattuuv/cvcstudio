"""Clips ready sooner: when processors stand idle, a clip is drawn in pieces at once and joined. The joined clip is
the same as one drawn in one go: as long, the same number of frames, the same picture at the joins, captions and
heading on the clip's own clock. A failed piece falls back to one go. Real ffmpeg on a made-up video; no AI."""
import os, subprocess, sys, tempfile
from pathlib import Path
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-pieces-"); os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import media, render, templates   # noqa: E402
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


src = Path(tempfile.mkdtemp(prefix="pc-pieces-src-")) / "s.mp4"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i",
                "sine=frequency=440", "-t", "16", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(src)], check=True)
words = [{"w": w, "s": 1.0 + i * 0.4, "e": 1.3 + i * 0.4} for i, w in enumerate(("no way he actually did that " * 4).split())]
look = templates.pick(None)[1]
clip = {"start": 2.0, "end": 14.0, "hook": "A heading for this test 😂", "look": look, "captions": True}
out = Path(tempfile.mkdtemp(prefix="pc-pieces-out-"))
render._qsv_ok = False                # the encoder every piece can share

used = []
real = render._pieces
render._pieces = lambda *a, **k: (used.append(a[7]), real(*a, **k))[1]
render.spare_pieces = lambda: 1
one = render.render_clip(src, out, "one", dict(clip), words, 640, 360)
check("a busy computer draws a clip in one go", not used)
render.spare_pieces = lambda: 3
three = render.render_clip(src, out, "three", dict(clip), words, 640, 360)
check("idle processors: it is drawn in 3 pieces", used == [3], used)


def frames(f):
    r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames",
                        "-of", "csv=p=0", str(f)], capture_output=True, text=True)
    return int(r.stdout.strip() or 0)


a, b = out / one["file"], out / three["file"]
check("...as long as the one drawn in one go", abs(media.probe(a)["duration"] - media.probe(b)["duration"]) < 0.1,
      (media.probe(a)["duration"], media.probe(b)["duration"]))
check("...with the same number of frames", frames(a) == frames(b), (frames(a), frames(b)))
check("...and its sound", media.probe(b).get("has_audio", True))


def psnr(t):
    r = subprocess.run(["ffmpeg", "-v", "info", "-ss", f"{t:.3f}", "-i", str(a), "-ss", f"{t:.3f}", "-i", str(b), "-frames:v", "1",
                        "-lavfi", "psnr", "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = [x for x in r.stderr.split() if x.startswith("average:")]
    v = m[-1].split(":")[1] if m else "0"
    return 99.0 if v == "inf" else float(v)


looks = [psnr(t) for t in (0.5, 3.95, 4.05, 7.95, 8.05, 11.0)]      # around both joins, captions and heading on screen
check("...the same picture throughout, at the joins too", min(looks) > 30, looks)

render._pieces = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("a piece failed"))
again = render.render_clip(src, out, "again", dict(clip), words, 640, 360)
check("a failed piece: drawn in one go instead", (out / again["file"]).is_file() and frames(out / again["file"]) == frames(a))
check("...and no pieces are left behind", not list(out.glob("*.p*.mp4")))

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
