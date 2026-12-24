"""Guard rails keeping clip start/end ordered (Issue #115).

Each spot where the pair could cross or collapse is covered: fetched
sections that miss the clip, AI moments with end <= start, audio
alignment and extraction, live clamping, and the renderer itself.

In-process against a temporary data folder; ffmpeg and the network are
never invoked."""
import os
import shutil
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

_owned_data_dir = None
if not os.environ.get("CLIPVAULT_STUDIO_DATA"):
    _owned_data_dir = tempfile.mkdtemp(prefix="pc-clip-times-")
    os.environ["CLIPVAULT_STUDIO_DATA"] = _owned_data_dir

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from studio import brain, jobs, live, render  # noqa: E402

failures = []
CLIP_START, CLIP_END = 2102.71, 2132.71


def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(label)


def fetched_job(root):
    """A URL job whose clip section lands in root/clips."""
    (root / "clips").mkdir()
    section = root / "clips" / "c1.src.mp4"
    section.write_bytes(b"fake")
    job = {
        "id": "j1",
        "dir": str(root),
        "duration": 3600.0,
        "source": {"type": "url", "url": "https://example.com/v"},
        "options": {"quality": 720},
    }
    return job, section


def probe_result(duration):
    return {"duration": duration, "width": 1280, "height": 720}


def value_errors(call, spans):
    messages = []
    for start, end in spans:
        try:
            call(start, end)
        except ValueError as exc:
            messages.append(str(exc))
    return messages


try:
    # First fetch: section ends at 2096.71, before the clip even starts.
    with tempfile.TemporaryDirectory() as tmp:
        job, section = fetched_job(Path(tmp))
        clip = {"id": "c1", "start": CLIP_START, "end": CLIP_END, "status": "rendering"}
        patches = [
            mock.patch.object(jobs.media, "download_section", return_value=section),
            mock.patch.object(jobs.media, "extract_audio"),
            mock.patch.object(jobs.media, "load_audio", return_value=[0]),
            mock.patch.object(jobs.media, "find_offset", return_value=2076.71),
            mock.patch.object(jobs.media, "probe", return_value=probe_result(20.0)),
        ]
        with ExitStack() as stack:
            for patcher in patches:
                stack.enter_context(patcher)
            jobs._fetch_piece_once(job, clip, [0])
        verify(
            "short fetched section marks clip as error without inverting timestamps",
            clip["status"] == "error"
            and "came through" in (clip.get("error") or "")
            and (clip["start"], clip["end"]) == (CLIP_START, CLIP_END)
            and not section.exists(),
            repr(clip),
        )

    # Re-fetch: a too-short section raises and its file is removed.
    with tempfile.TemporaryDirectory() as tmp:
        job, section = fetched_job(Path(tmp))
        clip = {"id": "c1", "start": CLIP_START, "end": CLIP_END}
        raised = None
        with (
            mock.patch.object(jobs.media, "download_section", return_value=section),
            mock.patch.object(jobs.media, "probe", return_value=probe_result(4.0)),
        ):
            try:
                jobs._piece_again(job, clip)
            except RuntimeError as exc:
                raised = str(exc)
        verify(
            "re-fetched short section raises cleanly without mutating clip",
            bool(raised)
            and "does not cover this clip" in raised
            and (clip["start"], clip["end"]) == (CLIP_START, CLIP_END)
            and not section.exists(),
            f"{raised!r} {clip!r}",
        )

    # Renderer entry point rejects bad spans before touching disk/ffmpeg.
    with tempfile.TemporaryDirectory() as tmp:
        output_dir = Path(tmp) / "out"
        messages = value_errors(
            lambda start, end: render.render_clip(
                Path(tmp) / "src.mp4", output_dir, "c1",
                {"start": start, "end": end}, [], 1280, 720,
            ),
            ((2102.71, 2096.71), (10.0, 10.0)),
        )
        verify(
            "render_clip rejects inverted and zero-length spans before ffmpeg",
            len(messages) == 2
            and all("Invalid clip timestamps" in msg for msg in messages)
            and not output_dir.exists(),
            repr(messages),
        )

    # Audio extraction applies the same ordering rule.
    messages = value_errors(
        lambda start, end: jobs._clip_sound(Path("dummy.mp4"), start, end),
        ((20.0, 15.0), (15.0, 15.0)),
    )
    verify(
        "_clip_sound rejects inverted and zero-length audio ranges",
        len(messages) == 2
        and all("Invalid clip audio range" in msg for msg in messages),
        repr(messages),
    )

    # AI-judged moments with non-positive length are discarded.
    ai_moments = [
        {"start": 2102.71, "end": 2096.71, "score": 90, "reason": "inverted"},
        {"start": 100.0, "end": 100.0, "score": 80, "reason": "zero"},
        {"start": 110.0, "end": 135.0, "score": 85, "reason": "valid"},
    ]
    with mock.patch.object(brain, "ask_ai", return_value=(ai_moments, "test-model", 10)):
        moments, tokens_spent = brain.judge_signals([0.0] * 20, None, 100.0, 140.0)
    verify(
        "judge_signals drops AI moments with end <= start",
        tokens_spent == 10
        and len(moments) == 1
        and (moments[0]["start"], moments[0]["end"]) == (110.0, 135.0),
        repr(moments),
    )

    # Quiet-edge snapping that crosses endpoints falls back to the pick.
    listen_answer = {
        "start": 10.0,
        "end": 25.0,
        "language": "en",
        "spoken": "en",
        "phrases": [{"text": "hello world", "start": 10.2, "end": 24.5}],
        "hook": "",
        "payoff": "end",
        "payoff_end": 24.5,
    }
    with (
        mock.patch.object(brain, "can_listen", return_value=True),
        mock.patch.object(brain, "ask_ai", return_value=(listen_answer, "test-model", 5)),
        mock.patch.object(brain, "_quiet", side_effect=[20.0, 19.0]),
    ):
        listened = brain.listen((b"x", "audio/ogg"), [0] * 16000, 40.0, 10.0, 25.0, 15, 60)
    verify(
        "listen falls back to picked span when quiet snapping inverts endpoints",
        (listened["start"], listened["end"]) == (10.0, 25.0),
        repr(listened),
    )

    # Live clamping returns None for empty or inverted results.
    verify(
        "live _clip_span keeps valid spans and drops empty/inverted ones",
        live._clip_span({"start": 100, "end": 130}, 92, 138) == (100, 130)
        and live._clip_span({"start": 2102.71, "end": 2096.71}, 2000, 2200) is None
        and live._clip_span({"start": 100, "end": 130}, 135, 200) is None,
    )

    # The render worker errors the clip instead of calling the renderer.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "src.mp4"
        source.write_bytes(b"fake")
        clip = {"id": "c1", "start": 2102.71, "end": 2096.71, "status": "queued"}
        job = {
            "id": "j1",
            "creator": "test-creator",
            "dir": str(root),
            "source_path": str(source),
            "duration": 3000.0,
            "clips": [clip],
        }
        with (
            mock.patch.object(jobs, "save"),
            mock.patch.object(jobs.creators, "log"),
            mock.patch.object(jobs.render, "render_clip") as render_spy,
        ):
            jobs.render_one(job, clip, [])
        verify(
            "render_one marks inverted clip as error without calling render_clip",
            not render_spy.called
            and clip["status"] == "error"
            and "Invalid clip timestamps" in (clip.get("error") or ""),
            repr(clip),
        )
finally:
    if _owned_data_dir:
        shutil.rmtree(_owned_data_dir, ignore_errors=True)

print("\n" + (f"{len(failures)} failed" if failures else "All checks passed"))
sys.exit(1 if failures else 0)
