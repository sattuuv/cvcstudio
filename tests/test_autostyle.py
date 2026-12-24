"""Choosing a brand kit automatically for a whole video.

The AI is offered every ready-made look except the camera layout and must
answer with one of them. An off-list answer, malformed output, or an AI
failure falls back to the usual look rather than raising. A video created
with Auto starts on the usual look, adopts the pick once, and never
re-picks. The AI itself is replaced by a stub throughout.
"""
import io
import os
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-auto-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from PIL import Image  # noqa: E402

from studio import auth, autostyle, brain, ctx, db, jobs, templates  # noqa: E402

db.init()
failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


# Stub AI: captures each request and replies with whatever the test staged,
# or raises when the failure flag is set.
captured = {}


def stub_ai(prompt, schema=None, purpose="", **kwargs):
    captured.update(prompt=prompt, schema=schema, kw=kwargs)
    if captured.get("boom"):
        raise RuntimeError("busy")
    return captured["out"], "m", {}


brain.ask_ai = stub_ai

record(
    "every ready-made look but the cam one is on the AI's list",
    set(autostyle.choices()) == {item["id"] for item in templates.BUILTIN} - {"b-cam"},
)

captured["out"] = {"id": "b-podcast"}
record(
    "the AI's pick is taken",
    autostyle.pick('Two "friends" talk', "Some channel") == "b-podcast",
)
record(
    "...the title goes in without its quote marks",
    "Two 'friends' talk" in captured["prompt"],
)
record(
    "...and the AI may only answer with a look on the list",
    captured["schema"]["properties"]["id"]["enum"] == list(autostyle.choices()),
)

captured["out"] = {"id": "b-cam"}
record("a look that is not on the list is refused", autostyle.pick("x") is None)
captured["out"] = "nonsense"
record("nonsense is refused", autostyle.pick("x") is None)
captured["boom"] = True
record(
    "an AI that fails gives nothing, and never an error",
    autostyle.pick("x") is None,
)
captured["boom"] = False

# Thumbnail frames are tiled into one contact sheet; unreadable frames are
# skipped instead of breaking the sheet.
frame_buffer = io.BytesIO()
Image.new("RGB", (640, 360), (200, 80, 20)).save(frame_buffer, "JPEG")
contact_sheet = Image.open(
    io.BytesIO(autostyle._grid([frame_buffer.getvalue()] * 6 + [b"broken"]))
)
record(
    "frames are laid side by side in one picture, a broken one left out",
    contact_sheet.size == (4 * 320, 2 * 180),
)

captured["out"] = {"id": "b-hype"}
autostyle.pick("x", thumb=frame_buffer.getvalue())
sent_images = captured["kw"].get("images") or [(b"", "")]
record("the picture is sent with the question", sent_images[0][1] == "image/jpeg")

# End to end on real job records, still with the stubbed AI.
user, _ = auth._create("auto@example.com", "A", password_hash="x")
with ctx.as_user(user.id):
    auto_job = jobs.create(
        {"type": "url", "url": "https://x"}, {"template": "auto"}, enqueue=False
    )
    options = auto_job["options"]
    record(
        "an Auto video starts with the usual look",
        options["template"] == "auto"
        and options["auto_style"]
        and options["look"] == templates.pick(None)[1],
    )
    job_folder = jobs.job_dir(auto_job["id"]) if hasattr(jobs, "job_dir") else None
    jobs._auto_style(auto_job, options, job_folder or tempfile.mkdtemp())
    record(
        "...and gets the look the AI picked",
        options["template"] == "b-hype"
        and options["look"] == templates.pick("b-hype")[1]
        and options["auto_picked"] == "b-hype",
    )

    # A second run, even with a different staged answer, changes nothing.
    captured["out"] = {"id": "b-clean"}
    jobs._auto_style(auto_job, options, job_folder or tempfile.mkdtemp())
    record("...picked once only", options["template"] == "b-hype")

    failing_job = jobs.create(
        {"type": "url", "url": "https://y"}, {"template": "auto"}, enqueue=False
    )
    captured["boom"] = True
    jobs._auto_style(failing_job, failing_job["options"], tempfile.mkdtemp())
    record(
        "an AI that fails leaves the usual look",
        failing_job["options"]["look"] == templates.pick(None)[1]
        and failing_job["options"]["auto_picked"] == "default",
    )

    fixed_job = jobs.create(
        {"type": "url", "url": "https://z"}, {"template": "b-clean"}, enqueue=False
    )
    record(
        "a video with its own brand kit is never Auto",
        not fixed_job["options"].get("auto_style")
        and fixed_job["options"]["template"] == "b-clean",
    )

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
