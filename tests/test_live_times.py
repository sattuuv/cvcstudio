"""Where each buffered piece sits on the stream's own clock.

Reconnects can drop pieces from a Twitch recording. Summing piece lengths
instead of trusting ffmpeg's timestamps let the buffer drift behind the
clock clips use, so a moment still present looked long gone and clipping
failed with "no longer in the buffer".

Direct code tests in a fresh data directory; nothing is recorded and no
network is used."""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-times-")
sys.path.insert(0, ".")
from studio import live  # noqa: E402

failures = []


def verify(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    suffix = "" if passed else f"   got {actual!r}"
    print(("PASS " if passed else "FAIL ") + label + suffix)
    if not passed:
        failures.append(label)


def make_session(buffer_minutes=10):
    folder = tempfile.mkdtemp(prefix="pc-times-live-")
    job = {
        "title": "a stream",
        "uploader": "someone",
        "dir": folder,
        "creator": "",
        "ai": {},
        "source": {"url": "", "name": "a stream"},
    }
    return live.Session(job, {"sleep": 0, "buffer_min": buffer_minutes})


def add_pieces(sess, spans, part=1):
    """Write segment files plus the csv rows ffmpeg would have listed."""
    rows = []
    base = len(sess.segments)
    for offset, (start, end) in enumerate(spans):
        filename = f"p{part:02d}_{base + offset:05d}.ts"
        (sess.buf / filename).write_bytes(b"x")
        rows.append(f"{filename},{start},{end}")
    listing = sess.buf / f"p{part:02d}.csv"
    previous = listing.read_text(encoding="utf-8") if listing.exists() else ""
    listing.write_text(previous + "\n".join(rows) + "\n", encoding="utf-8")
    sess.part = max(sess.part, part)
    sess._scan_segments()


def spans_of(sess):
    return [(start, end) for _name, start, end in sess.segments]


# ffmpeg's written times win over a running total of durations.
sess = make_session()
add_pieces(sess, [(0, 6), (6, 12), (12, 18)])
verify("a piece keeps the time it was written with", spans_of(sess), [(0, 6), (6, 12), (12, 18)])
verify("the clock is the end of the last piece", sess.seg_clock, 18)

# Losing a stretch on reconnect must not pull later pieces earlier.
sess = make_session()
add_pieces(sess, [(0, 6), (6, 12)])
add_pieces(sess, [(18, 24), (24, 30)])  # six seconds vanished while reconnecting
verify("a gap leaves the real times alone", spans_of(sess)[-2:], [(18, 24), (24, 30)])
verify("the clock follows the stream, not the pieces", sess.seg_clock, 30)
add_pieces(sess, [(7200, 7206), (7206, 7212)])  # stream clock leapt hours ahead (opening ad)
verify(
    "a jump of the stream's own clock is not taken for hours of lost pieces",
    spans_of(sess)[-2:],
    [(30, 36), (36, 42)],
)

# The lookup that broke on a real stream: buffer times include the gap.
sess = make_session()
add_pieces(sess, [(0, 6), (6, 12), (12, 18), (30, 36), (36, 42), (42, 48)])
want_start, want_end = 32.0, 47.0
nearby = [
    seg for seg in sess.segments
    if seg[2] > want_start - live.PAD and seg[1] < want_end + live.PAD
]
verify("an old moment is still found in the buffer", bool(nearby), True)
verify(
    "it starts at the moment asked for",
    [seg[1] for seg in nearby if seg[1] <= want_start < seg[2]],
    [30.0],
)

# Retention is measured on stream time; a piece ending at the edge stays.
sess = make_session(buffer_minutes=10)
add_pieces(sess, [(i * 6, i * 6 + 6) for i in range(102)])  # 10m12s of stream
verify("pieces older than the buffer are dropped", [a for _n, a, _b in sess.segments][:2], [6.0, 12.0])

# A fresh ffmpeg run restarts its listing at zero and needs shifting back.
sess = make_session()
add_pieces(sess, [(0, 6), (6, 12)])
add_pieces(sess, [(0.0, 6.0), (6.0, 12.0)], part=2)
verify(
    "a list that begins again at zero is shifted",
    spans_of(sess),
    [(0, 6), (6, 12), (12, 18), (18, 24)],
)

# A listing that already continues the clock must not be shifted again.
sess = make_session()
add_pieces(sess, [(0, 6), (6, 12)])
add_pieces(sess, [(12.0, 18.0), (18.0, 24.0)], part=2)
verify(
    "a list that carries on is not shifted twice",
    spans_of(sess),
    [(0, 6), (6, 12), (12, 18), (18, 24)],
)

# Restart recovery rebuilds one ordered clock from what is on disk.
job_folder = tempfile.mkdtemp(prefix="pc-times-recover-")
buffer_dir = Path(job_folder) / "buffer"
buffer_dir.mkdir(parents=True)
for name in ("p01_00000.ts", "p01_00001.ts", "p02_00000.ts"):
    (buffer_dir / name).write_bytes(b"x")
(buffer_dir / "p01.csv").write_text("p01_00000.ts,700,706\np01_00001.ts,706,712\n", encoding="utf-8")
(buffer_dir / "p02.csv").write_text("p02_00000.ts,0,6\n", encoding="utf-8")
recovered_job = {
    "title": "a stream",
    "uploader": "someone",
    "dir": job_folder,
    "creator": "",
    "ai": {},
    "clips": [],
    "source": {"url": "", "name": "a stream"},
}
sess = live.Session(recovered_job, {"buffer_min": 10})
live._pieces_on_disk(sess)
verify(
    "a recovered recording puts its pieces back on one clock, in order",
    spans_of(sess),
    [(0, 6), (6, 12), (12, 18)],
)

# Hand-requested clips stop at the end of the picture, not the audio.
for sample_seconds, label in (
    (300, "a hand clip ends where the picture ends, not where the sound is"),
    (120, "a hand clip is unaffected when the picture is up to date"),
):
    sess = make_session()
    sess.samples = live.SR * sample_seconds
    sess.seg_clock = 120.0
    sess.clip_last(30)
    verify(label, sess.manual[-1], {"start": 90.0, "end": 120.0})

# A clip whose payoff was never recorded is dropped rather than trimmed
# to the sliver that arrived (once producing an 18 KB, 0.7s clip).
verify(
    "a clip inside the recorded picture is left alone",
    live._clip_span({"start": 100, "end": 130}, 92, 138),
    (100, 130),
)
verify(
    "a clip a hair past the picture ends where the picture does",
    live._clip_span({"start": 100, "end": 130}, 92, 129.4),
    (100, 129.4),
)
verify(
    "a clip whose end was never recorded is not cut at all",
    live._clip_span({"start": 100, "end": 130}, 92, 106.5),
    None,
)

# Unlisted pieces are useless to clips and only fill the buffer.
sess = make_session()
add_pieces(sess, [(0, 6)])
stale = sess.buf / "p01_00009.ts"
stale.write_bytes(b"x" * 32)
long_ago = time.time() - 300
os.utime(stale, (long_ago, long_ago))
in_progress = sess.buf / "p01_00010.ts"
in_progress.write_bytes(b"x")
sess.swept = 0
sess._scan_segments()
verify("a piece with no line in ffmpeg's list is removed", stale.exists(), False)
verify("a piece still being written stays", in_progress.exists(), True)
verify("a piece a clip uses stays", (sess.buf / "p01_00000.ts").exists(), True)

print("\n" + (f"{len(failures)} failed" if failures else "All checks passed"))
sys.exit(1 if failures else 0)
