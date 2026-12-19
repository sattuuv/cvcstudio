"""TikTok on the posting screen: a clip can go to the person's TikTok drafts, or be posted from ClipVault Studio with the
person's own choices (who can see it, comments, duets, stitches, paid promotion). Nothing is chosen for them, and
an automatic post goes out the way it always did. TikTok is stood in for: nothing is sent anywhere."""
import os, sys, tempfile
from pathlib import Path
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-tt-"); os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import accounts   # noqa: E402
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


def refused(raw):
    try:
        accounts.tiktok_choices(raw)
    except ValueError as e:
        return str(e)
    return ""


C = accounts.tiktok_choices
check("nothing chosen (an automatic post) stays as it always was", C(None) is None and C({}) is None and C({"mode": "x"}) is None)
check("drafts need nothing else", C({"mode": "draft", "privacy": "junk"}) == {"mode": "draft"})
check("a post from ClipVault Studio must say who can see it", "who can see" in refused({"mode": "direct"}))
got = C({"mode": "direct", "privacy": "PUBLIC_TO_EVERYONE", "title": " hi ", "comment": True, "duet": "yes", "own_brand": True})
check("only what was ticked is allowed, and nothing is ticked for the person",
      got == {"mode": "direct", "privacy": "PUBLIC_TO_EVERYONE", "title": "hi", "comment": True, "duet": False, "stitch": False,
              "own_brand": False, "branded": False}, got)
check("promotion turned on must say which kind", "promotes" in refused({"mode": "direct", "privacy": "SELF_ONLY", "disclose": True}))
check("branded content can't be private", "private" in refused({"mode": "direct", "privacy": "SELF_ONLY", "disclose": True, "branded": True}))
check("promotion as chosen is kept", C({"mode": "direct", "privacy": "PUBLIC_TO_EVERYONE", "disclose": True, "branded": True})["branded"] is True)

# the clip, and TikTok stood in for
clip = Path(tempfile.mkdtemp()) / "clip.mp4"; clip.write_bytes(b"x" * 1000)
calls, sent = [], []
info = {"creator_username": "sam", "creator_nickname": "Sam", "privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"],
        "comment_disabled": False, "duet_disabled": True, "stitch_disabled": False, "max_video_post_duration_sec": 0}


def tt_post(acc, path_, body, what):
    calls.append((path_, body))
    if path_.endswith("creator_info/query/"):
        return info
    if path_.endswith("/init/"):
        return {"publish_id": "p1", "upload_url": "http://tiktok.invalid/up"}
    return {"status": "SEND_TO_USER_INBOX" if any(c[0].endswith("inbox/video/init/") for c in calls) else "PUBLISH_COMPLETE",
            "publicaly_available_post_id": [77]}


accounts._tt_post = tt_post
accounts._tt_send = lambda box, path, size, chunk, count: sent.append((box["upload_url"], size, count))
old = {"id": "tt_1", "platform": "tiktok", "name": "@sam", "scopes": "user.info.basic,video.publish"}
new = dict(old, scopes="user.info.basic,video.publish,video.upload")
try:
    accounts.tiktok_draft(old, clip); msg = ""
except ValueError as e:
    msg = str(e)
check("an account connected before drafts is asked to connect again", "Connect this TikTok account again" in msg and not calls)
rid, url = accounts.tiktok_draft(new, clip)
check("a draft goes to the TikTok inbox, with no words or choices sent",
      calls[0][0] == "/post/publish/inbox/video/init/" and "post_info" not in calls[0][1] and sent == [("http://tiktok.invalid/up", 1000, 1)] and (rid, url) == ("p1", ""))
calls.clear(); sent.clear()
rid, url = accounts.tiktok_direct(new, clip, C({"mode": "direct", "privacy": "PUBLIC_TO_EVERYONE", "title": "My clip", "comment": True, "duet": True}))
post = next(b for p, b in calls if p == "/post/publish/video/init/")["post_info"]
check("a post from ClipVault Studio carries the person's choices",
      post["title"] == "My clip" and post["privacy_level"] == "PUBLIC_TO_EVERYONE" and post["disable_comment"] is False and post["disable_stitch"] is True)
check("...and what the account has turned off in TikTok stays off", post["disable_duet"] is True)
check("...and its link comes back", (rid, url) == ("77", "https://www.tiktok.com/@sam/video/77"))
try:
    accounts.tiktok_direct(new, clip, C({"mode": "direct", "privacy": "FOLLOWER_OF_CREATOR"})); msg = ""
except ValueError as e:
    msg = str(e)
check("a choice TikTok no longer offers is refused in plain words", "no longer offers" in msg)

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
