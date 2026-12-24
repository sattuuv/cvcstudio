"""Frozen stretches in a stream (ad slates, break screens) must be detected
so clips are not cut from them. Synthetic videos are generated locally with
ffmpeg inside a scratch data folder."""

import os
import subprocess
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-static-")
sys.path.insert(0, ".")

from studio import quality  # noqa: E402


class Verdicts:
    def __init__(self):
        self.missed = []

    def expect_equal(self, label, actual, expected=True):
        passed = expected(actual) if callable(expected) else actual == expected
        suffix = "" if passed else f"   got {actual!r}"
        print(("PASS " if passed else "FAIL ") + label + suffix)
        if not passed:
            self.missed.append(label)


def data_path(filename):
    return os.path.join(os.environ["CLIPVAULT_STUDIO_DATA"], filename)


def render_video(arguments, destination):
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", *arguments, destination],
        check=True,
    )


def make_moving_then_frozen(destination):
    """Four seconds of moving test pattern, then ten seconds of grey."""
    render_video(
        [
            "-f", "lavfi", "-i", "testsrc2=size=320x568:rate=15:d=4",
            "-f", "lavfi", "-i", "color=c=gray:size=320x568:rate=15:d=10",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map", "[v]",
            "-c:v", "libx264", "-preset", "ultrafast",
        ],
        destination,
    )


def make_never_moving(destination):
    render_video(
        [
            "-f", "lavfi", "-i", "color=c=gray:size=320x568:rate=15:d=12",
            "-c:v", "libx264", "-preset", "ultrafast",
        ],
        destination,
    )


def main():
    verdicts = Verdicts()

    mixed_path = data_path("with_slate.mp4")
    make_moving_then_frozen(mixed_path)
    frozen_ranges = quality.static_ranges(mixed_path, bucket=1.0)
    verdicts.expect_equal(
        "the frozen screen is found",
        any(end - start >= 6 for start, end in frozen_ranges),
        True,
    )
    verdicts.expect_equal(
        "the moving picture is not",
        any(start < 2 and end > 3 for start, end in frozen_ranges),
        False,
    )
    verdicts.expect_equal(
        "a clip inside the slate is mostly static",
        quality.static_overlap(5.0, 14.0, frozen_ranges) > 8.0,
    )
    verdicts.expect_equal(
        "a clip on the gameplay is not",
        quality.static_overlap(0.0, 3.0, frozen_ranges) < 1.0,
    )

    still_path = data_path("still.mp4")
    make_never_moving(still_path)
    verdicts.expect_equal(
        "a video that never moves is one long stretch",
        len(quality.static_ranges(still_path, bucket=1.0)) == 1,
    )

    # An unreadable file yields an empty result rather than aborting a job.
    verdicts.expect_equal(
        "a file that cannot be read gives nothing, not an error",
        quality.static_ranges(data_path("nope.mp4")),
        [],
    )

    # The feature exists but stays off unless someone turns it on.
    from studio import config

    verdicts.expect_equal("the static skip is off by default", config.SKIP_STATIC, False)
    verdicts.expect_equal(
        "the threshold can still be set",
        config.STATIC_THRESHOLD > 0,
        True,
    )

    print("ALL PASSED" if not verdicts.missed else f"{len(verdicts.missed)} FAILED")
    return 1 if verdicts.missed else 0


if __name__ == "__main__":
    sys.exit(main())
