"""Editing a clip's post text without re-rendering the clip.

The AI can draft a fresh title, description and hashtags; the person can
overwrite them by hand; posting then uses the saved wording. The AI is
stubbed throughout, so no key or network is involved."""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

sys.path.insert(0, ".")

TRANSCRIPT = "no way he just hit that shot from across the whole map are you kidding me"
TIMED_WORDS = [
    {"w": word, "s": index * 0.5, "e": index * 0.5 + 0.4}
    for index, word in enumerate(TRANSCRIPT.split())
]
# Spoken after the clip ends, so it must never reach the AI prompt.
TIMED_WORDS.append({"w": "LATER", "s": 50.0, "e": 50.4})
AI_ANSWER = {
    "start": 0,
    "end": 0,
    "score": 70,
    "hook": "NO WAY",
    "title": "The shot nobody expected",
    "description": "He hits it from across the map. Visit www.example.com or ask @someone",
    "hashtags": ["#gaming", "clutch shot", "fps"],
    "reason": "r",
}


def verify(label, condition):
    if not condition:
        raise AssertionError(label)
    print(f"PASS {label}")


def http_error(call, status, fragment=""):
    """True when call raises HTTPException with this status and wording."""
    try:
        call()
    except HTTPException as exc:
        return exc.status_code == status and fragment.lower() in str(exc.detail).lower()
    return False


def exercise_ai_shapes(brain):
    """Every response shape providers use, plus the unusable ones."""
    with patch.object(brain, "ask_ai", return_value=([AI_ANSWER], "m", 10)) as ask:
        text = brain.post_text(TRANSCRIPT)
        verify(
            "the AI's answer becomes a title, description and hashtags",
            set(text) == {"title", "description", "hashtags"}
            and text["title"] == "The shot nobody expected",
        )
        verify(
            "links and @handles never reach the post text",
            "example.com" not in text["description"] and "@" not in text["description"],
        )
        verify("hashtags come back as plain words", text["hashtags"] == ["gaming", "clutchshot", "fps"])
        prompt = ask.call_args.args[0]
        verify(
            "what is said goes to the AI inside the transcript tags",
            TRANSCRIPT in prompt and "<transcript>" in prompt,
        )

    with patch.object(brain, "ask_ai", return_value=(AI_ANSWER, "m", 10)):
        verify(
            "a service that sends one clip instead of a list still works",
            brain.post_text(TRANSCRIPT)["title"] == AI_ANSWER["title"],
        )
        verify(
            "a hand-made clip also accepts one clip instead of a list",
            brain.describe(TRANSCRIPT)["title"] == AI_ANSWER["title"],
        )

    for unusable in ([], {}, [{"title": "", "description": ""}], ["just words"], None):
        with patch.object(brain, "ask_ai", return_value=(unusable, "m", 10)):
            try:
                brain.post_text(TRANSCRIPT)
                clear_error = False
            except RuntimeError as exc:
                clear_error = "usable" in str(exc)
            verify(f"an answer with nothing usable ({unusable!r}) is a clear error", clear_error)

    try:
        brain.post_text("too short")
        refused = False
    except ValueError:
        refused = True
    verify("a clip with almost no speech says so instead of asking the AI", refused)


def build_finished_job(auth, ctx, jobs):
    """One completed job holding one completed clip, files included."""
    owner = auth.local_user().id
    clip = {
        "id": "clip1",
        "start": 0.0,
        "end": 8.0,
        "status": "done",
        "hook": "NO WAY",
        "title": "Old title",
        "description": "Old words",
        "hashtags": ["old"],
        "score": 80,
        "version": 1,
        "file": "clip1.mp4",
    }
    with ctx.as_user(owner):
        job = jobs.create({"type": "file", "name": "Post text test"}, {}, enqueue=False)
        job.update(
            status="done", title="My stream", duration=60.0,
            width=1920, height=1080, clips=[clip],
        )
        jobs.save(job)
    folder = Path(job["dir"])
    (folder / "words.json").write_text(json.dumps(TIMED_WORDS), encoding="utf-8")
    (folder / "clips").mkdir(exist_ok=True)
    (folder / "clips" / "clip1.json").write_text(
        json.dumps({"title": "Old title", "score": 80}), encoding="utf-8"
    )
    return owner, job, clip, folder


def run(data_dir):
    os.environ.update(
        CLIPVAULT_STUDIO_DATA=data_dir, DATABASE_URL="", CLIPVAULT_STUDIO_ACCOUNTS="0"
    )
    from studio import auth, brain, ctx, db, jobs, posting, server

    db.init()
    try:
        exercise_ai_shapes(brain)
        owner, job, clip, folder = build_finished_job(auth, ctx, jobs)
        job_id = job["id"]

        with ctx.as_user(owner), patch.object(jobs._q, "put") as render_queue:
            with patch.object(brain, "ask_ai", return_value=([AI_ANSWER], "m", 10)) as ask:
                drafted = server.clip_write(job_id, "clip1")
            prompt = ask.call_args.args[0]
            verify(
                "Write again with AI sends only the words said in the clip",
                TRANSCRIPT in prompt and "LATER" not in prompt,
            )
            verify("the video's title goes along as context", "My stream" in prompt)
            verify("the new text comes back to the page", drafted["title"] == AI_ANSWER["title"])
            verify(
                "the new text is not saved until the person posts or saves",
                clip["title"] == "Old title",
            )
            verify("a stream with no game gets no game rules", "This stream is" not in prompt)

            job["game"] = "gta 6"
            with patch.object(brain, "ask_ai", return_value=([AI_ANSWER], "m", 10)) as ask:
                server.clip_write(job_id, "clip1")
            verify(
                "on a game stream, Write again with AI reads the same game rules",
                "This stream is Grand Theft Auto VI" in ask.call_args.args[0],
            )
            with patch.object(brain, "ask_ai", return_value=([AI_ANSWER], "m", 10)) as ask:
                brain.describe(TRANSCRIPT, game="gta 6")
            verify(
                "a hand-made clip reads the game rules the same way",
                "This stream is Grand Theft Auto VI" in ask.call_args.args[0],
            )
            job.pop("game")

            unavailable = RuntimeError("The AI is not set up on this server.")
            with patch.object(brain, "ask_ai", side_effect=unavailable):
                verify(
                    "no AI set up: a clear error, not a crash",
                    http_error(lambda: server.clip_write(job_id, "clip1"), 503, "not set up"),
                )

            server.clip_text(job_id, "clip1", {
                "title": "My own title",
                "description": "My own words",
                "hashtags": "#funny  gaming #fps",
            })
            verify(
                "the person's title and description are saved",
                clip["title"] == "My own title" and clip["description"] == "My own words",
            )
            verify("typed hashtags are saved as plain words", clip["hashtags"] == ["funny", "gaming", "fps"])
            verify(
                "saving the post text does not make the clip again",
                not render_queue.called and clip["status"] == "done" and clip["version"] == 1,
            )
            on_disk = json.loads((folder / "job.json").read_text(encoding="utf-8"))["clips"][0]
            verify(
                "the change is kept on disk",
                on_disk["title"] == "My own title"
                and on_disk["hashtags"] == ["funny", "gaming", "fps"],
            )
            sidecar = json.loads((folder / "clips" / "clip1.json").read_text(encoding="utf-8"))
            verify(
                "the copy next to the video file has the new text too",
                sidecar["title"] == "My own title" and sidecar["score"] == 80,
            )
            caption = posting._caption(clip, {"post_footer": ""})
            verify(
                "posting uses the saved text",
                "My own words" in caption and "#funny #gaming #fps" in caption,
            )

            server.clip_text(job_id, "clip1", {"title": "x" * 500})
            verify(
                "a very long title is cut to fit",
                len(clip["title"]) == 100 and clip["description"] == "My own words",
            )
            verify(
                "hashtags that are not words or a list are refused",
                http_error(
                    lambda: server.clip_text(job_id, "clip1", {"hashtags": {"a": 1}}),
                    400, "hashtags",
                ),
            )
            verify(
                "an unknown clip is not found",
                http_error(lambda: server.clip_text(job_id, "nope", {"title": "x"}), 404),
            )

            # Current clips carry their hashtags at the description's end.
            clip.update(
                description="Old words\n\n#old #tags",
                hashtags=["old", "tags"],
                hashtags_in_description=True,
            )
            server.clip_text(job_id, "clip1", {
                "description": "New words\n\n#old #tags",
                "hashtags": "new tags",
            })
            verify(
                "changed hashtags replace the line at the end of the description",
                clip["description"] == "New words\n\n#new #tags"
                and clip["hashtags"] == ["new", "tags"],
            )
            verify(
                "and are posted once, not twice",
                posting._caption(clip, {"post_footer": ""}).count("#new") == 1,
            )
            server.clip_text(job_id, "clip1", {"description": "Only words, from the AI"})
            verify(
                "a description without its tags gets them back at the end",
                clip["description"] == "Only words, from the AI\n\n#new #tags",
            )
            clip.pop("hashtags_in_description")

            server.rerender(job_id, "clip1", {"hashtags": "#one two"})
            verify("Save and re-make also keeps typed hashtags", clip["hashtags"] == ["one", "two"])

        with ctx.as_user("someone-else"):
            verify(
                "someone else cannot change this clip's text",
                http_error(
                    lambda: server.clip_text(job_id, "clip1", {"title": "hacked"}), 404
                ),
            )
            with patch.object(brain, "ask_ai", return_value=([AI_ANSWER], "m", 10)) as ask:
                verify(
                    "someone else cannot ask the AI about this clip",
                    http_error(lambda: server.clip_write(job_id, "clip1"), 404)
                    and not ask.called,
                )

        with ctx.as_user(owner), patch.object(
            brain, "ask_ai", return_value=([AI_ANSWER], "m", 10)
        ):
            throttled = any(
                http_error(lambda: server.clip_write(job_id, "clip1"), 429)
                for _ in range(21)
            )
            verify("asking the AI over and over is limited", throttled)
    finally:
        db.engine.dispose()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="pc-posttext-") as folder:
        run(folder)
