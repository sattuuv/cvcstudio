"""Selective deletion: removing a video, a streamer, or stopping a recording
must leave everything that was not named in the request untouched.

This talks to the application modules directly and uses a fresh data
directory created just for the run.
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-keep-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import account, auth, config, creators, ctx, db, jobs, live, profiles  # noqa: E402

db.init()
failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


def make_video(owner_creator=None, clip_count=2):
    """Create a finished job with a source file and the given number of clips."""
    job = jobs.create(
        {"type": "file", "path": "", "name": "v.mp4"},
        {},
        enqueue=False,
        creator=owner_creator,
    )
    folder = Path(job["dir"])
    (folder / "clips").mkdir(parents=True, exist_ok=True)
    (folder / "source.mp4").write_bytes(b"v" * 5000)
    for number in range(1, clip_count + 1):
        clip_id = f"clip{number:02d}"
        for extension in ("mp4", "jpg"):
            (folder / "clips" / f"{clip_id}.{extension}").write_bytes(b"x" * 100)
        job["clips"].append(
            {
                "id": clip_id,
                "status": "done",
                "file": f"{clip_id}.mp4",
                "cover": f"{clip_id}.jpg",
                "title": "t",
                "start": 0,
                "end": 10,
            }
        )
    job.update(status="done", source_path=str(folder / "source.mp4"))
    jobs.save(job)
    return job


owner, _ = auth._create("keep@example.com", "Keep", password_hash="x")

with ctx.as_user(owner.id):
    # Removing the source video while retaining its clips.
    first = make_video()
    first_folder = Path(first["dir"])
    record("deleting a video but keeping its clips works", account.drop_video(first["id"]))
    remaining = jobs.get(first["id"])
    record("...the whole video file is gone", not (first_folder / "source.mp4").exists())
    record(
        "...the clips, their covers and the video's entry stay",
        remaining is not None
        and len(remaining["clips"]) == 2
        and all((first_folder / "clips" / f"clip0{i}.mp4").exists() for i in (1, 2)),
    )
    record("...and it says the video was deleted", remaining.get("video_deleted") is True)

    clipless = make_video(clip_count=0)
    record(
        "a video with no clips is simply deleted",
        account.drop_video(clipless["id"]) and jobs.get(clipless["id"]) is None,
    )

    whole = make_video()
    record(
        "deleting a video with its clips removes all of it",
        jobs.delete(whole["id"]) and not Path(whole["dir"]).exists(),
    )

    batch = [make_video(), make_video()]
    batch_result = account.delete_many([item["id"] for item in batch], [], keep_clips=True)
    record(
        "several videos at once can keep their clips",
        batch_result["videos"] == 2
        and all(jobs.get(item["id"]) and len(jobs.get(item["id"])["clips"]) == 2 for item in batch),
    )

    # Removing a streamer while moving their videos to the account library.
    moving_creator = creators.create({"name": "Moves"})
    moved_video = make_video(moving_creator["id"])
    previous_folder = Path(moved_video["dir"])
    creator_result = account.delete_creator(moving_creator["id"], keep_videos=True)
    relocated = jobs.get(moved_video["id"])
    record("deleting a streamer can keep their videos", creator_result["ok"] and relocated is not None)
    record(
        "...filed under no streamer, in the account's own videos",
        relocated["creator"] is None
        and Path(relocated["dir"]).parent == config.user_dir(owner.id) / "jobs",
    )
    record(
        "...with their clips and files moved along",
        all((Path(relocated["dir"]) / "clips" / f"clip0{i}.mp4").exists() for i in (1, 2))
        and not previous_folder.exists(),
    )
    record("...and the paths inside point at the new place", relocated["source_path"].startswith(relocated["dir"]))
    record("...and the streamer itself is gone", creators.get(moving_creator["id"]) is None)

    removed_creator = creators.create({"name": "Goes"})
    removed_video = make_video(removed_creator["id"])
    account.delete_creator(removed_creator["id"])
    record("deleting a streamer with their videos removes those too", jobs.get(removed_video["id"]) is None)

    # A manually stopped live stream stays skipped until it goes offline.
    skipped_creator = creators.create(
        {"name": "Skip", "channel": "https://kick.com/skipper", "auto_watch": True}
    )
    skipped_creator = creators.get(skipped_creator["id"])
    skipped_creator["skip_stream"] = True
    creators._write(skipped_creator)

    started_urls = []
    original_live_check, original_start = profiles.live_shared, live.start_session
    live.start_session = lambda creator, url: started_urls.append(url)
    profiles.live_shared = lambda platform, url: {"live": True}
    live._watch_one(creators.get(skipped_creator["id"]))
    record(
        "a stream that was stopped by hand isn't started again while it's still on",
        not started_urls and creators.get(skipped_creator["id"]).get("skip_stream"),
    )
    profiles.live_shared = lambda platform, url: {"live": False}
    live._watch_one(creators.get(skipped_creator["id"]))
    record(
        "...once they're offline, auto-record is back to normal",
        not creators.get(skipped_creator["id"]).get("skip_stream"),
    )
    profiles.live_shared, live.start_session = original_live_check, original_start

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
