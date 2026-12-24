"""Per-clip switches for captions and for the heading.

Whatever a clip's style hides must not be bought from the model: no
proofreading, retiming or translation for captions that will not be drawn,
and no heading written for a clip that shows none. Clips that do show them
keep the full treatment, including when captions are switched back on after
the clip was first heard without them.
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-parts-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_VERIFY_EMAIL="0")
sys.path.insert(0, ".")

import numpy as np  # noqa: E402
from studio import brain, config, jobs, templates, transcribe  # noqa: E402

failures = []


def check(label, actual, expected=True):
    passed = actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


def style(captions=True, heading=True):
    return templates.clean_look({"cap": {"show": captions}, "hook": {"show": heading}})


# The switches themselves, and where a clip inherits them from.
check("a style keeps a captions switch, on unless turned off",
      (style()["cap"]["show"], style(captions=False)["cap"]["show"],
       templates.clean_look({})["cap"]["show"]),
      (True, False, True))
check("shows(): what the clip's own style draws",
      jobs.shows({}, {"look": style(captions=False)}), (False, True))
check("...else the video's style",
      jobs.shows({"options": {"look": style(heading=False)}}, {}), (True, False))
check("...and a clip from before styles shows both", jobs.shows({}, {}), (True, True))

# Stand-ins record every model call a render decides to make.
model_calls = []
heard = [{"w": token, "s": 1.0 + i, "e": 1.5 + i}
         for i, token in enumerate("so what happened was crazy".split())]


def pretend_listen(*args, **kwargs):
    model_calls.append("listen")
    model_calls.append(("heading asked", kwargs.get("heading")))
    if kwargs.get("retime"):
        model_calls.append("timing")
    heading_text = "" if kwargs.get("heading") is False else "New heading here"
    return {"start": 0.5, "end": 20.0, "lang": "en",
            "words": list(heard), "hook": heading_text}


brain.listen = pretend_listen
brain.fix_heard = lambda words, *a, **k: (
    model_calls.append("proofread") or [dict(word, w=word["w"].upper()) for word in words])
brain.translate_captions = lambda words, *a, **k: model_calls.append("translate") or (words, "")
brain.english_captions = lambda words, *a, **k: model_calls.append("tidy") or words
transcribe.transcribe = lambda pcm: []
jobs._clip_sound = lambda src, a, b: ((b"x", "audio/ogg"), np.zeros(16000, dtype=np.int16))

drawn = {}
jobs.render.render_clip = lambda src, out_dir, cid, local, near, w, h, extras=None: (
    drawn.update(words=near, hook=local.get("hook")) or {"file": "c.mp4", "cover": "c.jpg"})
config.LISTEN = True
jobs.ai.ready = lambda: True
jobs.ai.provider = lambda: "gemini"  # only this provider can hear a clip

work_dir = Path(tempfile.mkdtemp())
(work_dir / "clips").mkdir()
source_file = work_dir / "v.mp4"
source_file.write_bytes(b"x")


def render_with(look, caption_language=""):
    model_calls.clear()
    clip = {"id": "c1", "start": 1.0, "end": 19.0, "score": 80,
            "hook": "Old heading here", "title": "t", "description": "",
            "hashtags": [], "look": look}
    job = {"id": "j", "dir": str(work_dir), "source_path": str(source_file),
           "duration": 60, "clips": [clip], "creator": None,
           "options": {"cap_lang": caption_language}, "lang": "en", "title": "x",
           "width": 1920, "height": 1080}
    jobs.save = lambda saved_job: None
    jobs.render_one(job, clip, [])
    return clip


clip = render_with(style())
check("captions and heading on: heard, timed... proofread, heading written for the cut",
      (model_calls, clip["hook"]),
      (["listen", ("heading asked", True), "timing", "proofread"], "New heading here"))
check("...and the captions are drawn", len(drawn["words"]) > 0)

clip = render_with(style(captions=False))
check("captions off: no proofreading, no word timing",
      model_calls, ["listen", ("heading asked", True)])
check("...and no captions drawn", drawn["words"], [])

clip = render_with(style(captions=False), caption_language="es")
check("captions off: no translation either", "translate" in model_calls, False)

clip = render_with(style(), caption_language="es")
check("captions on in Spanish: translated", "translate" in model_calls, True)

clip = render_with(style(heading=False))
check("heading off: the AI is told to write none, and the earlier heading stays",
      (model_calls[:2], clip["hook"]),
      (["listen", ("heading asked", False)], "Old heading here"))

prompt = brain.LISTEN.format(
    dur=40, a=8, b=30, why="", cut="", title="", transcript="",
    hook="\nThis clip has no heading: skip step 5 and leave hook empty.")
check("...in its instructions", "skip step 5" in prompt, True)

# Heard once with captions hidden; switching them on proofreads that hearing
# exactly once, without sending the audio again.
clip = render_with(style(captions=False))
check("heard with captions off: marked not proofread", clip["heard"].get("raw"), True)

model_calls.clear()
clip["look"] = style()
clip.pop("version", None)
job = {"id": "j", "dir": str(work_dir), "source_path": str(source_file),
       "duration": 60, "clips": [clip], "creator": None, "options": {},
       "lang": "en", "title": "x", "width": 1920, "height": 1080}
jobs.render_one(job, clip, [])
check("turned on later: proofread then, without hearing it again",
      (model_calls, clip["heard"].get("raw")), (["proofread"], None))

model_calls.clear()
jobs.render_one(job, clip, [])
check("...and only once", model_calls, [])

# A provider that cannot hear audio: build from the local transcript instead.
jobs.ai.provider = lambda: "openai"
clip = render_with(style())
check("with an AI that can't hear (not Gemini), the clip is never sent to be heard",
      "listen" in model_calls, False)
check("...and is still made", (clip.get("status"), clip.get("error")), ("done", None))

print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)
