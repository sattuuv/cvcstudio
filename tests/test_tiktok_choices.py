"""TikTok posting options: a clip can be sent to the person's TikTok drafts, or published from
Studio using exactly the choices they made (audience, comments, duets, stitches, paid promotion).
Nothing is pre-selected on their behalf, and an automatic post behaves as it always has. TikTok
itself is stubbed, so nothing leaves the machine."""
import os
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-tt-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import accounts  # noqa: E402

problems = []


def verify(label, condition, extra=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {extra}" if extra and not condition else ""))
    if not condition:
        problems.append(label)


def refusal_message(raw_choices):
    try:
        accounts.tiktok_choices(raw_choices)
    except ValueError as error:
        return str(error)
    return ""


normalise = accounts.tiktok_choices
verify("nothing chosen (an automatic post) stays as it always was",
       normalise(None) is None and normalise({}) is None and normalise({"mode": "x"}) is None)
verify("drafts need nothing else", normalise({"mode": "draft", "privacy": "junk"}) == {"mode": "draft"})
verify("a post from ClipVault Studio must say who can see it",
       "who can see" in refusal_message({"mode": "direct"}))

picked = normalise({"mode": "direct", "privacy": "PUBLIC_TO_EVERYONE", "title": " hi ",
                    "comment": True, "duet": "yes", "own_brand": True})
verify("only what was ticked is allowed, and nothing is ticked for the person",
       picked == {"mode": "direct", "privacy": "PUBLIC_TO_EVERYONE", "title": "hi", "comment": True,
                  "duet": False, "stitch": False, "own_brand": False, "branded": False},
       picked)
verify("promotion turned on must say which kind",
       "promotes" in refusal_message({"mode": "direct", "privacy": "SELF_ONLY", "disclose": True}))
verify("branded content can't be private",
       "private" in refusal_message({"mode": "direct", "privacy": "SELF_ONLY",
                                     "disclose": True, "branded": True}))
verify("promotion as chosen is kept",
       normalise({"mode": "direct", "privacy": "PUBLIC_TO_EVERYONE",
                  "disclose": True, "branded": True})["branded"] is True)

# A dummy clip file, with TikTok's API replaced by a recording stub.
clip_file = Path(tempfile.mkdtemp()) / "clip.mp4"
clip_file.write_bytes(b"x" * 1000)
api_calls, uploads = [], []
creator_info = {
    "creator_username": "sam", "creator_nickname": "Sam",
    "privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"],
    "comment_disabled": False, "duet_disabled": True, "stitch_disabled": False,
    "max_video_post_duration_sec": 0,
}


def stub_tiktok_post(account, path, body, what):
    api_calls.append((path, body))
    if path.endswith("creator_info/query/"):
        return creator_info
    if path.endswith("/init/"):
        return {"publish_id": "p1", "upload_url": "http://tiktok.invalid/up"}
    went_to_inbox = any(called[0].endswith("inbox/video/init/") for called in api_calls)
    return {"status": "SEND_TO_USER_INBOX" if went_to_inbox else "PUBLISH_COMPLETE",
            "publicaly_available_post_id": [77]}


accounts._tt_post = stub_tiktok_post
accounts._tt_send = lambda box, path, size, chunk, count: uploads.append((box["upload_url"], size, count))

legacy_account = {"id": "tt_1", "platform": "tiktok", "name": "@sam",
                  "scopes": "user.info.basic,video.publish"}
current_account = dict(legacy_account, scopes="user.info.basic,video.publish,video.upload")

try:
    accounts.tiktok_draft(legacy_account, clip_file)
    message = ""
except ValueError as error:
    message = str(error)
verify("an account connected before drafts is asked to connect again",
       "Connect this TikTok account again" in message and not api_calls)

publish_id, link = accounts.tiktok_draft(current_account, clip_file)
verify("a draft goes to the TikTok inbox, with no words or choices sent",
       api_calls[0][0] == "/post/publish/inbox/video/init/"
       and "post_info" not in api_calls[0][1]
       and uploads == [("http://tiktok.invalid/up", 1000, 1)]
       and (publish_id, link) == ("p1", ""))

api_calls.clear()
uploads.clear()
publish_id, link = accounts.tiktok_direct(
    current_account, clip_file,
    normalise({"mode": "direct", "privacy": "PUBLIC_TO_EVERYONE",
               "title": "My clip", "comment": True, "duet": True}))
post_info = next(body for path, body in api_calls if path == "/post/publish/video/init/")["post_info"]
verify("a post from ClipVault Studio carries the person's choices",
       post_info["title"] == "My clip"
       and post_info["privacy_level"] == "PUBLIC_TO_EVERYONE"
       and post_info["disable_comment"] is False
       and post_info["disable_stitch"] is True)
verify("...and what the account has turned off in TikTok stays off", post_info["disable_duet"] is True)
verify("...and its link comes back", (publish_id, link) == ("77", "https://www.tiktok.com/@sam/video/77"))

try:
    accounts.tiktok_direct(current_account, clip_file,
                           normalise({"mode": "direct", "privacy": "FOLLOWER_OF_CREATOR"}))
    message = ""
except ValueError as error:
    message = str(error)
verify("a choice TikTok no longer offers is refused in plain words", "no longer offers" in message)

print("\nALL PASS" if not problems else f"\n{len(problems)} FAILED: {problems}")
sys.exit(1 if problems else 0)
