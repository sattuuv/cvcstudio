"""Caption preference plumbing, from creator setting down to subtitle events.

A creator-level choice is inherited by new jobs (live ones included), a job
may override it, and older saved clips without the preference still render
captions. Toggling a clip off must keep its heading, skip every caption
processing step, and retain the cached prepared words so toggling back on
reuses them. Non-boolean preferences are refused by both entry points.
"""

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

sys.path.insert(0, ".")

SPOKEN = [{"w": "spoken", "s": 1.0, "e": 1.5}]
PREPARED = [{"w": "polished", "s": 1.0, "e": 1.5}]


def check(label, condition):
    if not condition:
        raise AssertionError(label)
    print(f"PASS {label}")


def subtitle_has(ass_text, style, text=""):
    return any(
        line.startswith("Dialogue: ") and f",{style}," in line and text in line
        for line in ass_text.splitlines()
    )


def refused_as_caption_value(call):
    try:
        call()
    except HTTPException as error:
        return error.status_code == 400 and "captions" in str(error.detail).lower()
    return False


def latest_subtitles(encode_mock):
    return next(arg for arg in encode_mock.call_args.args
                if isinstance(arg, str) and "[Events]" in arg)


def run(data_dir):
    os.environ.update(CLIPVAULT_STUDIO_DATA=data_dir, DATABASE_URL="",
                      CLIPVAULT_STUDIO_ACCOUNTS="0")
    from studio import auth, brain, creators, ctx, db, jobs, render, roman, server

    db.init()
    try:
        owner_id = auth.local_user().id
        source = {"type": "file", "name": "Caption test"}
        clip = {"id": "clip1", "start": 0.0, "end": 4.0, "status": "done",
                "hook": "KEEP THE HOOK", "title": "A clip", "description": "",
                "hashtags": [], "score": 95}

        with ctx.as_user(owner_id):
            creator = creators.create({"name": "Caption test creator", "captions": False})
            inherited = jobs.create(source, {}, enqueue=False, creator=creator["id"])
            live_job = jobs.create(source, {}, enqueue=False,
                                   creator=creator["id"], kind="live")
            overridden = jobs.create(source, {"captions": True}, enqueue=False,
                                     creator=creator["id"])
            check("videos and live jobs inherit the creator's caption preference",
                  inherited["options"]["captions"] is False
                  and live_job["options"]["captions"] is False)
            check("a job can override its creator's caption preference",
                  overridden["options"]["captions"] is True)

            job = jobs.create(source, {}, enqueue=False)
            check("the default is to show captions", job["options"]["captions"] is True)

            # Simulate a clip saved before the preference existed; the source
            # video is still on disk, so the clip can be rendered again.
            job["options"].pop("captions")
            job.update(status="done", source_path=str(Path(data_dir) / "source.mp4"),
                       width=1920, height=1080, duration=4.0, clips=[clip])
            jobs.save(job)
            (Path(data_dir) / "source.mp4").write_bytes(b"x")

        with (ctx.as_user(owner_id),
              patch.object(render, "_render_in", return_value={"file": "clip1.mp4"}) as encode,
              patch.object(brain, "english_captions", return_value=PREPARED) as prepare,
              patch.object(roman, "words", wraps=roman.words) as romanize,
              patch.object(jobs._q, "put") as queue):
            jobs.render_one(job, clip, SPOKEN)
            ass = latest_subtitles(encode)
            check("an older saved clip still renders spoken captions",
                  clip["status"] == "done" and subtitle_has(ass, "Cap", "POLISHED"))
            check("caption preparation is cached for the clip",
                  prepare.call_count == 1 and clip["fixed_words"] == PREPARED)

            for bad_value in ("false", 0, None):
                check(f"the clip editor and creator settings reject {bad_value!r} as a caption preference",
                      refused_as_caption_value(
                          lambda: server.rerender(job["id"], clip["id"],
                                                  {"captions": bad_value}))
                      and refused_as_caption_value(
                          lambda: server.new_creator({"name": "Invalid",
                                                      "captions": bad_value})))
            check("invalid caption changes do not queue a render", not queue.called)

            prepare.reset_mock()
            romanize.reset_mock()
            reply = server.rerender(job["id"], clip["id"], {"captions": False})
            check("the clip editor can turn captions off",
                  reply["clips"][0]["captions"] is False)
            check("turning captions off queues the clip for rendering",
                  queue.call_args.args[0] == ("clip", job["id"], clip["id"]))

            jobs.render_one(job, clip, SPOKEN)
            ass = latest_subtitles(encode)
            check("turning off captions keeps the hook and skips caption processing",
                  clip["status"] == "done"
                  and not subtitle_has(ass, "Cap")
                  and subtitle_has(ass, "Hook", "KEEP THE HOOK")
                  and not prepare.called and not romanize.called)

            saved_clip = json.loads(
                (Path(job["dir"]) / "job.json").read_text(encoding="utf-8"))["clips"][0]
            check("the saved clip retains both the preference and the cached words",
                  saved_clip["captions"] is False and saved_clip["fixed_words"] == PREPARED)

            reply = server.rerender(job["id"], clip["id"], {"captions": True})
            check("the clip editor can turn captions back on",
                  reply["clips"][0]["captions"] is True)
            jobs.render_one(job, clip, SPOKEN)
            check("turning captions back on uses the cached words",
                  clip["status"] == "done"
                  and subtitle_has(latest_subtitles(encode), "Cap", "POLISHED")
                  and not prepare.called)

            # Even handed spoken words directly, the renderer obeys the switch.
            render.render_clip(Path(data_dir) / "source.mp4", Path(data_dir) / "clips",
                               "direct", dict(clip, captions=False), SPOKEN, 1920, 1080)
            ass = latest_subtitles(encode)
            check("the renderer honors captions off even when it receives spoken words",
                  not subtitle_has(ass, "Cap")
                  and subtitle_has(ass, "Hook", "KEEP THE HOOK"))
    finally:
        db.engine.dispose()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="pc-captions-") as data:
        run(data)
