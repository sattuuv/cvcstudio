"""Finding a small webcam wherever a streamer placed it.

The background is a zooming fractal rather than noise: large moving shapes
and sharp edges, closer to a real game. Against such a background, the side
edges of a small webcam contribute little when measured over the full frame
height, which once caused a real webcam's sides to be missed. The webcam
picture is not flat either; the person in it moves slightly.

Layouts cover corners, mid-edge positions, top and bottom placements, a
margin around the camera, and an upright phone. No AI is involved.
"""

import os
import subprocess
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-facecam-pos-")
os.environ["CLIPVAULT_STUDIO_AI_KEY"] = ""
sys.path.insert(0, ".")

from studio import brain, facecam  # noqa: E402

failures = []


def record(label, actual, expected=True):
    matched = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if matched else "FAIL ") + label + ("" if matched else f"   got {actual!r}"))
    if not matched:
        failures.append(label)


scratch_folder = tempfile.mkdtemp(prefix="pc-facecam-pos-work-")
FRAME_WIDTH, FRAME_HEIGHT = 1280, 720
GAME_FILTER = "mandelbrot=s=640x360:r=25:start_scale=2:end_scale=0.0002,scale=1280:720"


def webcam_filter(width, height, body_width_share=0.0):
    """Build a lit-room webcam picture with a swaying, nodding person.

    When body_width_share is given, the body extends to the bottom of the
    picture, as it does when a streamer sits close to the camera.
    """
    if body_width_share:
        person_width, person_height = max(20, int(width * body_width_share)), height
    else:
        person_width, person_height = max(20, width // 4), max(30, height * 5 // 8)
    return (
        f"color=c=0x5A3E8C:s={width}x{height}:r=25,"
        f"drawbox=x='{(width - person_width) // 2}+{width // 8}*sin(2*t)'"
        f":y='{height // 6}+{height // 20}*sin(3*t)'"
        f":w={person_width}:h={person_height}:color=0xD9A27A:t=fill"
    )


def render_layout(file_name, width, height, x_position, y_position, body_width_share=0.0):
    output_path = os.path.join(scratch_folder, file_name + ".mp4")
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", GAME_FILTER,
            "-f", "lavfi", "-i", webcam_filter(width, height, body_width_share),
            "-filter_complex", f"[0:v][1:v]overlay={x_position}:{y_position}[v]",
            "-map", "[v]", "-frames:v", "100",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            output_path,
        ],
        check=True,
    )
    return output_path


# Each row: label, width, height, x, y, expected frame region, and
# optionally how much of the width the person's body occupies at the bottom.
LAYOUT_CASES = [
    ("left side, halfway down", 256, 160, 0, 300, "left"),
    ("right side, halfway down", 256, 160, FRAME_WIDTH - 256, 260, "right"),
    ("top-left corner", 256, 160, 0, 0, "top-left"),
    ("top-right corner", 288, 176, FRAME_WIDTH - 288, 0, "top-right"),
    ("bottom-left corner", 256, 160, 0, FRAME_HEIGHT - 160, "bottom-left"),
    ("bottom-right corner", 256, 160, FRAME_WIDTH - 256, FRAME_HEIGHT - 160, "bottom-right"),
    ("top, in the middle", 300, 168, 490, 0, "top"),
    ("bottom, in the middle", 300, 168, 490, FRAME_HEIGHT - 168, "bottom"),
    ("with a margin all round", 256, 160, 40, 40, "middle"),
    ("a phone held upright", 160, 284, FRAME_WIDTH - 200, 220, "middle"),
    # The moving body touches the webcam's lower edge, so the strip just
    # inside that edge moves as well.
    ("the person reaches the bottom border", 256, 160, 0, 300, "left", 0.25),
    (
        "the person reaches the bottom, in a corner",
        256, 160, FRAME_WIDTH - 256, FRAME_HEIGHT - 160, "bottom-right", 0.25,
    ),
    ("broad shoulders across most of the bottom", 256, 160, 0, 300, "left", 0.6),
]

for label, width, height, x_position, y_position, expected_region, *extra in LAYOUT_CASES:
    video_path = render_layout(
        label.replace(" ", "_").replace(",", ""), width, height, x_position, y_position, *extra
    )
    detected = facecam.detect(video_path) or {}
    record(f"{label}: found", bool(detected), True)
    record(f"{label}: on the right part of the frame", detected.get("corner"), expected_region)
    record(
        f"{label}: in the right place",
        abs(detected.get("x", -99) - x_position) <= 4
        and abs(detected.get("y", -99) - y_position) <= 4,
        True,
    )
    record(
        f"{label}: the right size",
        abs(detected.get("w", 0) - width) <= 6 and abs(detected.get("h", 0) - height) <= 6,
        True,
    )
    record(f"{label}: sure of it", detected.get("conf"), "high")

# The same busy game without a webcam must not produce an invented box.
plain_path = os.path.join(scratch_folder, "plain.mp4")
subprocess.run(
    [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", GAME_FILTER,
        "-frames:v", "100",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        plain_path,
    ],
    check=True,
)
record(
    "a busy game with no webcam finds none",
    (facecam.detect(plain_path) or {}).get("conf", "none"),
    "none",
)

# Different ways a model may write the same box must all be read alike.
for written_box, expected_parts in [
    ("CAM x=0% y=42% w=20% h=23%", (0.0, 0.42, 0.2, 0.23)),
    ("CAM x=0% y=420% w=200% h=230%", (0.0, 0.42, 0.2, 0.23)),
    ("CAM x=0.0 y=0.42 w=0.20 h=0.23", (0.0, 0.42, 0.2, 0.23)),
]:
    match = brain._FACE_BOX.search(written_box)
    parsed_parts = brain._face_box_parts([float(value) for value in match.groups()])
    record(
        f"the model's box is read the same way: {written_box}",
        parsed_parts
        and all(abs(actual - expected) < 1e-6 for actual, expected in zip(parsed_parts, expected_parts)),
        True,
    )
record(
    "numbers that make no box are not a box",
    brain._face_box_parts([90.0, 90.0, 50.0, 50.0]),
    None,
)

print("\nALL PASSED" if not failures else f"\n{len(failures)} FAILED")
sys.exit(1 if failures else 0)
