"""Finding the webcam box in a gaming stream.

A webcam has one giveaway a game rarely has: a straight border that stays
in exactly the same place in every frame. Runs against the code directly
in its own empty data folder."""
import os
import shutil
import subprocess
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-facecam-")
sys.path.insert(0, ".")
from studio import facecam, render   # noqa: E402

failures = []


def check(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


scratch = tempfile.mkdtemp(prefix="pc-facecam-work-")
FRAME_COUNT = "100"   # four seconds at 25fps; noise does not compress, so keep the picture small
NOISY_BACKGROUND = "nullsrc=s=1280x720:r=25,noise=alls=24:allf=t"


def make_video(filename, overlay_source, position="0:0"):
    """Moving noise with one still box in it.

    Noise never repeats, so the only straight line staying put is the
    edge of the box."""
    path = os.path.join(scratch, filename)
    subprocess.run(["ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", NOISY_BACKGROUND,
                    "-f", "lavfi", "-i", overlay_source,
                    "-filter_complex", f"[0:v][1:v]overlay={position}[v]", "-map", "[v]",
                    "-frames:v", FRAME_COUNT,
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", path], check=True)
    return path


try:
    # A still, lit box in the top-left corner.
    corner_cam = make_video("cam.mp4", "color=c=0xC08050:size=300x170:rate=25")
    found = facecam.detect(corner_cam)
    check("a webcam in the top-left is found", (found or {}).get("corner"), "top-left")
    # The border sits between pixels, so the box can be a pixel short.
    check("its size is right", abs((found or {}).get("w", 0) - 300) <= 1, True)
    check("its height is right", abs((found or {}).get("h", 0) - 170) <= 1, True)
    check("it is sure of it", (found or {}).get("conf"), "high")

    # The same box on the right, lifted 50 pixels off the bottom edge.
    raised_cam = make_video("cam_br.mp4", "color=c=0xC08050:size=300x170:rate=25", position="980:500")
    found = facecam.detect(raised_cam)
    check("a webcam on the right, above the bottom, is found too", (found or {}).get("corner"), "right")
    check("its position is right", abs((found or {}).get("x", 0) - 980) <= 1, True)
    check("it stops where the picture stops", abs((found or {}).get("h", 0) - 170) <= 2, True)

    # Nothing still at all: no webcam should be reported.
    plain_path = os.path.join(scratch, "plain.mp4")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", NOISY_BACKGROUND,
                    "-frames:v", FRAME_COUNT, "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", plain_path], check=True)
    check("a video with nothing still in it finds no webcam",
          (facecam.detect(plain_path) or {}).get("conf", "none"), "none")
    check("a file that cannot be read gives nothing, not an error",
          facecam.detect(os.path.join(scratch, "nope.mp4")), None)

    # The job passes what it found on to the render step.
    from studio import jobs
    job = {"source_path": corner_cam}
    job_box = jobs._facecam(job)
    check("the job finds the webcam for its clips", bool(job_box), True)
    check("the job keeps it on the job", "facecam" in job, True)
    check("the box is the right size", abs(job_box[2] - 300) <= 1 and abs(job_box[3] - 170) <= 1, True)
    check("a job with no video finds no webcam",
          jobs._facecam({"source_path": os.path.join(scratch, "nope.mp4")}), None)

    # A square webcam along one edge rather than tucked into a corner.
    square_cam = make_video("cam_sq.mp4", "color=c=0xC08050:size=360x355:rate=25", position="920:165")
    found = facecam.detect(square_cam)
    check("a square webcam along an edge is found", (found or {}).get("corner"), "right")
    check("it starts where the picture starts", abs((found or {}).get("x", 0) - 920) <= 3, True)
    check("it is as tall as the picture", abs((found or {}).get("h", 0) - 355) <= 6, True)

    # One frame may go to the AI; its rough answer is re-measured first.
    def ai_answer(looked, box=None):
        return lambda jpeg: {"looked": looked, "box": box}

    found = facecam.detect(square_cam, ask=ai_answer(True, (0.71, 0.22, 0.29, 0.44)))
    check("the box the AI suggests is put onto the borders", abs((found or {}).get("x", 0) - 920) <= 3, True)
    check("a rough box is corrected to the picture's real size", abs((found or {}).get("h", 0) - 355) <= 6, True)
    check("it is still sure of it", (found or {}).get("conf"), "high")
    check("the AI saying there is no webcam is believed",
          facecam.detect(square_cam, ask=ai_answer(True, None)), None)
    found = facecam.detect(square_cam, ask=ai_answer(True, (0.02, 0.02, 0.06, 0.06)))   # a box on nothing
    check("a box that lands on nothing is thrown away and the search carries on",
          abs((found or {}).get("x", 0) - 920) <= 3, True)
    found = facecam.detect(square_cam, ask=ai_answer(False))   # a text-only model
    check("a model that cannot look at pictures changes nothing",
          abs((found or {}).get("x", 0) - 920) <= 3, True)

    # Turning the model's one-line reply into a box.
    from unittest.mock import patch

    from studio import ai as ai_module
    from studio import brain
    with patch.object(ai_module, "see", return_value=("CAME x=71% y=20% w=29% h=38%", 0, 0)):
        parsed = brain.look_for_facecam(b"jpeg")
    check("the box in the model's answer is read",
          [round(value, 2) for value in (parsed["box"] or ())], [0.71, 0.20, 0.29, 0.38])
    with patch.object(ai_module, "see", return_value=("NO CAM", 0, 0)):
        check("'no cam' is read as no webcam", brain.look_for_facecam(b"jpeg"),
              {"looked": True, "box": None})
    with patch.object(ai_module, "see", return_value=("I am a text model.", 0, 0)):
        check("an answer that is neither is not believed", brain.look_for_facecam(b"jpeg")["looked"], False)

    # Layout: gameplay fills the screen, webcam picture sits in a corner,
    # and the heading must clear that picture.
    graph = render._filter("gameplay", 1920, [0, 0, 300, 170])
    check("the game fills the screen", "scale=1080:1920" in graph and "crop=1080:1920" in graph, True)
    check("the webcam is cropped out of the source", "crop=300:170:0:0" in graph, True)
    check("the webcam is put in the corner", "overlay=" in graph, True)
    without_cam = render._filter("gameplay", 1920, None)
    check("without a webcam the game simply fills the screen",
          "scale=1080:1920" in without_cam and "overlay=" not in without_cam, True)
    check("the layout is offered to the user", "gameplay" in render.LAYOUTS, True)
    picture_height = 380 * 376 / 363
    check("the heading goes below the webcam picture",
          render._hook_y("gameplay", 300, [0, 0, 363, 376]) > 26 + picture_height, True)
    check("another picture moves the heading with it",
          render._hook_y("gameplay", 300, [0, 0, 300, 170])
          < render._hook_y("gameplay", 300, [0, 0, 363, 376]), True)
    check("without a webcam the heading stays at the top", render._hook_y("crop", 300, None), 300)
finally:
    shutil.rmtree(scratch, ignore_errors=True)   # the pictures are big; do not leave them behind

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
