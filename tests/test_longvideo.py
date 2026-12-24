"""Per-second loudness for very long audio must not allocate memory in
proportion to the whole recording. Purely local computation."""

import sys
import tracemalloc

import numpy as np

sys.path.insert(0, ".")

from studio import media  # noqa: E402

SAMPLES_PER_SECOND = 16000


class Verdicts:
    def __init__(self):
        self.missed = []

    def expect(self, label, condition, detail=""):
        print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
        if not condition:
            self.missed.append(label)


def reference_loudness(samples):
    """Straightforward whole-array calculation, used only as the yardstick."""
    whole_seconds = len(samples) // SAMPLES_PER_SECOND
    trimmed = samples[: whole_seconds * SAMPLES_PER_SECOND]
    per_second = trimmed.reshape(whole_seconds, SAMPLES_PER_SECOND).astype(np.float32) / 32768.0
    mean_square = (per_second ** 2).mean(axis=1)
    return (20 * np.log10(np.sqrt(mean_square + 1e-10))).astype(np.float32)


def synthetic_audio():
    """About 22 minutes of noise with varying level, plus a ragged tail."""
    generator = np.random.default_rng(1)
    length = SAMPLES_PER_SECOND * 1330 + 123
    scaled = generator.standard_normal(length) * generator.uniform(100, 9000, length)
    return scaled.astype(np.int16)


def main():
    verdicts = Verdicts()
    samples = synthetic_audio()
    measured = media.loudness_per_second(samples)
    expected = reference_loudness(samples)

    verdicts.expect(
        "the answer is the same as measuring all at once",
        len(measured) == 1330 and np.allclose(measured, expected, atol=1e-4),
        f"{len(measured)} {np.abs(measured - expected).max():.5f}",
    )
    verdicts.expect(
        "a piece boundary is not a seam",
        np.allclose(measured[595:605], expected[595:605], atol=1e-4),
    )
    verdicts.expect(
        "a very short sound still works",
        len(media.loudness_per_second(np.zeros(100, dtype=np.int16))) == 1,
    )
    verdicts.expect(
        "silence is very quiet",
        media.loudness_per_second(np.zeros(32000, dtype=np.int16))[0] < -90,
    )

    # Six hours of silence: a whole-array approach would need well over a
    # gigabyte of intermediates; the measured peak must stay modest.
    long_silence = np.zeros(SAMPLES_PER_SECOND * 21600, dtype=np.int16)
    tracemalloc.start()
    long_result = media.loudness_per_second(long_silence)
    peak_bytes = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    verdicts.expect(
        "a very long video is measured in a small amount of memory",
        len(long_result) == 21600 and peak_bytes < 200 * 1024 * 1024,
        f"{peak_bytes / 1e6:.0f} MB",
    )

    print("ALL PASSED" if not verdicts.missed else f"{len(verdicts.missed)} failed")
    return 1 if verdicts.missed else 0


if __name__ == "__main__":
    sys.exit(main())
