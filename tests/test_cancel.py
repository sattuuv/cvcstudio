"""Stopping a video part-way through making it.

A running video job should halt at its next pipeline step, keep any clip
that already finished, and refuse a second cancellation. Live recordings
use their own Stop control, so cancelling one this way must be refused.
"""
import os
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-cancel-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_VERIFY_EMAIL="0")
sys.path.insert(0, ".")

from studio import auth, ctx, db, jobs  # noqa: E402

db.init()
failures = []


def verify(label, actual, expected):
    matched = actual == expected
    suffix = "" if matched else f"   got {actual!r}"
    print(("PASS " if matched else "FAIL ") + label + suffix)
    if not matched:
        failures.append(label)


def outcome_of(action, refused_word, allowed_word):
    """Run an action and report, in words, whether it was allowed."""
    try:
        action()
    except ValueError:
        return refused_word
    return allowed_word


account, _ = auth._create("cancel@example.com", "C", password_hash="x")

with ctx.as_user(account.id):
    video = jobs.create(
        {"type": "url", "url": "https://www.youtube.com/watch?v=abcdefghijk", "name": "x"},
        {},
        enqueue=False,
    )
    video["status"] = "running"
    video["clips"] = [
        {"id": "c1", "status": "done"},
        {"id": "c2", "status": "rendering"},
        {"id": "c3", "status": "queued"},
    ]

    jobs.cancel(video)
    verify(
        "a video being made can be cancelled: it says so",
        (video["status"], video["error"], video["stage"]),
        ("error", jobs.CANCELLED, "Cancelled"),
    )
    verify(
        "finished clips stay; the rest are dropped",
        [clip["status"] for clip in video["clips"]],
        ["done", "dropped", "dropped"],
    )

    # The next pipeline step is where the cancellation takes effect.
    try:
        jobs._set(video, stage="Transcribing", progress=0.5)
        step_result = "kept going"
    except jobs.Cancelled:
        step_result = "stopped"
    verify("its work stops at the next step", step_result, "stopped")

    second_attempt = outcome_of(
        lambda: jobs.cancel(video), refused_word="refused", allowed_word="cancelled again"
    )
    verify("a video that is no longer being made can't be cancelled", second_attempt, "refused")

    # A worker finishing a moment after the cancel must not overwrite
    # "Cancelled" with "Done" (status changes are not exempt).
    try:
        jobs._set(video, status="done", stage="Done", progress=1.0)
        final_result = "overwritten"
    except jobs.Cancelled:
        final_result = "kept cancelled"
    verify("a late finish cannot overwrite the cancellation",
           (final_result, video["status"]), ("kept cancelled", "error"))

    # Asking again ("Clip anyway") is a fresh ask: the old cancellation
    # no longer applies, so the pipeline steps run again.
    jobs.enqueue(video)
    try:
        jobs._set(video, stage="Looking again")
        reask_result = "kept going"
    except jobs.Cancelled:
        reask_result = "stopped"
    verify("re-asking after a cancel runs again", reask_result, "kept going")
    jobs._q.remove(video["id"])

    # A video cancelled while waiting leaves the line at once, so no
    # worker ever starts it (and a re-ask cannot run it twice).
    waiting_video = jobs.create(
        {"type": "url", "url": "https://www.youtube.com/watch?v=abcdefghijk", "name": "y"},
        {},
        enqueue=True,
    )
    in_line = jobs._q.waiting()
    jobs.cancel(waiting_video)
    verify("a cancelled waiting video leaves the line",
           jobs._q.waiting(), in_line - 1)

    recording = jobs.create(
        {"type": "url", "url": "https://www.twitch.tv/x", "name": "x"},
        {},
        enqueue=False,
        kind="live",
    )
    recording["status"] = "running"
    live_attempt = outcome_of(
        lambda: jobs.cancel(recording), refused_word="refused", allowed_word="cancelled"
    )
    verify("a live recording is stopped with Stop, not cancelled", live_attempt, "refused")

print("ALL PASSED" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
