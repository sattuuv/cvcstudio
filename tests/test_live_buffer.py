"""Buffer trimming must spare footage that a queued live clip still needs.

Regression background: queued clips once waited past the 20-minute buffer
window, their source pieces were deleted, and rendering then failed because
that part of the stream was gone. Pieces are now held until the clip has
copied what it needs.
"""

import os
import sys
import tempfile
import threading
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-livebuf-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import config, live  # noqa: E402


class Verdicts:
    def __init__(self):
        self.missed = []

    def expect_equal(self, label, actual, expected=True):
        passed = actual == expected
        suffix = "" if passed else f"   got {actual!r}"
        print(("PASS " if passed else "FAIL ") + label + suffix)
        if not passed:
            self.missed.append(label)


def build_buffer_folder():
    """Fifty minutes of stream as 300 ten-second pieces plus their index."""
    folder = Path(tempfile.mkdtemp(prefix="buf-"))
    index_lines = []
    for piece in range(300):
        (folder / f"s{piece:04d}.ts").write_bytes(b"x")
        index_lines.append(f"s{piece:04d}.ts,{piece * 10}.0,{piece * 10 + 10}.0")
    (folder / "p01.csv").write_text("\n".join(index_lines), encoding="utf-8")
    return folder


def bare_session(folder):
    """A Session with just the fields the segment scan touches."""
    session = live.Session.__new__(live.Session)
    session.lock = threading.RLock()
    session.buf = folder
    session.part = 1
    session.csv_seen = {}
    session.segments = []
    session.seg_clock = 0.0
    session.csv_end = {}
    session.listed = set()
    session.swept = 0.0
    session.fixed = {}
    session.settings = {"buffer_min": 20}
    session.job = {
        "clips": [{"id": "clip001", "start": 600.0, "end": 630.0, "status": "queued"}]
    }
    return session


def main():
    verdicts = Verdicts()
    folder = build_buffer_folder()
    session = bare_session(folder)

    session._scan_segments()
    verdicts.expect_equal(
        "a clip at minute 10 still waiting: its footage is kept past the 20-minute buffer",
        (folder / "s0060.ts").exists(),
    )
    verdicts.expect_equal(
        "footage from before it is trimmed as usual",
        (folder / "s0010.ts").exists(),
        False,
    )
    verdicts.expect_equal(
        "the last 20 minutes are kept",
        all((folder / f"s{piece:04d}.ts").exists() for piece in range(180, 300)),
    )

    # The clip now owns a copy, so the hold on the original pieces ends.
    session.job["clips"][0].update(status="rendering", src="clip001.src.ts")
    session._scan_segments()
    verdicts.expect_equal(
        "once the clip has its own copy, its footage is trimmed",
        (folder / "s0060.ts").exists(),
        False,
    )
    verdicts.expect_equal(
        "the last 20 minutes are still kept",
        (folder / "s0200.ts").exists(),
    )
    verdicts.expect_equal(
        "live clips are made by several workers",
        config.LIVE_RENDER_WORKERS >= 2,
    )

    print("ALL PASSED" if not verdicts.missed else f"{len(verdicts.missed)} FAILED")
    return 1 if verdicts.missed else 0


if __name__ == "__main__":
    sys.exit(main())
