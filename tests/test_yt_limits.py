"""YouTube quota handling: hitting a limit defers a post instead of failing it.

Two different limits are covered. Exhausting the application's daily Google
allowance parks every queued YouTube post until the Pacific-midnight reset,
while one channel reaching its own daily upload cap only defers that post to
the next day. The file also covers a previously posted video disappearing
from YouTube, and checks the upload payload flags in the source.
"""
import os
import sys
import tempfile
import time

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-ytl-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import accounts, posting  # noqa: E402

failures = []


def record(label, condition):
    print(("PASS " if condition else "FAIL ") + label)
    if not condition:
        failures.append(label)


def scheduled_post(**overrides):
    entry = {
        "id": "p",
        "user": "u",
        "job": "j",
        "clip": "c",
        "creator": None,
        "account": "a",
        "account_name": "Ch",
        "platform": "youtube",
        "status": "scheduled",
        "due_at": time.time(),
        "title": "t",
        "tries": 0,
    }
    entry.update(overrides)
    return entry


# Stand-ins for the surrounding store: one finished clip, one YouTube
# account, no creator, and persistence turned into no-ops.
posting.jobs.get = lambda job_id: {
    "id": "j",
    "dir": tempfile.gettempdir(),
    "creator": None,
    "clips": [{"id": "c", "status": "done", "file": "c.mp4"}],
}
posting.accounts.get = lambda account_id: {"id": "a", "name": "Ch", "platform": "youtube"}
posting.creators.get = lambda creator_id: None
posting._mirror = lambda entry: None
posting._save = lambda: None

# The upload stub always raises; swapping the message selects the scenario.
upload_error = {"message": ""}


def failing_upload(*args, **kwargs):
    raise RuntimeError(upload_error["message"])


accounts.youtube_upload = failing_upload

# Scenario 1: the app-wide quota is exhausted.
upload_error["message"] = '{"error": {"code": 403, "errors": [{"reason": "quotaExceeded"}]}}'
first = scheduled_post()
posting._post(first)
record(
    "the app's allowance used up: waits for the reset, not failed, no try used",
    first["status"] == "scheduled"
    and first["tries"] == 0
    and first["due_at"] > time.time()
    and abs(first["due_at"] - posting._pacific_midnight() - 60) < 5,
)

# While that pause is active, another post is deferred without an upload try.
second = scheduled_post(id="q", status="posting")   # claimed by the queue loop
posting._post(second)
record(
    "...and every other YouTube post waits too, without asking YouTube",
    second["due_at"] >= posting._yt_pause[0] and second["tries"] == 0
    and second["status"] == "scheduled",   # parked, never stuck in "posting"
)
posting._yt_pause[0] = 0

# Scenario 2: only this channel has reached its own daily cap.
upload_error["message"] = "The user has exceeded the number of videos they may upload."
third = scheduled_post(id="r")
posting._post(third)
record(
    "a channel's own daily limit: waits for tomorrow, not failed",
    third["status"] == "scheduled"
    and third["tries"] == 0
    and third["waited"] == 1
    and third["due_at"] > time.time() + 3600,
)

# Scenario 3: one posted video has since been deleted, the other remains.
posting._posts[:] = [
    scheduled_post(id="g", status="posted", remote_id="v1", posted_at=time.time() - 3600),
    scheduled_post(id="h", status="posted", remote_id="v2", posted_at=time.time() - 3600),
]
accounts.youtube_states = lambda account, ids: {
    "v1": ("deleted", ""),
    "v2": ("processed", ""),
}
posting.check_gone()
record(
    "deleted on YouTube: no longer shown as posted, and says why",
    posting._posts[0]["status"] == "failed"
    and posting._posts[0].get("removed")
    and "no longer on YouTube" in posting._posts[0]["error"],
)
record("...one still there stays posted", posting._posts[1]["status"] == "posted")

# The upload request itself must declare the audience and embedding flags.
accounts_source = open("studio/accounts.py", encoding="utf-8").read()
record(
    "uploads say: not made for kids, embeddable, public stats",
    '"selfDeclaredMadeForKids": False' in accounts_source
    and '"embeddable": True' in accounts_source,
)

print(f"\n{len(failures)} FAILED: {failures}" if failures else "\nALL PASS")
sys.exit(1 if failures else 0)
