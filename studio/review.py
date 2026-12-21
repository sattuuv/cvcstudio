"""Contact sheets from the live recording buffer, for the buffered quality review.

The review in live.py judges a stretch of stream from pictures as well as
words. This module turns that stretch into a handful of JPEG sheets: small
frames in a grid, each with the second it came from printed above it, so the
model reading them can line a picture up with the transcript.

Frames are pulled one at a time from the buffer pieces rather than by
cutting a clip first. That matters when the recording has a gap, or the
stream changes size halfway through: a missing piece costs one frame, and
every other frame keeps the time printed on it instead of everything after
the gap sliding earlier.
"""
import io
import math
import subprocess

from PIL import Image, ImageDraw, ImageFont

from . import media

__all__ = ["W", "H", "LABEL", "COLS", "ROWS", "MAX_FRAMES", "sheets"]

# One frame on a sheet, and the strip above it that carries its second.
W, H, LABEL = 320, 180, 24
# Twenty frames a sheet: enough context per picture, still large enough
# each that a model can actually see what is in them.
COLS, ROWS = 4, 5
# A hard cap, so a very long stretch at a fine step cannot turn into an
# unbounded number of ffmpeg calls (and a very large AI bill).
MAX_FRAMES = 100

# The sheet behind the frames: near-black, so the white second labels and
# the pictures themselves stand out whatever the stream looked like.
_BACKING = "#121214"
_JPEG_QUALITY = 85
# How close to the end of a piece a frame may be asked for. The last
# fraction of a piece often has no complete frame left to give.
_TAIL_GUARD = 0.2


def _frame(piece, at):
    """One frame of a buffer piece, `at` seconds into it, or None.

    None covers every way this can fail -- ffmpeg missing, the piece gone,
    a short or empty read -- because the caller only cares how many frames
    it managed to collect, not why one is missing.
    """
    # Seek after the input, not before it: these pieces are short and may
    # hold a single keyframe, so a fast seek to the middle finds nothing.
    # Reading from the start and discarding up to `at` always lands.
    command = [
        "ffmpeg", "-nostdin", "-v", "error",
        "-i", piece.name,
        "-ss", f"{max(0.0, at):.2f}",
        "-frames:v", "1",
        # Fit inside the tile without stretching, then pad the leftover
        # space evenly so every frame on a sheet is the same size.
        "-vf", (f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
                f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2"),
        "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
    ]
    try:
        # Run inside the buffer folder and pass only the file's name: on
        # Windows a very deep folder path can be too long for ffmpeg to
        # open, while a short relative name always works.
        done = subprocess.run(
            command, cwd=piece.parent, capture_output=True, timeout=30,
            creationflags=media.NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    raw = done.stdout
    if len(raw) != W * H * 3:      # anything but exactly one RGB frame
        return None
    return Image.frombytes("RGB", (W, H), raw)


def _sample_times(start, end, step):
    """The seconds to take frames at: from `start`, every `step`, before `end`."""
    times = []
    moment = float(start)
    while moment < end and len(times) < MAX_FRAMES:
        times.append(moment)
        moment += step
    return times


def _collect(segments, times, shift):
    """(second, picture) for each sampled second whose frame could be read.

    `segments` are (file, start, end) on the buffer pieces' own clock.
    `shift` is how far that clock sits behind the transcript's, so the
    second kept with each picture is the transcript second -- the one
    printed on the sheet -- while the frame itself is read from the
    matching place in its piece.
    """
    collected = []
    for moment in times:
        on_pieces = moment - shift
        piece = next(
            (seg for seg in segments if seg[1] <= on_pieces < seg[2]), None)
        if piece is None:          # a gap in the recording: no picture
            continue
        path, piece_start, piece_end = piece
        offset = min(on_pieces - piece_start,
                     piece_end - piece_start - _TAIL_GUARD)
        picture = _frame(path, offset)
        if picture is not None:
            collected.append((moment, picture))
    return collected


def _sheet(group, font):
    """One JPEG sheet holding up to COLS * ROWS labelled frames."""
    rows = math.ceil(len(group) / COLS)
    canvas = Image.new("RGB", (COLS * W, rows * (H + LABEL)), _BACKING)
    pen = ImageDraw.Draw(canvas)
    for index, (moment, picture) in enumerate(group):
        left = (index % COLS) * W
        top = (index // COLS) * (H + LABEL)
        pen.text((left + 6, top + 2), f"{moment:.0f}s",
                 font=font, fill="white")
        canvas.paste(picture, (left, top + LABEL))
    buffer = io.BytesIO()
    canvas.save(buffer, format="JPEG", quality=_JPEG_QUALITY)
    return buffer.getvalue()


def sheets(segments, start, end, step, shift=0.0, need=0.6):
    """JPEG contact sheets of the stretch `start` to `end`, a frame every `step` seconds.

    `segments` are (file, start, end) on the video pieces' clock; `shift`
    is how far that clock is behind the transcript's (as last measured), so
    the second printed on a frame lines up with the transcript, give or
    take a few seconds on a very long stream.

    Raises ValueError when less than `need` (a share from 0 to 1) of the
    frames could be read: a review must never pass judgement on pictures
    it did not actually see.
    """
    wanted = _sample_times(start, end, step)
    frames = _collect(segments, wanted, shift)
    if not frames or len(frames) < need * len(wanted):
        raise ValueError(
            "Not enough of the video could be read for a visual review.")
    font = ImageFont.load_default(size=18)
    per_sheet = COLS * ROWS
    return [
        _sheet(frames[first:first + per_sheet], font)
        for first in range(0, len(frames), per_sheet)
    ]
