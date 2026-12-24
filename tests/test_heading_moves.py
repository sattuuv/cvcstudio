"""Headings that move, tilt, and disappear, plus every ready-made brand kit.

A kit's heading can arrive with a pop, zoom, bounce, slide, or word by
word; it can fade away after some seconds, sit tilted like a sticker,
keep to one side, and use rounder or squarer corners. Out-of-range
settings are pulled back into range and unknown motions fall back to a
plain fade. A kit may also put a plain colour behind the video where the
video does not fill the screen. Finally, each ready-made kit is drawn
for real with ffmpeg to prove it produces a clip of the right length.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-moves-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import media, render, templates  # noqa: E402

failures = []


def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(label)


# Deliberately extreme settings: the cleaner should clamp every one.
cleaned = templates.clean_look(
    {
        "hook": {
            "in": "bounce",
            "out": "fade",
            "after": 99,
            "rot": 40,
            "r": 200,
            "align": "left",
            "speed": "x",
        },
        "fill": "#0e1014",
        "layout": "zoom",
    }
)
heading = cleaned["hook"]
verify(
    "heading options are kept in range",
    (
        heading["in"],
        heading["out"],
        heading["after"],
        heading["rot"],
        heading["r"],
        heading["align"],
        heading["speed"],
    )
    == ("bounce", "fade", 15, 10, 60, "left", "quick"),
    heading,
)
verify("a plain colour behind the video is kept", cleaned["fill"] == "0E1014")
verify(
    "...only where the video doesn't fill the screen",
    templates.clean_look({"fill": "FFFFFF", "layout": "crop"})["fill"] is None,
)
verify(
    "unknown motions fall back to a plain fade",
    templates.clean_look({"hook": {"in": "spin", "out": "wobble"}})["hook"]["in"] == "fade",
)
verify("old looks still draw the same (fade in, stays)", not templates.hook_moves(templates.clean_look({})))
verify("a heading that bounces in moves", templates.hook_moves(cleaned))


def subtitle_text(heading_text, heading_overrides):
    """Render the subtitle script for one heading with the given settings."""
    plain_look = templates.clean_look({})
    return render.build_ass(
        [],
        0,
        10,
        heading_text,
        plain_look["cap"],
        [],
        300,
        1400,
        hook_look={**plain_look["hook"], **heading_overrides},
    )


tilted = subtitle_text(
    "This heading bounces in", {"in": "bounce", "rot": -5, "out": "fade", "after": 4}
)
verify("a tilted heading is turned", "\\frz-5" in tilted)
verify("...it moves as it comes in", "\\move(" in tilted)
verify("...and goes after its seconds", "0:00:04" in tilted)

word_by_word = subtitle_text("One word at a time", {"in": "words"})
verify("word by word: each word shows in turn", word_by_word.count("\\alpha&HFF&\\t(") >= 4)

# A short synthetic source video that every ready-made kit must draw from.
source_video = Path(tempfile.mkdtemp()) / "s.mp4"
subprocess.run(
    [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440",
        "-t", "4", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
        str(source_video),
    ],
    check=True,
)
spoken_words = [
    {"w": word, "s": 0.2 + index * 0.4, "e": 0.5 + index * 0.4}
    for index, word in enumerate("no way he actually did that".split())
]
output_dir = Path(tempfile.mkdtemp())

problems = []
for kit in templates.BUILTIN:
    kit_look = kit["look"]
    # Kits needing a camera box or a special layout are covered elsewhere.
    if kit_look.get("cam") or kit_look["layout"] in ("podcast", "split", "gameplay"):
        continue
    clip_spec = {
        "start": 0.0,
        "end": 3.0,
        "hook": "A heading for this test 😂",
        "look": kit_look,
        "captions": True,
    }
    try:
        drawn = render.render_clip(source_video, output_dir, kit["id"], clip_spec, spoken_words, 640, 360)
        if abs(media.probe(output_dir / drawn["file"])["duration"] - 3.0) > 0.3:
            problems.append(kit["id"])
    except Exception as error:  # noqa: BLE001 - any kit failing to draw is a failure
        problems.append(f"{kit['id']}: {str(error)[:200]}")
verify("every ready-made brand kit draws a clip", not problems, problems)

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
