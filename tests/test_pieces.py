"""Rendering one clip in parallel pieces when processors are idle.

A clip drawn in pieces and joined must match the same clip drawn in a
single pass: equal duration and frame count, matching pictures at the
joins (where captions and the heading sit on the clip's own clock), and
sound intact. If a piece fails, rendering falls back to a single pass and
leaves no partial files. Real ffmpeg on synthetic media; no AI involved.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-pieces-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import media, render, templates  # noqa: E402

failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


# Sixteen seconds of synthetic picture and tone to cut a 12-second clip from.
source = Path(tempfile.mkdtemp(prefix="pc-pieces-src-")) / "s.mp4"
subprocess.run(
    [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440",
        "-t", "16",
        "-c:v", "libx264", "-preset", "ultrafast",
        "-c:a", "aac", str(source),
    ],
    check=True,
)
caption_words = [
    {"w": word, "s": 1.0 + index * 0.4, "e": 1.3 + index * 0.4}
    for index, word in enumerate(("no way he actually did that " * 4).split())
]
clip_spec = {
    "start": 2.0,
    "end": 14.0,
    "hook": "A heading for this test 😂",
    "look": templates.pick(None)[1],
    "captions": True,
}
output_folder = Path(tempfile.mkdtemp(prefix="pc-pieces-out-"))
render._qsv_ok = False  # force the encoder that every piece can share

# Wrap the piece renderer so the test can see how many pieces were asked for.
piece_counts = []
real_pieces = render._pieces


def counting_pieces(*args, **kwargs):
    piece_counts.append(args[7])
    return real_pieces(*args, **kwargs)


render._pieces = counting_pieces

render.spare_pieces = lambda: 1
single = render.render_clip(source, output_folder, "one", dict(clip_spec), caption_words, 640, 360)
record("a busy computer draws a clip in one go", not piece_counts)

render.spare_pieces = lambda: 3
joined = render.render_clip(source, output_folder, "three", dict(clip_spec), caption_words, 640, 360)
record("idle processors: it is drawn in 3 pieces", piece_counts == [3], piece_counts)


def count_frames(path):
    probe = subprocess.run(
        [
            "ffprobe", "-v", "error", "-count_frames",
            "-select_streams", "v:0",
            "-show_entries", "stream=nb_read_frames",
            "-of", "csv=p=0", str(path),
        ],
        capture_output=True,
        text=True,
    )
    return int(probe.stdout.strip() or 0)


single_path = output_folder / single["file"]
joined_path = output_folder / joined["file"]
single_duration = media.probe(single_path)["duration"]
joined_duration = media.probe(joined_path)["duration"]
record(
    "...as long as the one drawn in one go",
    abs(single_duration - joined_duration) < 0.1,
    (single_duration, joined_duration),
)
record(
    "...with the same number of frames",
    count_frames(single_path) == count_frames(joined_path),
    (count_frames(single_path), count_frames(joined_path)),
)
record("...and its sound", media.probe(joined_path).get("has_audio", True))


def picture_similarity(at_seconds):
    """PSNR between the two renders at one instant; 99 stands in for identical."""
    comparison = subprocess.run(
        [
            "ffmpeg", "-v", "info",
            "-ss", f"{at_seconds:.3f}", "-i", str(single_path),
            "-ss", f"{at_seconds:.3f}", "-i", str(joined_path),
            "-frames:v", "1", "-lavfi", "psnr", "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    averages = [token for token in comparison.stderr.split() if token.startswith("average:")]
    value = averages[-1].split(":")[1] if averages else "0"
    return 99.0 if value == "inf" else float(value)


# Sample either side of both joins, plus the middle and the ends.
similarities = [picture_similarity(moment) for moment in (0.5, 3.95, 4.05, 7.95, 8.05, 11.0)]
record(
    "...the same picture throughout, at the joins too",
    min(similarities) > 30,
    similarities,
)


def broken_pieces(*args, **kwargs):
    raise RuntimeError("a piece failed")


render._pieces = broken_pieces
fallback = render.render_clip(source, output_folder, "again", dict(clip_spec), caption_words, 640, 360)
record(
    "a failed piece: drawn in one go instead",
    (output_folder / fallback["file"]).is_file()
    and count_frames(output_folder / fallback["file"]) == count_frames(single_path),
)
record("...and no pieces are left behind", not list(output_folder.glob("*.p*.mp4")))

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
