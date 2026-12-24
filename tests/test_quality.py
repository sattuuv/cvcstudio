"""How much picture quality a clip asks for, and tidying kept stretches.

A full-frame style needs 1080p; styles that crop and enlarge part of the
picture need more, and a style showing the streamer's cam asks for the
most available. A quality chosen by hand is kept as chosen. Separately,
when tidying is switched on, kept stretches taller than 1080p are reduced
to 1080p once, keeping their length; without tidying they stay untouched.
Nothing is downloaded for any of this.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-q-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import auth, config, ctx, db, jobs, media, render, templates  # noqa: E402

db.init()
failures = []


def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(label)


def look_of(template_id):
    return templates.get(template_id)["look"]


verify("a full-frame style needs 1080p", render.needed_height(look_of("b-bounce")) == 1080)
verify(
    "Fill the screen needs more (the picture is cropped and enlarged)",
    render.needed_height(look_of("b-full")) == 1440,
)
verify(
    "a style with the streamer's cam on top asks for the most the video has",
    render.needed_height(look_of("b-cam")) == 2160,
)
verify(
    "a bigger cam in the stream needs less",
    render.needed_height(look_of("b-cam"), {"x": 0, "y": 0, "w": 0.5, "h": 0.5}) < 2160,
)

account, _ = auth._create("q@example.com", "Q", password_hash="x")
with ctx.as_user(account.id):
    plain = jobs.create(
        {"type": "file", "path": "", "name": "v.mp4"}, {"template": "b-bounce"}, enqueue=False
    )
    verify("a video's quality is worked out from its style", plain["options"]["quality"] == 1080)

    zoomed = jobs.create(
        {"type": "file", "path": "", "name": "v.mp4"}, {"template": "b-cam"}, enqueue=False
    )
    verify("...higher for a style that zooms in", zoomed["options"]["quality"] == 2160)

    chosen = jobs.create(
        {"type": "file", "path": "", "name": "v.mp4"},
        {"template": "b-cam", "quality": 720},
        enqueue=False,
    )
    verify("a quality asked for is kept", chosen["options"]["quality"] == 720)

# Build a 1440p piece of video, like the stretch kept alongside a clip.
work_dir = Path(os.environ["CLIPVAULT_STUDIO_DATA"]) / "src"
work_dir.mkdir()
tall_source = work_dir / "piece.mp4"
subprocess.run(
    [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=s=2560x1440:d=2:r=30",
        "-f", "lavfi", "-i", "sine=d=2",
        "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
        str(tall_source),
    ],
    check=True,
)

kept_stretch = work_dir / "clip01.src.mp4"
subprocess.run(
    ["ffmpeg", "-y", "-v", "error", "-i", str(tall_source), "-c", "copy", str(kept_stretch)],
    check=True,
)
finished_job = {
    "id": "j1",
    "clips": [{"id": "clip01", "src": str(kept_stretch), "status": "done"}],
    "dir": str(work_dir),
    "user": account.id,
}
jobs.save = lambda job: None

config.TIDY = False
verify(
    "left alone unless tidying is switched on (CLIPVAULT_STUDIO_TIDY=1)",
    jobs.shrink_stretches(finished_job) == 0 and media.probe(kept_stretch)["height"] == 1440,
)

config.TIDY = True
jobs.shrink_stretches(finished_job)
probe_after = media.probe(kept_stretch)
verify(
    "an old stretch above 1080p is made 1080p",
    probe_after["height"] == 1080 and finished_job["clips"][0]["shrunk"],
    str(probe_after),
)
verify("...as long as it was", abs(probe_after["duration"] - 2.0) < 0.2, str(probe_after["duration"]))
verify("...and done once", jobs.shrink_stretches(finished_job) == 0)

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
