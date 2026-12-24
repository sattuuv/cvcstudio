"""When a YouTube post counts as posted.

Uploading is not the end: while YouTube is still processing, the post
stays in its posting state; once processing finishes it becomes posted;
if YouTube rejects the video, the post fails carrying YouTube's reason.
A video still processing after the maximum wait counts as posted, and
restarting the app mid-processing must not mark the post as a broken
upload. YouTube itself is replaced by a scripted stand-in.
"""
import os
import sys
import tempfile
import time

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-ytp-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import accounts, auth, ctx, db, posting  # noqa: E402

db.init()
failures = []


def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(label)


account, _ = auth._create("ytp@example.com", "Y", password_hash="x")

# What YouTube reports for each remote video; tests change this as they go.
remote_states = {"v1": ("uploaded", ""), "v2": ("rejected", "duplicate")}
accounts.youtube_states = lambda acc, ids: {video_id: remote_states[video_id] for video_id in ids}
accounts.get = lambda account_id: {"id": account_id, "platform": "youtube", "name": "My channel"}
posting._mirror = lambda post_record: None
posting._save = lambda: None


def make_post(remote_id):
    """Add a post that has uploaded and is waiting on YouTube."""
    record = {
        "id": "p" + remote_id,
        "user": account.id,
        "account": "acc1",
        "account_name": "My channel",
        "platform": "youtube",
        "creator": "",
        "job": "j",
        "clip": "c",
        "title": "Clip",
        "status": "posting",
        "processing": True,
        "uploaded_at": time.time(),
        "remote_id": remote_id,
        "url": f"https://www.youtube.com/shorts/{remote_id}",
        "due_at": time.time(),
        "tries": 0,
    }
    posting._posts.append(record)
    return record


with ctx.as_user(account.id):
    still_processing = make_post("v1")
    turned_down = make_post("v2")
    posting.creators.log = lambda *args: None
    posting.alerts.notify = lambda *args, **kwargs: None

    posting.check_processing()
    verify(
        "while YouTube processes it, the post is still posting",
        still_processing["status"] == "posting" and still_processing["processing"],
    )
    verify(
        "a video YouTube turns down fails, with YouTube's reason",
        turned_down["status"] == "failed" and "same as a video" in turned_down["error"],
        str(turned_down),
    )

    remote_states["v1"] = ("processed", "")
    posting.check_processing()
    verify(
        "once YouTube is done it's posted",
        still_processing["status"] == "posted"
        and not still_processing["processing"]
        and bool(still_processing.get("posted_at")),
    )

    long_wait = make_post("v3")
    remote_states["v3"] = ("uploaded", "")
    long_wait["uploaded_at"] = time.time() - posting.PROCESSING_MAX - 5
    posting.check_processing()
    verify(
        "a video YouTube is still busy with after hours counts as posted",
        long_wait["status"] == "posted",
    )

# Restarting while YouTube processes must keep waiting, not fail the post.
waiting_at_restart = make_post("v4")
real_thread_class = posting.threading.Thread
posting.threading.Thread = lambda *args, **kwargs: type(
    "T", (), {"start": lambda self: None}
)()
posting.jobs.on_clip_ready = []
try:
    posting.start()
except Exception:  # noqa: BLE001 - startup details are not what is checked here
    pass
posting.threading.Thread = real_thread_class
verify(
    "a restart while YouTube processes keeps waiting for it",
    waiting_at_restart["status"] == "posting" and waiting_at_restart["processing"],
)

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
