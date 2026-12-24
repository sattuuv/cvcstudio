"""Podcast split screen: camera cuts, who is on screen in each shot, the
part of the frame shown for each person, captions that move with the
layout, and the ffmpeg graph itself (run for real; every frame must come
out once so the sound stays in step)."""
import os
import subprocess
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-split-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import render, split, templates   # noqa: E402

failures = []


def check(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label
          + (f"  {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(label)


# Camera cuts: a big jump in the picture stands out; steady movement does not.
frame_diffs = [0.0] + [2.0] * 29 + [40.0] + [2.0] * 29 + [25.0] + [2.0] * 29
check("camera cuts are found where the picture jumps", split.cuts(frame_diffs) == [30, 60],
      split.cuts(frame_diffs))
check("a lot of movement is not a cut", split.cuts([0.0] + [18.0, 20.0, 19.0, 17.0] * 20) == [])

# Who is on screen. Faces are in the 480x270 frames the looks are made of.
import numpy as np   # noqa: E402

rng = np.random.default_rng(1)


def face_at(centre_x, width=44):
    return (centre_x, 100.0, float(width), float(width) * 1.3)


def sample_looks(first, last, faces_for_frame):
    """One look every 5th frame from first to last; faces come from a function of frame number."""
    samples = []
    for frame in range(first, last, split.EVERY):
        faces = faces_for_frame(frame)
        patches = [rng.integers(0, 255, (24, 24)).astype(np.uint8) for _ in faces]
        samples.append((frame, faces, patches))
    return samples


pair = lambda n: [face_at(130), face_at(350)]   # noqa: E731
solo = lambda n: [face_at(240, 70)]             # noqa: E731
empty = lambda n: []                            # noqa: E731
looks = (sample_looks(0, 120, pair) + sample_looks(120, 210, solo)
         + sample_looks(210, 285, empty) + sample_looks(285, 390, pair))
diffs = [0.0] * 390
for cut_frame in (120, 210, 285):
    diffs[cut_frame] = 50.0
plan = split.build(diffs, looks, 1920, 1080, 480, 30)
segments = [(segment["a"], segment["b"], segment["mode"]) for segment in plan["segments"]]
check("two people split, one is full screen, nobody is the whole frame, shot by shot",
      segments == [(0, 120, "split"), (120, 210, "full"), (210, 285, "fit"), (285, 390, "split")],
      segments)
check("the stretches cover every frame",
      plan["segments"][0]["a"] == 0 and plan["segments"][-1]["b"] == 390 and plan["frames"] == 390)

plan = split.build([0.0] * 300,
                   sample_looks(0, 300, lambda n: [face_at(130), face_at(350)]
                                if n % 20 < 10 or n < 60 else [face_at(130)]),
                   1920, 1080, 480, 30)
check("a person turning away for a moment is not gone: no flicking between layouts",
      [segment["mode"] for segment in plan["segments"]] == ["split"],
      [(segment["a"], segment["mode"]) for segment in plan["segments"]])
plan = split.build([0.0] * 300,
                   sample_looks(0, 300, lambda n: [face_at(130), face_at(350)] if n < 150 else [face_at(130)]),
                   1920, 1080, 480, 30)
check("someone leaving for good, with no cut, changes the layout",
      [segment["mode"] for segment in plan["segments"]] == ["split", "full"]
      and 135 <= plan["segments"][1]["a"] <= 175,
      [(segment["a"], segment["mode"]) for segment in plan["segments"]])
plan = split.build([0.0] * 150, sample_looks(0, 150, lambda n: [face_at(240, 70), face_at(440, 20)]),
                   1920, 1080, 480, 30)
check("a small face in the background is not a speaker",
      [segment["mode"] for segment in plan["segments"]] == ["full"])
plan = split.build([0.0] * 150, sample_looks(0, 150, lambda n: [face_at(80), face_at(240), face_at(400)]),
                   1920, 1080, 480, 30)
check("three people: the whole frame, nobody cut off",
      [segment["mode"] for segment in plan["segments"]] == ["fit"])
plan = split.build([0.0] * 150, sample_looks(0, 150, lambda n: [face_at(150, 20), face_at(330, 21)]),
                   1920, 1080, 480, 30)
check("a wide shot with far-off faces keeps the whole frame, nobody zoomed past",
      [segment["mode"] for segment in plan["segments"]] == ["fit"])
still_patch = np.full((24, 24), 90, np.uint8)
poster_looks = [(frame, [face_at(130), face_at(350)],
                 [rng.integers(0, 255, (24, 24)).astype(np.uint8), still_patch])
                for frame in range(0, 150, 5)]
plan = split.build([0.0] * 150, poster_looks, 1920, 1080, 480, 30)
check("a face on a poster (never moving) is not a person",
      [segment["mode"] for segment in plan["segments"]] == ["full"])

# A very choppy video must stay a manageable number of stretches.
montage_diffs = [0.0] * 3000
montage_looks = []
for index, start in enumerate(range(0, 3000, 15)):
    montage_diffs[start] = 50.0 if start else 0.0
    montage_looks += sample_looks(start, start + 15, pair if index % 2 else solo)
plan = split.build(montage_diffs, montage_looks, 1920, 1080, 480, 30)
check("a montage is kept to 60 stretches, still covering every frame",
      len(plan["segments"]) <= split.MAX_SEGMENTS
      and plan["segments"][0]["a"] == 0 and plan["segments"][-1]["b"] == 3000
      and all(current["b"] == following["a"]
              for current, following in zip(plan["segments"], plan["segments"][1:])),
      len(plan["segments"]))

# The parts of the frame shown for each person.
left_person = (500.0, 400.0, 170.0, 220.0)
right_person = (1400.0, 400.0, 170.0, 220.0)
mode, (top_box, bottom_box) = split.layout_of([left_person, right_person], 1920, 1080)


def contains(box, face):
    return box["x"] < face[0] < box["x"] + box["w"] and box["y"] < face[1] < box["y"] + box["h"]


check("each half holds its own person: the left one on top",
      mode == "split" and contains(top_box, left_person) and contains(bottom_box, right_person))
check("...and not the other one's face",
      top_box["x"] + top_box["w"] < right_person[0] - right_person[2] / 2
      and bottom_box["x"] > left_person[0] + left_person[2] / 2, (top_box, bottom_box))
for face, other in (((90.0, 80.0, 100.0, 130.0), (1850.0, 1000.0, 100.0, 130.0)),
                    (left_person, (760.0, 400.0, 170.0, 220.0))):
    half = split.half_box(face, other, 1920, 1080)
    check("a half stays inside the video, in the half's shape",
          half["x"] >= 0 and half["y"] >= 0 and half["x"] + half["w"] <= 1920
          and half["y"] + half["h"] <= 1080 and abs(half["w"] / half["h"] - 1080 / 960) < 0.02, half)
full = split.full_box((1900.0, 400.0, 170.0, 220.0), 1920, 1080)
check("one person full screen: 9:16, centred on them, never past the edge",
      full["x"] + full["w"] <= 1920 and abs(full["w"] / full["h"] - 9 / 16) < 0.01, full)

# A style: the podcast split carries no streamer cam.
look = templates.clean_look({"layout": "podcast", "cam": {"x": 0, "y": 0, "w": 100, "h": 40}})
check("a style keeps the podcast split, without a streamer cam",
      look["layout"] == "podcast" and look["cam"] is None)
check("it is offered as a layout and as a ready-made style",
      "podcast" in templates.LAYOUT_NAMES and "podcast" in render.LAYOUTS
      and any(template["look"]["layout"] == "podcast" for template in templates.BUILTIN))
check("the fixed left and right split stays as it was",
      templates.clean_look({"layout": "split"})["layout"] == "split")

# Captions move with the layout.
caption_places = split.cap_places(split.build(diffs, looks, 1920, 1080, 480, 30))
words = [{"w": f"w{i}", "s": 0.1 + i * 0.4, "e": 0.4 + i * 0.4} for i in range(32)]
render.install_fonts()
ass_text = render.build_ass(words, 0.0, 13.0, "", look["cap"], [], 200, 960,
                            show_hook=False, places=caption_places)
import re   # noqa: E402


def to_seconds(stamp):
    hours, minutes, seconds = stamp.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


misplaced = []
for line in ass_text.splitlines():
    match = re.match(r"Dialogue: \d+,([\d:.]+),([\d:.]+),Cap,.*?\\pos\((-?\d+),(-?\d+)\)", line)
    if not match or "\\p1" in line:
        continue
    at, y_position = to_seconds(match[1]), int(match[4])
    expected_y = next(height for start, end, height in caption_places if at < end - 0.001)
    if abs(y_position - expected_y) > 60:
        misplaced.append((at, y_position, expected_y))
check("each caption sits where its moment's layout puts it", not misplaced, misplaced[:4])
check("...on the line between the halves in the split, lower in full screen",
      {height for _, _, height in caption_places} >= {960, 1450})
plain = render.build_ass(words, 0.0, 13.0, "", look["cap"], [], 200, 960, show_hook=False)
check("without a layout that changes, captions are as before",
      plain == render.build_ass(words, 0.0, 13.0, "", look["cap"], [], 200, 960,
                                show_hook=False, places=None))

# The graph itself, through ffmpeg: every frame out once, at 1080x1920.
graph_plan = split.build(diffs, looks, 640, 360, 480, 30)
run = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=13",
                      "-filter_complex", split.graph(graph_plan).rstrip(";"),
                      "-map", "[v0]", "-f", "framecrc", "-"],
                     capture_output=True, text=True, timeout=600)
frame_lines = [line for line in run.stdout.splitlines() if line and not line.startswith("#")]
check("ffmpeg accepts the graph", run.returncode == 0, run.stderr[-600:])
check("every frame comes out once, so the sound stays in step", len(frame_lines) == 390, len(frame_lines))
check("...at 1080x1920", "#dimensions 0: 1080x1920" in run.stdout)
single_segment = {"fps": 30, "frames": 60, "w": 640, "h": 360,
                  "segments": [{"a": 0, "b": 60, "mode": "full",
                                "boxes": [split.full_box((320, 180, 60, 80), 640, 360)]}]}
run = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=2",
                      "-filter_complex", split.graph(single_segment).rstrip(";"),
                      "-map", "[v0]", "-f", "framecrc", "-"],
                     capture_output=True, text=True, timeout=600)
check("a clip that never changes layout works too",
      run.returncode == 0
      and len([line for line in run.stdout.splitlines() if line and not line.startswith("#")]) == 60,
      run.stderr[-400:])
check("a vertical video has nothing to split", split.plan("missing.mp4", 0, 5, 720, 1280) is None)

print(f"\n{len(failures)} FAILED: {failures}" if failures else "\nALL PASS")
sys.exit(1 if failures else 0)
