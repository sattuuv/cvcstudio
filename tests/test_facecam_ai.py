"""Finding the streamer's camera box with help from an AI that reads pictures.

The AI is shown a real frame and answers with a box measured in
thousandths of the frame; a sensible box becomes the camera position and
a plain "no cam" answer is believed. A box covering everything, or one
containing no face while a face sits elsewhere, is rejected so the
built-in finder decides instead. With no usable AI at all, that built-in
finder is the fallback. The AI itself is replaced by a scripted stand-in.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-fc-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import ai, facecam  # noqa: E402

failures = []


def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(label)


# A short synthetic video supplies the real frames the AI would be shown.
sample_video = Path(os.environ["CLIPVAULT_STUDIO_DATA"]) / "v.mp4"
subprocess.run(
    [
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
        "-i", "testsrc2=s=1280x720:d=3:r=30",
        "-c:v", "libx264", "-preset", "ultrafast", str(sample_video),
    ],
    check=True,
)

scripted = {}
requests_seen = []


def scripted_see(prompt, image, timeout=None):
    requests_seen.append((prompt, image))
    return json.dumps(scripted["out"]), 100, 10


ai.see = scripted_see
# The test picture has no faces, so nothing to cross-check against yet.
facecam._faces = lambda grays: [[] for _ in grays]

scripted["out"] = {"found": True, "box_2d": [400, 0, 625, 200]}
position, accepted = facecam.find_ai([sample_video])
verify(
    "the AI is shown a real frame, with its exact size",
    bool(requests_seen)
    and requests_seen[-1][1][:2] == bytes([0xFF, 0xD8])
    and "1280 x 720 pixels" in requests_seen[-1][0],
)
verify(
    "the box it gives becomes the cam's place",
    bool(accepted and position)
    and abs(position["y"] - 0.4) < 0.04
    and position["x"] == 0.0
    and abs(position["w"] - 0.2) < 0.04,
    str(position),
)

scripted["out"] = {"found": False}
verify("“no cam” (just chatting, IRL) is taken", facecam.find_ai([sample_video]) == (None, True))

scripted["out"] = {"found": True, "box_2d": [0, 0, 1000, 1000]}
verify("a box over the whole picture is not a cam", facecam.find_ai([sample_video])[1] is False)

# Now there is a face near the top-right, so boxes must contain it.
facecam._faces = lambda grays: [[(1100, 100, 60, 60)] for _ in grays]
scripted["out"] = {"found": True, "box_2d": [400, 0, 625, 200]}
verify(
    "a box with no face in it, while there is a face elsewhere, is not taken",
    facecam.find_ai([sample_video])[1] is False,
)
scripted["out"] = {"found": True, "box_2d": [50, 820, 400, 1000]}
verify("...one around the face is", facecam.find_ai([sample_video])[1] is True)


def unavailable_ai(*_args, **_kwargs):
    raise RuntimeError("The AI is not set up on this server.")


ai.see = unavailable_ai
verify("with no AI, our own finder is asked", facecam.find_ai([sample_video]) == (None, False))

ai.see = lambda prompt, image, timeout=None: ("", 0, 0)
verify("...and with an AI that can't read pictures too", facecam.find_ai([sample_video]) == (None, False))

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
