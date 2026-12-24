"""Editing an already-made clip in the Studio.

Library music, a cut, an effect, a look, and text are rendered into the clip;
the "over" mode draws captions and a heading onto its plain picture. Making
the clip again must retain that work, and removing everything must restore
the plain version. Real ffmpeg runs on a synthetic video; no AI is called.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-stu-")
os.environ["DATABASE_URL"] = ""
os.environ.setdefault("CLIPVAULT_STUDIO_MIN_FREE_DISK_GB", "0.2")
sys.path.insert(0, ".")

from studio import brain, clipstudio, config, jobs, media, render, roman  # noqa: E402

failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


config.FONTS_DIR.mkdir(parents=True, exist_ok=True)
for font_file in Path("studio/fonts").glob("*.ttf"):
    shutil.copy(font_file, config.FONTS_DIR / font_file.name)

# Caption cleanup is outside this test, so pass the words through unchanged.
jobs.can_listen = lambda: False
brain.english_captions = lambda words, *args, **kwargs: words
brain.fix_heard = lambda words, *args, **kwargs: words

job_folder = Path(tempfile.mkdtemp(prefix="pc-stu-job-"))
(job_folder / "clips").mkdir()
source_path = job_folder / "source.mp4"
subprocess.run(
    [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440",
        "-t", "20", "-g", "30",
        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
        str(source_path),
    ],
    check=True,
)
spoken_words = [
    {"w": "word", "s": 2.0 + index * 0.5, "e": 2.4 + index * 0.5}
    for index in range(30)
]
(job_folder / "words.json").write_text(json.dumps(spoken_words), encoding="utf-8")

clip = {
    "id": "clip01",
    "start": 3.0,
    "end": 11.0,
    "status": "queued",
    "title": "t",
    "description": "d",
    "hashtags": [],
    "hook": "A heading",
    "score": 90,
    "style": "bounce",
    "layout": "blur",
}
job = {
    "id": "s1",
    "dir": str(job_folder),
    "user": "u_local",
    "creator": None,
    "duration": 20.0,
    "width": 640,
    "height": 360,
    "status": "done",
    "title": "Video",
    "uploader": "x",
    "source_path": str(source_path),
    "source": {"type": "upload", "path": str(source_path)},
    "options": {},
    "clips": [clip],
}
jobs._jobs["s1"] = job
jobs.save = lambda saved_job: None


def clip_duration():
    return media.probe(job_folder / "clips" / clip["file"])["duration"]


def run_export(settings):
    jobs.studio_export("s1", "clip01", settings)
    for _ in range(600):
        if clip["status"] == "done":
            return clip.get("studio_error") or ""
        time.sleep(0.2)
    return "never finished"


jobs.render_one(job, clip, spoken_words)
record("the clip is made", clip["status"] == "done", clip.get("error"))
plain_duration = clip_duration()

first_song = clipstudio.library()["music"][0]["id"]
clipstudio.use_library_music(job, clip, first_song)
export_error = run_export(
    {
        "music": {"vol": 30},
        "cuts": [[2, 4]],
        "effects": [{"kind": "zoom", "at": 1, "dur": 1}],
        "look": "warm",
        "texts": [{"text": "Hello", "at": 0.5, "dur": 2}],
    }
)
record("music, a cut, an effect, a look and text are drawn on", not export_error, export_error)
record(
    "the cut takes its seconds out",
    abs(clip_duration() - (plain_duration - 2)) < 0.4,
    (plain_duration, clip_duration()),
)
record("the plain clip is kept beside it", clipstudio.base(job, clip).is_file())

record(
    "the captions' layer is asked for",
    jobs.request_layers("s1", "clip01") in ("making", "ready"),
)
for _ in range(600):
    if jobs.request_layers("s1", "clip01") == "ready":
        break
    time.sleep(0.2)
layer_info = jobs.layers_info("s1", "clip01")
record(
    "...made, with the words and where they go",
    layer_info["file"] and layer_info["words"] and layer_info["cap_y"],
    layer_info,
)
record(
    "...and the page is told only that it is there",
    jobs.public(job)["clips"][0]["layers"] == {"file": layer_info["file"], "ok": True},
)
export_error = run_export(
    {
        "over": True,
        "words": layer_info["words"],
        "hook": {"text": "New heading", "at": 1, "after": 3},
    }
)
record("captions and heading drawn by the Studio", not export_error, export_error)

clip["status"] = "queued"
jobs.render_one(job, clip, spoken_words)
record(
    "a clip made again keeps the Studio's work",
    clip["status"] == "done" and clipstudio.has_work(clip) and not clip.get("studio_error"),
    clip.get("studio_error") or clip.get("error"),
)

clipstudio.drop_music(job, clip)
export_error = run_export({})
record(
    "with everything taken off it's the plain clip again",
    not export_error and abs(clip_duration() - plain_duration) < 0.3,
    (export_error, plain_duration, clip_duration()),
)
record("its files go with it", "clip01.base.mp4" in clipstudio.files_of(clip))

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
