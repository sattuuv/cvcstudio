"""The posting schedule: entries grouped by day, rescheduled, sent immediately, queued for a chosen
moment, and only ever visible to or changeable by their owner. Runs in-process in an isolated data
folder; nothing is actually posted."""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-sched-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import accounts, auth, creators, ctx, db, jobs, posting  # noqa: E402

db.init()
problems = []
DAY = 86400


def verify(label, condition, extra=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {extra}" if extra else ""))
    if not condition:
        problems.append(label)


def is_refused(action, *args):
    try:
        action(*args)
    except ValueError:
        return True
    return False


owner, _ = auth._create("a@example.com", "A", password_hash="x")
stranger, _ = auth._create("b@example.com", "B", password_hash="x")

with ctx.as_user(owner.id):
    streamer = creators.create({"name": "Streamer"})
    video = jobs.create({"type": "file", "path": "", "name": "v.mp4"}, {},
                        enqueue=False, creator=streamer["id"])
    (Path(video["dir"]) / "clips").mkdir(parents=True, exist_ok=True)
    for index in range(3):
        number = index + 1
        video["clips"].append({
            "id": f"clip0{number}", "status": "done", "file": f"clip0{number}.mp4",
            "cover": f"clip0{number}.jpg", "title": f"Clip {number}", "start": 0, "end": 10,
        })
    video["status"] = "done"
    jobs.save(video)
    for account_id, platform in (("acc_yt", "youtube"), ("acc_ig", "instagram"), ("acc_tt", "tiktok")):
        accounts._put({"id": account_id, "platform": platform,
                       "name": platform.title() + " channel", "added": time.time()})

    chosen_time = time.time() + 2 * DAY
    queued = posting.enqueue(video, video["clips"][0], ["acc_yt", "acc_ig", "acc_tt"], at=chosen_time)
    verify("a clip is queued for all three platforms at the time picked",
           len(queued) == 3 and all(abs(entry["due_at"] - chosen_time) < 1 for entry in queued))
    unplanned = posting.enqueue(video, video["clips"][1], ["acc_yt"])
    verify("without a time it still takes the next free slot",
           len(unplanned) == 1 and unplanned[0]["due_at"] >= time.time() - 1)
    verify("a time in the past is refused",
           is_refused(posting.enqueue, video, video["clips"][2], ["acc_yt"], False, time.time() - 3600))
    verify("a time more than a year ahead is refused",
           is_refused(posting.enqueue, video, video["clips"][2], ["acc_yt"], False, time.time() + 400 * DAY))
    verify("a time that is not a number is refused",
           is_refused(posting.enqueue, video, video["clips"][2], ["acc_yt"], False, "tomorrow"))

    week = posting.schedule(time.time() - DAY, time.time() + 7 * DAY)
    rows = week["posts"]
    verify("the week shows every post, by platform",
           sorted(row["platform"] for row in rows) == ["instagram", "tiktok", "youtube", "youtube"],
           str([row["platform"] for row in rows]))
    verify("...in time order", [row["at"] for row in rows] == sorted(row["at"] for row in rows))
    verify("...with creator name and clip cover",
           all(row["creator_name"] == "Streamer" and row["cover"].startswith(f"/media/{video['id']}/")
               for row in rows))
    verify("...and never the owner's id", all("user" not in row for row in rows))
    verify("the schedule lists the connected accounts",
           sorted(entry["platform"] for entry in week["accounts"]) == ["instagram", "tiktok", "youtube"])
    verify("a week with nothing in it is empty",
           posting.schedule(time.time() + 30 * DAY, time.time() + 37 * DAY)["posts"] == [])
    verify("more than two months at once is refused",
           is_refused(posting.schedule, time.time(), time.time() + 90 * DAY))

    def queued_for(platform):
        return next(entry for entry in queued if entry["platform"] == platform)

    youtube_post = queued_for("youtube")
    new_time = time.time() + 5 * DAY
    moved = posting.move(youtube_post["id"], new_time)
    verify("a waiting post moves to a new day",
           abs(moved["due_at"] - new_time) < 1 and abs(moved["at"] - new_time) < 1)
    clip_card = jobs.get(video["id"])["clips"][0]
    verify("...and the clip card shows the new time",
           abs(clip_card["posts"][youtube_post["id"]]["due_at"] - new_time) < 1)
    verify("moving into the past is refused",
           is_refused(posting.move, youtube_post["id"], time.time() - 600))

    instagram_post = queued_for("instagram")
    posting.post_now(instagram_post["id"])
    verify("Post now makes a waiting post due straight away, even if paused",
           instagram_post["due_at"] <= time.time() and instagram_post["now"])

    tiktok_post = queued_for("tiktok")
    posting.cancel(tiktok_post["id"])
    verify("a cancelled post cannot be moved",
           is_refused(posting.move, tiktok_post["id"], time.time() + DAY))
    verify("...or posted now", is_refused(posting.post_now, tiktok_post["id"]))

    # Queueing the same clip for that account again, then retrying the
    # cancelled record too, would post it twice: the retry is refused.
    requeued = posting.enqueue(video, video["clips"][0], ["acc_tt"], at=time.time() + DAY)
    verify("a cancelled clip can be queued for the account again", len(requeued) == 1)
    verify("...but then the old cancelled post cannot also be retried",
           is_refused(posting.retry, tiktok_post["id"]))

    youtube_post["status"] = "posted"
    youtube_post["posted_at"] = time.time() - 3600
    week = posting.schedule(time.time() - DAY, time.time() + 7 * DAY)
    shown = next(row for row in week["posts"] if row["id"] == youtube_post["id"])
    verify("a posted post is shown on the day it went out",
           abs(shown["at"] - youtube_post["posted_at"]) < 1)
    verify("a posted post cannot be moved",
           is_refused(posting.move, youtube_post["id"], time.time() + DAY))
    leftover_id = unplanned[0]["id"]

# Another account must neither see nor touch any of it.
with ctx.as_user(stranger.id):
    verify("someone else sees none of my posts",
           posting.schedule(time.time() - 30 * DAY, time.time() + 30 * DAY)["posts"] == [])
    verify("someone else cannot move my post",
           is_refused(posting.move, leftover_id, time.time() + DAY))
    verify("...or post it now", is_refused(posting.post_now, leftover_id))
    verify("...or cancel it", is_refused(posting.cancel, leftover_id))

print("\nall passed" if not problems else f"\n{len(problems)} failed: {problems}")
sys.exit(1 if problems else 0)
