"""A campaign queueing its own clips for posting.

Clips at or above the campaign's minimum score are queued to the accounts
it names: the first immediately, later ones spaced by its gap (subject to
its daily cap). This applies to plain uploads and streamer videos alike,
each clip is queued only once, and turning auto-post off — or removing
every account — queues nothing. Nothing is actually posted here.
"""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-ap-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import accounts, auth, creators, ctx, db, jobs, posting  # noqa: E402

db.init()
failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


def finished_video(campaign_key="", creator_id=None, scores=(90, 85, 40, 95)):
    """A done job carrying one finished clip per score, in order."""
    entry = jobs.create(
        {"type": "file", "path": "", "name": "v.mp4"},
        {"campaign": campaign_key},
        enqueue=False,
        creator=creator_id,
    )
    (Path(entry["dir"]) / "clips").mkdir(parents=True, exist_ok=True)
    for index, score in enumerate(scores):
        entry["clips"].append(
            {
                "id": f"clip0{index + 1}",
                "status": "done",
                "file": f"clip0{index + 1}.mp4",
                "cover": "x.jpg",
                "title": f"Clip {index + 1}",
                "score": score,
                "start": 0,
                "end": 10,
            }
        )
    entry["status"] = "done"
    jobs.save(entry)
    return entry


def queued_for(entry):
    return [post for post in posting._mine() if post["job"] == entry["id"]]


user, _ = auth._create("ap@example.com", "AP", password_hash="x")
with ctx.as_user(user.id):
    accounts._put(
        {
            "id": "acc_ig",
            "platform": "instagram",
            "name": "@brandclips",
            "added": time.time(),
        }
    )
    campaign, _ = creators.lib_add({"name": "Brand deal"})
    creators.lib_edit(
        campaign["key"],
        {
            "ready": True,
            "autopost": {
                "on": True,
                "accounts": ["acc_ig"],
                "min_score": 80,
                "gap_min": 300,
                "cap": 6,
            },
        },
    )
    campaign = creators.campaign(None, campaign["key"])
    settings = campaign["autopost"]
    record(
        "a campaign keeps its auto-post settings, tidied",
        (settings["on"], settings["min_score"], settings["gap_min"], settings["cap"])
        == (True, 80, 300, 6),
    )

    upload = finished_video(campaign["key"])
    record(
        "an upload with no streamer still belongs to the campaign",
        upload["campaign"] == campaign["key"],
    )
    started_at = time.time()
    for clip in upload["clips"]:
        posting.on_clip_ready(upload, clip)
    queue = sorted(queued_for(upload), key=lambda post: post["due_at"])
    record(
        "only clips scoring 80 or more are queued",
        sorted(post["clip"] for post in queue) == ["clip01", "clip02", "clip04"],
        str([post["clip"] for post in queue]),
    )
    record(
        "the first goes out as soon as it's made",
        queue and queue[0]["due_at"] - started_at < 5,
    )
    gaps_hours = [
        round((later["due_at"] - earlier["due_at"]) / 3600, 1)
        for earlier, later in zip(queue, queue[1:])
    ]
    record(
        "the rest are spaced five hours apart",
        all(abs(gap - 5) < 0.05 for gap in gaps_hours),
        str(gaps_hours),
    )
    record(
        "they go to the campaign's account",
        all(post["account"] == "acc_ig" for post in queue),
    )

    # Re-announcing the same clips must not duplicate queue entries.
    for clip in upload["clips"]:
        posting.on_clip_ready(upload, clip)
    record("the same clip is never queued twice", len(queued_for(upload)) == 3)

    # With the gap removed, a streamer's clips are all due immediately.
    creators.lib_edit(campaign["key"], {"autopost": {"gap_min": 0}})
    streamer = creators.create({"name": "Streamer"})
    streamer_video = finished_video(campaign["key"], streamer["id"], scores=(90, 92))
    streamer_started = time.time()
    for clip in streamer_video["clips"]:
        posting.on_clip_ready(streamer_video, clip)
    streamer_queue = queued_for(streamer_video)
    record(
        "with no gap, each clip goes out as soon as it's made (a recording's clips too)",
        len(streamer_queue) == 2
        and all(post["due_at"] - streamer_started < 5 for post in streamer_queue),
    )

    creators.lib_edit(campaign["key"], {"autopost": {"on": False}})
    muted_video = finished_video(campaign["key"])
    for clip in muted_video["clips"]:
        posting.on_clip_ready(muted_video, clip)
    record("with auto-post off, nothing is queued", not queued_for(muted_video))

    creators.lib_edit(campaign["key"], {"autopost": {"on": True, "accounts": []}})
    record(
        "auto-post can't be on without an account",
        creators.campaign(None, campaign["key"])["autopost"]["on"] is False,
    )

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
