"""Tighten: long pauses and filler words, proposed for review, then a
tightened copy beside the original.

The maths (parsing silencedetect, pads, filler matching, merging,
toggling, caption remapping) is checked directly, then end to end on
a synthetic clip with known silences: detection finds them, applying
the ticked cuts shrinks the copy by the expected amount, the original
is untouched, and the caption words land on the tightened clock.
Real ffmpeg runs; no AI is called.
"""

import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-tg-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import jobs, media, tighten  # noqa: E402

failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


def near(a, b, tol=0.05):
    return abs(a - b) <= tol


# ------------------------------------------------------------- the maths
sample = """
[silencedetect @ 0x1] silence_start: 3.012
[silencedetect @ 0x1] silence_end: 5.004 | silence_duration: 1.992
[silencedetect @ 0x1] silence_start: 8.1
[silencedetect @ 0x1] silence_end: 8.6 | silence_duration: 0.5
[silencedetect @ 0x1] silence_start: 11.2
"""
spans = tighten.parse_silencedetect(sample, duration=12.0)
record("silencedetect output is parsed, trailing silence closed at the end",
       spans == [(3.012, 5.004), (8.1, 8.6), (11.2, 12.0)], spans)
record("no output, no silences", tighten.parse_silencedetect("", 12.0) == [])

cuts = tighten.silence_cuts([(0.0, 1.5), (3.0, 5.0), (6.0, 6.5), (10.5, 12.0)],
                            duration=12.0, min_silence=0.8, pad=0.15)
record("pads are left either side, none at the clip's edges, short pauses skipped",
       [(c["start"], c["end"]) for c in cuts] == [(0.0, 1.35), (3.15, 4.85), (10.65, 12.0)],
       cuts)

words = [{"w": "Hello", "s": 0.5, "e": 1.0}, {"w": "Um,", "s": 5.2, "e": 5.6},
         {"w": "world", "s": 6.0, "e": 6.5}, {"w": "matlab", "s": 10.0, "e": 10.5},
         {"w": "like", "s": 10.7, "e": 11.0}]
fillers = tighten.filler_cuts(words, tighten.DEFAULT_FILLERS)
record("filler words are found (punctuation and case aside), 'like' is left alone",
       [c["label"] for c in fillers] == ["“Um,”", "“matlab”"], fillers)
record("a custom filler list replaces the default",
       [c["label"] for c in tighten.filler_cuts(words, ["like"])] == ["“like”"])

merged = tighten.merge_cuts(
    [{"start": 3.15, "end": 4.85, "type": "silence", "label": "Long pause"},
     {"start": 4.7, "end": 5.1, "type": "filler", "label": "“um”"},
     {"start": 9.0, "end": 9.4, "type": "filler", "label": "“uh”"}], 12.0)
record("overlapping pause+filler proposals merge into one cut with a stable id",
       len(merged) == 2 and merged[0]["type"] == "silence+filler"
       and merged[0]["end"] == 5.1 and merged[0]["id"].startswith("silence+filler-3.15"),
       merged)
picked = tighten.chosen(merged, [merged[1]["id"], "silence-99.00-99.50"])
record("toggling: only ticked cuts are chosen, unknown ids dropped",
       picked == [merged[1]], picked)

opts = tighten.clean_options({"min_silence": 99, "pad": -1, "fillers": False,
                              "filler_words": "Um, matlab um"})
record("options are clamped and the filler list is cleaned",
       opts["min_silence"] == 3.0 and opts["pad"] == 0.0 and not opts["fillers"]
       and opts["filler_words"] == ["um", "matlab"], opts)

remap_cuts = [{"start": 3.15, "end": 4.85}, {"start": 5.17, "end": 5.63}]
record("a moment inside a cut lands where playback resumes",
       near(tighten.map_time(4.0, remap_cuts), 3.15)
       and near(tighten.map_time(6.0, remap_cuts), 6.0 - 1.7 - 0.46))
record("overlapping stored cuts are taken out once, not twice",
       near(tighten.map_time(10.0, [(2, 5), (4, 7)]), 5.0)
       and tighten.remap_words([{"w": "hi", "s": 8.0, "e": 9.0}], [(2, 5), (4, 7)])
       == [{"w": "hi", "s": 3.0, "e": 4.0}])
moved = tighten.remap_words(words, remap_cuts)
by_word = {w["w"]: w for w in moved}
record("caption words: the filler goes, later words move earlier by the cuts",
       "Um," not in by_word and near(by_word["Hello"]["s"], 0.5)
       and near(by_word["world"]["s"], 6.0 - 1.7 - 0.46)
       and near(by_word["matlab"]["s"], 10.0 - 1.7 - 0.46), moved)

# ------------------------------------------------------------ end to end
# A 12s finished clip: tone, 2s of silence, tone, 1.2s of silence, tone.
job_folder = Path(tempfile.mkdtemp(prefix="pc-tg-job-"))
(job_folder / "clips").mkdir()
wav_path = job_folder / "tone.wav"
rate = 48000
with wave.open(str(wav_path), "wb") as wav:
    wav.setnchannels(1)
    wav.setsampwidth(2)
    wav.setframerate(rate)
    frames = []
    for i in range(rate * 12):
        t = i / rate
        loud = t < 3.0 or 5.0 <= t < 8.0 or t >= 9.2
        frames.append(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * t))
                                  if loud else 0))
    wav.writeframes(b"".join(frames))
clip_path = job_folder / "clips" / "clip01.mp4"
subprocess.run(
    ["ffmpeg", "-y", "-v", "error",
     "-f", "lavfi", "-i", "testsrc2=size=320x568:rate=30",
     "-i", str(wav_path), "-t", "12", "-g", "30",
     "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest",
     str(clip_path)],
    check=True)
(job_folder / "words.json").write_text(json.dumps(words), encoding="utf-8")

clip = {"id": "clip01", "start": 0.0, "end": 12.0, "status": "done",
        "title": "A talk", "description": "d", "hashtags": [], "hook": "Hi",
        "score": 80, "style": "bounce", "layout": "blur",
        "file": "clip01.mp4", "cover": "clip01.jpg", "version": 1}
job = {"id": "t1", "dir": str(job_folder), "user": "u_local", "creator": None,
       "duration": 12.0, "width": 320, "height": 568, "status": "done",
       "title": "Video", "uploader": "x", "source_path": "",
       "source": {"type": "upload"}, "options": {}, "clips": [clip]}
jobs._jobs["t1"] = job
jobs.save = lambda saved_job: None

before = media.probe(clip_path)["duration"]
proposal = jobs.tighten_look("t1", "clip01", {})
silences = [c for c in proposal["cuts"] if "silence" in c["type"]]
found_fillers = [c for c in proposal["cuts"] if c["type"] == "filler"]
record("detection finds both known silences in the dummy clip",
       len(silences) == 2 and near(silences[0]["start"], 3.15, 0.2)
       and near(silences[0]["dur"], 1.7, 0.25) and near(silences[1]["dur"], 0.9, 0.25),
       proposal["cuts"])
record("detection finds the filler words from the transcript",
       [c["label"] for c in found_fillers] == ["“Um,”", "“matlab”"], found_fillers)
record("the proposal says what it saves and what is left",
       near(proposal["saved"], sum(c["dur"] for c in proposal["cuts"]), 0.01)
       and near(proposal["kept"], proposal["duration"] - proposal["saved"], 0.01),
       proposal)

try:
    jobs.tighten_clip("t1", "clip01", {}, [])
    record("applying with nothing ticked is refused", False)
except ValueError:
    record("applying with nothing ticked is refused", True)
try:
    jobs.tighten_clip("t1", "clip01", {}, ["silence-99.00-99.50"])
    record("applying cuts the server never proposed is refused", False)
except ValueError:
    record("applying cuts the server never proposed is refused", True)

# Take the first silence and the "um" only; leave the rest.
take = [silences[0]["id"], found_fillers[0]["id"]]
expected_saved = silences[0]["dur"] + found_fillers[0]["dur"]
made = jobs.tighten_clip("t1", "clip01", {}, take)
new = next(c for c in job["clips"] if c["id"] == made["clip"])
for _ in range(300):
    if new["status"] in ("done", "error"):
        break
    time.sleep(0.2)
record("the tightened copy is made beside the original",
       new["status"] == "done" and new["title"] == "A talk (tightened)",
       new.get("error"))
after = media.probe(job_folder / "clips" / new["file"])["duration"]
record("its length shrinks by the ticked cuts, no more",
       near(before - after, expected_saved, 0.35), (before, after, expected_saved))
record("the original clip and its file are untouched",
       clip["status"] == "done" and near(media.probe(clip_path)["duration"], before, 0.1)
       and not clip.get("tighten"))
new_words = {w["w"]: w for w in jobs.caption_words(job, new)}
record("captions stay in sync: 'um' gone, 'world' moved up, 'matlab' kept",
       "Um," not in new_words and "matlab" in new_words
       and near(new_words["world"]["s"], 6.0 - expected_saved, 0.1)
       and near(new_words["Hello"]["s"], 0.5, 0.1), new_words)
record("the copy says where it came from and what it saved",
       new["tighten"]["from"] == "clip01" and near(new["tighten"]["saved"], expected_saved, 0.01)
       and "tighten_words" not in jobs.public(job)["clips"][1])

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
