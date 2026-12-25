"""Removing things: clips, whole videos, creators and accounts, plus bulk removal and the zip
download of several clips. Runs in-process in an isolated data folder; nothing outside it is
touched."""
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-del-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
import sqlalchemy as sa  # noqa: E402

from studio import account, auth, config, creators, ctx, db, jobs  # noqa: E402

db.init()
problems = []


def verify(label, condition, extra=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {extra}" if extra else ""))
    if not condition:
        problems.append(label)


owner, _ = auth._create("a@example.com", "A", password_hash="x")
other_person, _ = auth._create("b@example.com", "B", password_hash="x")


def make_video(creator=None, clip_count=3, status="done"):
    """A finished video with dummy clip files on disk."""
    video = jobs.create({"type": "file", "path": "", "name": "v.mp4"}, {},
                        enqueue=False, creator=creator)
    clips_dir = Path(video["dir"]) / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    for index in range(clip_count):
        clip_id = f"clip{index + 1:02d}"
        for extension in ("mp4", "jpg", "ass", "json", "src.ts"):
            (clips_dir / f"{clip_id}.{extension}").write_bytes(b"x" * 1000)
        video["clips"].append({
            "id": clip_id, "status": "done", "file": f"{clip_id}.mp4", "cover": f"{clip_id}.jpg",
            "title": "Same title", "start": 0, "end": 10,
            "src": str(clips_dir / f"{clip_id}.src.ts"),
        })
    video["status"] = status
    jobs.save(video)
    return video


with ctx.as_user(owner.id):
    streamer = creators.create({"name": "Streamer"})
    first_video = make_video()
    creator_video = make_video(streamer["id"])
    busy_video = make_video(status="running")
    clips_dir = Path(first_video["dir"]) / "clips"
    whole_file = Path(first_video["dir"]) / "source.mp4"
    whole_file.write_bytes(b"v" * 1000)

    # Give two clips their own kept source piece, captions and post text.
    for clip_id in ("clip01", "clip02"):
        for suffix in (".src.mp4", ".ass", ".json"):
            (clips_dir / f"{clip_id}{suffix}").write_bytes(b"x" * 100)
        next(entry for entry in first_video["clips"] if entry["id"] == clip_id)["src"] = \
            str(clips_dir / f"{clip_id}.src.mp4")
    first_video["clips"][2]["src"] = str(whole_file)  # third clip was cut from the whole video
    jobs.save(first_video)

    verify("one clip is deleted with its files",
           account.delete_clip(first_video["id"], "clip01")
           and not (clips_dir / "clip01.mp4").exists()
           and len(jobs.get(first_video["id"])["clips"]) == 2)
    leftovers = sorted(item.name for item in clips_dir.iterdir() if item.name.startswith("clip01"))
    verify("...all of them: its source piece, captions and post text too",
           not leftovers, str(leftovers) if leftovers else "")
    verify("...and nothing of the other clips",
           all((clips_dir / f"clip02{suffix}").exists()
               for suffix in (".mp4", ".jpg", ".src.mp4", ".ass", ".json")))
    verify("deleting a clip made from the whole video never deletes the whole video",
           account.delete_clip(first_video["id"], "clip03")
           and whole_file.exists() and (clips_dir / "clip02.src.mp4").exists())

    # Put a fresh clip03 back so the zip and naming checks have three clips to work with.
    first_video["clips"].append({"id": "clip03", "status": "done", "file": "clip03.mp4",
                                 "cover": "clip03.jpg", "title": "Same title", "start": 0, "end": 10})
    for extension in ("mp4", "jpg"):
        (clips_dir / f"clip03.{extension}").write_bytes(b"x" * 1000)
    jobs.save(first_video)

    archive = account.zip_clips([(first_video["id"], "clip02"), (first_video["id"], "clip03"),
                                 (creator_video["id"], "clip01"), ("nope", "x")])
    member_names = zipfile.ZipFile(archive).namelist()
    videos = [name for name in member_names if name.endswith(".mp4")]
    verify("several clips download as one zip with distinct names",
           len(videos) == 3 and len(set(member_names)) == len(member_names)
           and "manifest.csv" in member_names, str(member_names))
    verify("a clip is saved under its title",
           account.clip_title_name({"title": "Kai's Epic Shootout – Got Him!", "hook": "X"}, "clip01")
           == "Kais Epic Shootout  Got Him",
           account.clip_title_name({"title": "Kai's Epic Shootout – Got Him!"}))
    verify("...or its hook, or its id when it has neither",
           (account.clip_title_name({"hook": "WOW"}, "clip02"),
            account.clip_title_name({}, "clip03"),
            account.clip_title_name({"title": "???"}, "clip04")) == ("WOW", "clip03", "clip04"))

    summary = account.delete_many(
        [first_video["id"], busy_video["id"]],
        [(creator_video["id"], "clip01"), (first_video["id"], "clip02")])
    verify("bulk delete removes videos and clips, leaves work in progress alone",
           summary == {"videos": 1, "clips": 1, "skipped": 1}, str(summary))
    verify("the deleted video's folder is gone", not Path(first_video["dir"]).exists())

# Ownership: none of the above is available to a different account.
with ctx.as_user(other_person.id):
    verify("someone else cannot delete my clip",
           not account.delete_clip(creator_video["id"], "clip02"))
    try:
        account.zip_clips([(creator_video["id"], "clip02")])
        blocked = False
    except ValueError:
        blocked = True
    verify("someone else cannot download my clips", blocked)
    verify("someone else cannot delete my creator",
           account.delete_creator(streamer["id"]) == {"ok": False})

with ctx.as_user(owner.id):
    summary = account.delete_creator(streamer["id"])
    verify("deleting a creator removes their videos and folder",
           summary["ok"] and summary["videos"] == 1
           and not jobs.get(creator_video["id"])
           and not creators.get(streamer["id"])
           and not creators.root(streamer["id"]).exists(),
           str(summary))
    try:
        account.delete_account(owner.id)
        blocked = False
    except account.Busy:
        blocked = True
    verify("an account with a video in progress is not deleted", blocked)
    finished = jobs.get(busy_video["id"])
    finished["status"] = "done"
    jobs.save(finished)

owner_folder = config.user_dir(owner.id)
from studio import posting  # noqa: E402

posting._posts.extend([
    {"id": "pa", "user": owner.id, "status": "scheduled", "due_at": 0},
    {"id": "pb", "user": other_person.id, "status": "scheduled", "due_at": 0},
])
verify("the account is deleted",
       account.delete_account(owner.id)["ok"]
       and auth.get_user(owner.id) is None and not owner_folder.exists())

with db.engine.connect() as connection:
    remaining = {
        table.name: connection.execute(
            sa.select(sa.func.count()).select_from(table).where(table.c.user_id == owner.id)
        ).scalar()
        for table in db.meta.sorted_tables if "user_id" in table.c
    }
verify("nothing of theirs is left in the database", not any(remaining.values()), str(remaining))
verify("the other account is untouched",
       auth.get_user(other_person.id) is not None and config.user_dir(other_person.id).exists())
verify("posts waiting for the deleted account are gone, the other account's stay",
       [entry["id"] for entry in posting._posts] == ["pb"]
       and "pa" not in posting._FILE.read_text(encoding="utf-8"))

rejoined, _ = auth._create("A@example.com", "A again", password_hash="x")
verify("the same email can sign up again afterwards, as a new account", rejoined.id != owner.id)

print("ALL PASSED" if not problems else f"{len(problems)} failed")
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if problems else 0)
