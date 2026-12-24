"""Buffered quality review of live recordings.

Off by default. When a creator switches it on, whole batches of the stream
are judged with pictures and words, a clip needs both the first look and
the close check to approve it, and the usual triggers (loudness jumps,
trigger phrases, forced clips) must not make clips on their own. Retries,
busy-AI handling, Stop, switching off mid-review and footage retention are
all exercised, finishing with real contact sheets from real ffmpeg pieces.
"""
import io
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
scratch_dir = Path(tempfile.mkdtemp(prefix="pc-review-"))
os.environ.update(CLIPVAULT_STUDIO_DATA=str(scratch_dir / "data"), DATABASE_URL="",
    CLIPVAULT_STUDIO_ACCOUNTS="0", CLIPVAULT_STUDIO_FETCH_MODEL="0",
    CLIPVAULT_STUDIO_UPDATE_CHECK="0")
sys.path.insert(0, ".")
from PIL import Image
from studio import ai, auth, brain, config, creators, ctx, db, jobs, live, review
problems = []

def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + ("" if condition else f"   {detail}"))
    if not condition:
        problems.append(label)


db.init()
with ctx.as_user(auth.local_user().id):
    # Settings: off by default, batch length clamped, focus saved.
    verify("the review is off by default", creators.DEFAULTS["live_review"] is False)
    verify("the batch length stays within 10 to 15 minutes",
        creators._clean({"live_review_min": 1})["live_review_min"] == 10 and
        creators._clean({"live_review_min": 90})["live_review_min"] == 15)
    creator_row = creators.create({"name": "Review", "live_review": True, "min_len": 30,
        "max_len": 60, "min_score": 80, "live_per_hour": 2, "trigger_words": "clip that",
        "live_review_focus": "boss fights"})
    verify("the settings are saved", creator_row["live_review"] is True and
        creator_row["live_review_focus"] == "boss fights")

    def make_session(**settings):
        job_row = jobs.create({"type": "file", "name": "Live", "url": ""}, {}, enqueue=False,
            creator=creator_row["id"], kind="live")
        job_row.update(title="A stream", uploader="Someone", ai={})
        s = live.Session(job_row, creators.get(creator_row["id"]))
        s.settings.update(settings)
        return s
    review_windows = []
    s = make_session()
    s._ask_ai = lambda window=None, why=None: review_windows.append(window)
    s.t_done = s.seg_clock = 599
    s._review_step()
    # When a batch becomes due, overlaps, and Stop.
    verify("nothing is reviewed before a whole batch", not review_windows)
    s.t_done = s.seg_clock = 600
    s._review_step()
    verify("the first batch is the first ten minutes", review_windows[-1:] == [(0.0, 600)],
        review_windows)
    s._review_done(600)
    s.t_done = s.seg_clock = 1200
    s._review_step()
    verify("the next batch starts a minute early", review_windows[-1] == (540, 1200),
        review_windows)
    asked_count = len(review_windows)
    s.ai_busy = 1.0
    s._review_step()
    verify("one review at a time", len(review_windows) == asked_count)
    s.ai_busy, s.t_done, s.seg_clock = (0.0, 1200, 1150)
    s._review_step()
    verify("the review waits for the picture to catch up with the sound",
        len(review_windows) == asked_count)
    s._review_done(1200)
    s.ended, s.t_done = (True, 1300)
    s._review_step()
    verify("when the stream ends, what is left is reviewed", review_windows[-1] == (1140, 1300),
        review_windows)
    asked_count = len(review_windows)
    s.user_stopped = True
    s._review_step()
    verify("Stop starts no further review", len(review_windows) == asked_count)
    s = make_session()
    s.spike, s.said = ({"t": 5, "why": "x"}, {"t": 5, "why": "x"})
    s._triggers([{"w": "clip", "s": 50, "e": 51}, {"w": "that", "s": 51, "e": 52}])
    s._review_step()
    # With review on, the old triggers start nothing.
    verify("jumps, 'clip it' and your phrases start nothing", not s.manual and s.spike is None and
        (s.said is None))
    s = make_session(buffer_min=5)
    s.seg_clock = 1000.0
    # Unreviewed footage is held past the buffer length, but not forever.
    verify("footage not reviewed yet is kept past the buffer length", s._keep_from() <= -60,
        s._keep_from())
    s.seg_clock = 10000.0
    verify("but not for ever", s._keep_from() == 10000 - 300 - 1200, s._keep_from())
    s.settings["live_review"] = False
    verify("with the review off the buffer is trimmed as before", s._keep_from() == 10000 - 300,
        s._keep_from())
    good_moment = {"start": 120, "end": 165, "score": 92, "hook": "What a save",
        "title": "A surprising save", "reason": "payoff"}

    def stub_answers(value):
        brain.ask_ai = lambda *a, **k: (value, "m", 7)
    saved_ask = brain.ask_ai

    def first_pass(value):
        stub_answers(value)
        return brain.review_buffer([], 0, 600, [b'j'], "t", "u", 30, 60, 80)[0]
    # Judging: what the first look and the close check accept or refuse.
    verify("a strong moment of the right length is picked", (first_pass([good_moment]) or
        {}).get("end") == 165)
    for name, change_set in (("a weak moment", {"score": 79}), ("a moment past the batch",
        {"end": 640}), ("too long a moment", {"end": 200}), ("too short a moment", {"end": 130}),
        ("a time that is not a number", {"start": "nan"}), ("a moment without a heading",
        {"hook": ""})):
        verify(name + " is left out", first_pass([dict(good_moment, **change_set)]) is None)
    verify("an empty answer picks nothing", first_pass([]) is None)
    for name, value in (("'true' as text", [{"approved": "true", "score": 99}]), ("a low score",
        [{"approved": True, "score": 50}]), ("no answer", [])):
        stub_answers(value)
        verify(f'the close check refuses {name}', brain.check_buffer_clip([], good_moment, [b'j'],
            min_score=80)[0]["approved"] is False)
    sent_prompts = []
    brain.ask_ai = lambda prompt, *a, **k: (sent_prompts.append((prompt, k)), ([], "m", 1))[1]
    brain.review_buffer([], 0, 600, [b'one', b'two'], focus=("boss fights " * 30, "campaign wish"),
        taken=[{"start": 100, "end": 130}])
    verify("the pictures and what to look for reach the AI",
        len(sent_prompts[0][1]["images"]) == 2 and "boss fights" in sent_prompts[0][0])
    verify("a long wish does not push out the campaign's", "campaign wish" in sent_prompts[0][0])
    verify("the AI is told what is already clipped", "100 to 130" in sent_prompts[0][0])
    stub_answers([dict(good_moment, score=99), dict(good_moment, start=300, end=345)])
    picked = brain.review_buffer([], 0, 600, [b'j'], min_len=30, usable=lambda s, e: s > 200)[0]
    verify("when the best moment is taken, the next one is picked", picked and
        picked["start"] == 300, picked)
    brain.ask_ai = saved_ask
    saved_hooks = (review.sheets, brain.review_buffer, brain.check_buffer_clip)
    review.sheets = lambda *a, **k: [b'j']
    tidy_moment = brain._tidy(good_moment, 120, 165)
    config.ai_ready = lambda: True

    def run_review(pick, verdict=None, error=None, prepare=None):
        s = make_session()
        s.seg_clock, made_clips = (600.0, [])
        s._add_clip = made_clips.append
        if prepare:
            prepare(s)

        def look_once(*a, **k):
            if error:
                raise error
            return (dict(pick) if pick else None, 1)
        brain.review_buffer = look_once
        brain.check_buffer_clip = lambda *a, **k: (verdict or {"approved": True, "score": 88,
            "reason": "ok"}, 1)
        s._review_check(0, 600)
        return (s, made_clips)
    s, made_clips = run_review(tidy_moment)
    # A whole review: two approvals, failures, limits, Stop.
    verify("two approvals make one clip, with the lower score", len(made_clips) == 1 and
        made_clips[0]["score"] == 88 and made_clips[0]["reviewed"] and (s.review_end == 600))
    s, made_clips = run_review(None)
    verify("no moment, no clip, and the batch is done", not made_clips and s.review_end == 600)
    _, made_clips = run_review(tidy_moment, {"approved": False, "score": 20, "reason": "an ad"})
    verify("a no from the close check means no clip", not made_clips)
    s, made_clips = run_review(tidy_moment, error=RuntimeError("AI unavailable"))
    verify("a failed review makes no clip and is tried again", not made_clips and
        s.review_end == 0 and (s.review_tries == 1) and (s.review_after > 0))
    s._review_check(0, 600)
    s._review_check(0, 600)
    verify("after three failures the batch is let go", s.review_end == 600 and s.review_tries == 0)
    s, _ = run_review(tidy_moment, error=RuntimeError("x"), prepare=lambda s: setattr(s, "ended",
        True))
    verify("at the end of a stream a failed batch is not waited for", s.review_end == 600)
    _, made_clips = run_review(tidy_moment, prepare=lambda s: s.job.update(clips=[dict(tidy_moment,
        status="done")]))
    verify("a moment already clipped is not clipped again", not made_clips)
    two_clips = [dict(tidy_moment, start=900, end=930, reviewed=True, status="done",
        made_at=live.time.time())] * 2
    _, made_clips = run_review(tidy_moment, prepare=lambda s: s.job.update(clips=list(two_clips)))
    verify("the clips-per-hour limit holds", not made_clips)
    _, made_clips = run_review(tidy_moment, prepare=lambda s: setattr(s, "user_stopped", True))
    verify("nothing is added after Stop", not made_clips)
    s = make_session()
    s.t_done, s.seg_clock, s.ended, s.review_after = (700, 700, True, live.time.time() + 999)
    retry_windows = []
    s._ask_ai = lambda window=None, why=None: retry_windows.append(window)
    s._review_step()
    # A failed batch is retried at once when the stream ends.
    verify("a batch waiting to be retried is tried at once when the stream ends",
        retry_windows == [(0.0, 600)] and s._review_left(), retry_windows)

    def counted_review(close_errors):
        s = make_session()
        s.seg_clock, call_log, made_clips = (600.0, [], [])
        s._add_clip = made_clips.append
        brain.review_buffer = lambda *a, **k: (call_log.append("first"), (dict(tidy_moment), 1))[1]

        def close_check(*a, **k):
            call_log.append("close")
            if close_errors:
                raise close_errors.pop(0)
            return ({"approved": True, "score": 90, "reason": "ok"}, 1)
        brain.check_buffer_clip = close_check
        return (s, call_log, made_clips)
    s, call_log, made_clips = counted_review([RuntimeError("503")])
    s._review_check(0, 600)
    s._review_check(0, 600)
    # Retries without re-paying, busy AI, Stop and switching off.
    verify("a failed close check is retried without paying for the first look again",
        call_log == ["first", "close", "close"] and len(made_clips) == 1, call_log)
    s, call_log, made_clips = counted_review([ai.Busy("busy")] * 5)
    for _ in range(5):
        s._review_check(0, 600)
    verify("a busy AI on this machine does not use up the tries", s.review_end == 0 and
        s.review_tries == 0)
    s._review_check(0, 600)
    verify("and the batch is clipped once there is room", len(made_clips) == 1 and
        s.review_end == 600)
    s, call_log, made_clips = counted_review([])
    brain.review_buffer = lambda *a, **k: (setattr(s, "user_stopped", True), (dict(tidy_moment),
        1))[1]
    s._review_check(0, 600)
    verify("Stop during the first look means no close check and no clip",
        "close" not in call_log and (not made_clips))
    s, call_log, made_clips = counted_review([])
    s.review_end = 1300

    def toggled_review(*a, **k):
        s.review_gen += 1
        return (dict(tidy_moment), 1)
    brain.review_buffer = toggled_review
    s._review_check(0, 600)
    verify("a check from before the review was switched off is thrown away", not made_clips and
        s.review_end == 1300)
    s._review_done(600)
    verify("reviewed time never goes backwards", s.review_end == 1300)
    s, call_log, made_clips = counted_review([])
    held_review_ends = []
    s._add_clip = lambda c: held_review_ends.append(s.review_end)
    s._review_check(0, 600)
    verify("the clip is queued before its batch's footage is let go", held_review_ends == [0.0] and
        s.review_end == 600, held_review_ends)
    s = make_session(max_len=180)
    review_windows = []
    s._ask_ai = lambda window=None, why=None: review_windows.append(window)
    s.review_end, s.t_done, s.seg_clock = (600, 1200, 1200)
    s._review_step()
    verify("long clips get a longer overlap", review_windows == [(420, 1200)], review_windows)
    s.ended, s.t_done, review_windows[:] = (True, 700, [])
    s._review_step(busy=True)
    s.pending = bytearray(live.SR * 10)
    s._review_step()
    verify("the last batch waits for all the speech to be written", not review_windows)
    s = make_session(buffer_min=1, max_len=60)
    locked_file = scratch_dir / "locked.ts"
    locked_file.write_bytes(b'x')
    s.segments, s.seg_clock, s.review_end = ([(locked_file, 0.0, 6.0)], 900.0, 900.0)
    saved_unlink = Path.unlink

    def locked_unlink(self, *a, **k):
        if self.name == "locked.ts":
            raise PermissionError("in use")
        return saved_unlink(self, *a, **k)
    Path.unlink = locked_unlink
    s._scan_segments()
    Path.unlink = saved_unlink
    verify("a piece being read is kept for a later pass", len(s.segments) == 1 and
        locked_file.exists())
    free_file = scratch_dir / "free.ts"
    free_file.write_bytes(b'x')
    s.segments, s.seg_clock = ([(locked_file, 0.0, 6.0), (free_file, 6.0, 12.0)], 900.0)
    Path.unlink = locked_unlink
    s._scan_segments()
    Path.unlink = saved_unlink
    verify("and it does not stop the others being trimmed",
        [p[0] for p in s.segments] == [locked_file] and (not free_file.exists()))
    s.settings["live_review"] = False
    s.segments = [(locked_file, 0.0, 6.0)]
    Path.unlink = locked_unlink
    try:
        s._scan_segments()
        raised_error = False
    except PermissionError:
        raised_error = True
    Path.unlink = saved_unlink
    verify("with the review off, trimming behaves exactly as before", raised_error and
        (not s.segments))
    s, call_log, made_clips = counted_review([ai.Busy("busy")] * 3)
    drawn_batches = []
    review.sheets = lambda *a, **k: (drawn_batches.append(a[1:3]), [b'j'])[1]
    for _ in range(4):
        s._review_check(0, 600)
    verify("pictures are made once however often a batch waits", len(drawn_batches) == 2 and
        len(made_clips) == 1, drawn_batches)
    review.sheets = lambda *a, **k: [b'j']
    s, call_log, made_clips = counted_review([])
    brain.check_buffer_clip = lambda *a, **k: (call_log.append("close"), ({"approved": False,
        "score": 1, "reason": "no"}, 1))[1]
    s._review_check(0, 600)
    s._review_check(540, 1200)
    verify("a moment turned down is not checked a second time", call_log.count("close") == 1,
        call_log)
    s = make_session()
    s.review_end = 600
    s._save_state()
    verify("where the review had got to is saved for a restart",
        s.job["live_state"]["review_end"] == 600)
    review.sheets, brain.review_buffer, brain.check_buffer_clip = saved_hooks
    piece_rows = []
    for piece_index, (piece_size, piece_rate) in enumerate((("320x180", 10), ("640x360", 20))):
        piece_file = scratch_dir / f'p01_{piece_index:05d}.ts'
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
            f'testsrc2=size={piece_size}:rate={piece_rate}:duration=6', "-c:v", "libx264",
            "-preset", "ultrafast", "-f", "mpegts", str(piece_file)], check=True)
        piece_rows.append((piece_file, piece_index * 6.0, (piece_index + 1) * 6.0))
    picked = review.sheets(piece_rows, 0, 12, 2)
    sheet_image = Image.open(io.BytesIO(picked[0]))
    # Real contact sheets from real ffmpeg pieces.
    verify("frames are read across a change of size", len(picked) == 1 and
        sheet_image.size == (1280, 408), sheet_image.size)
    picked = review.sheets(piece_rows, 0, 12, 0.5)
    verify("many frames go on several sheets", len(picked) == 2, len(picked))
    picked = review.sheets(piece_rows, 5.98, 12, 6, need=1.0)
    verify("a time at the very end of a piece still gives a picture", len(picked) == 1)
    picked = review.sheets(piece_rows, 100, 112, 2, shift=100)
    verify("the difference between the sound and picture clocks is allowed for", len(picked) == 1)
    try:
        review.sheets(piece_rows, 0, 60, 2)
        verify("missing footage fails the review", False)
    except ValueError:
        verify("missing footage fails the review", True)
print("ALL PASSED" if not problems else f'{len(problems)} FAILED')
sys.exit(1 if problems else 0)
