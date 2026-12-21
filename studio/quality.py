"""Finding the seconds that are not worth clipping: ad breaks and slates.

Streams carry stitched-in commercials, and a "be right back" screen can
sit exactly where the good moment should be. A clip taken from either is
worthless, so those stretches are mapped once for the whole video and
clips are checked against the map before they are kept.

The measurement is deliberately simple. ffmpeg blends each frame with the
one before it in "difference" mode and reports the average brightness of
the result: how much the picture changed, as one number per frame. On
real captures that number separates the two cases with room to spare --

    ad slate / frozen screen    ~0.19
    gameplay                    ~1.6 to 2.5

-- so no text recognition, no reference picture and no model is needed.
One caution for anyone retuning the threshold: the number is a luma
value on the usual 0-255 scale, so it is only comparable for ordinary
8-bit video. Material with a deeper luma range would report larger
differences for the same movement and would need its own threshold.
"""
from __future__ import annotations

import re
import statistics
import subprocess
from pathlib import Path

from . import config

__all__ = ["motion_map", "static_ranges", "static_overlap"]

_FFMPEG = "ffmpeg"

# The two lines ffmpeg's metadata printer emits per frame: when the frame
# is, then how much it differs from the one before it.
_PTS = re.compile(r"pts_time:([0-9.]+)")
_YAVG = re.compile(r"lavfi\.signalstats\.YAVG=([0-9.]+)")

# A long video is read end to end, so the allowance is generous; it only
# exists so a wedged ffmpeg cannot hold a job forever.
_READ_TIMEOUT = 900


def _read_differences(path) -> list:
    """(time, difference) for every frame of the video, or [] if unreadable.

    Any failure -- ffmpeg missing, the file gone, a timeout -- gives an
    empty list rather than an error: not knowing where the slates are
    must never stop a job, it just means nothing is skipped.
    """
    command = [
        _FFMPEG, "-hide_banner", "-loglevel", "error",
        "-i", str(path),
        "-vf", "tblend=all_mode=difference,signalstats,metadata=print:file=-",
        "-an", "-f", "null", "-",
    ]
    try:
        proc = subprocess.run(command, capture_output=True, text=True,
                              timeout=_READ_TIMEOUT)
    except Exception:  # noqa: BLE001 - see above: never stop a job
        return []

    readings = []
    at = 0.0
    for line in (proc.stdout or "").splitlines():
        stamp = _PTS.search(line)
        if stamp:
            at = float(stamp.group(1))
            continue
        average = _YAVG.search(line)
        if average:
            readings.append((at, float(average.group(1))))
    if len(readings) > 1:
        # The first blended frame is measured against black, so it says
        # how bright the opening frame is, not how much anything moved.
        readings = readings[1:]
    return readings


def motion_map(path: str | Path, bucket: float = 2.0) -> list[tuple[float, float]]:
    """(time, motion) for every bucket of the video, or [] if it cannot be read.

    Motion is the mean luma difference between consecutive frames,
    averaged over each `bucket`-second stretch: near zero for a frozen
    screen, high for anything actually moving. Buckets with no frames
    (a gap in the recording) simply do not appear.
    """
    grouped: dict[int, list[float]] = {}
    for moment, difference in _read_differences(path):
        grouped.setdefault(int(moment / bucket), []).append(difference)
    return [(index * bucket, statistics.fmean(values))
            for index, values in sorted(grouped.items())]


def static_ranges(path: str | Path, bucket: float = 2.0,
                  threshold: float | None = None,
                  min_seconds: float | None = None) -> list[tuple[float, float]]:
    """The stretches that look like an ad break, a slate or a frozen screen.

    A stretch is a run of buckets whose motion stays under `threshold`
    (the configured one unless given), kept only when it lasts at least
    `min_seconds` -- a brief pause in the action is not a slate. Each
    stretch is (start, end) in seconds; the end is where motion picks
    up again, or the end of the last quiet bucket.
    """
    if threshold is None:
        threshold = config.STATIC_THRESHOLD
    if min_seconds is None:
        min_seconds = config.STATIC_MIN_SECONDS

    pairs = motion_map(path, bucket)
    runs: list[tuple[float, float]] = []
    quiet_since = None
    for moment, motion in pairs:
        if motion < threshold:
            if quiet_since is None:
                quiet_since = moment
        elif quiet_since is not None:
            runs.append((quiet_since, moment))
            quiet_since = None
    if quiet_since is not None:
        runs.append((quiet_since, pairs[-1][0] + bucket))
    return [(start, end) for start, end in runs
            if end - start >= min_seconds]


def static_overlap(start: float, end: float,
                   ranges: list[tuple[float, float]]) -> float:
    """How much of a clip (in seconds) sits inside a static stretch.

    The caller decides what share is too much; this only measures.
    """
    inside = 0.0
    for range_start, range_end in ranges:
        overlap = min(range_end, end) - max(range_start, start)
        if overlap > 0:
            inside += overlap
    return inside
