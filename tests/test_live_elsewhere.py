"""A streamer live on YouTube and Twitch at once: when YouTube won't hand over the stream, the Twitch one is recorded."""
import os, sys, tempfile
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-else-"); os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import live, creators   # noqa: E402
fails = []


def check(n, ok):
    print(("PASS " if ok else "FAIL ") + n); ok or fails.append(n)


def resolve(u, h=720):
    if "youtube" in u:
        raise live.NotLive("refused")
    if "twitch" in u:
        return {"urls": ["x"], "title": "t", "id": "1", "uploader": "s"}
    raise live.NotLive("offline")


live.resolve = resolve
creators.get = lambda cid: {"channels": {"youtube": "https://www.youtube.com/@s", "kick": "https://kick.com/s", "twitch": "https://www.twitch.tv/s"}}
s = live.Session.__new__(live.Session)
s.job = {"creator": "c", "user": "u", "source": {"url": "https://www.youtube.com/@s/live"}}
got = s._elsewhere(s.job["source"]["url"], 720)
check("YouTube refused: the streamer's live Twitch stream is used (Kick is offline)", bool(got) and got[0] == "https://www.twitch.tv/s")
check("a Twitch stream that fails is never swapped", s._elsewhere("https://www.twitch.tv/s", 720) is None)
s.job = {"user": "u", "source": {"url": "https://www.youtube.com/@s/live"}}
check("a recording without a streamer has nowhere else to go", s._elsewhere("https://www.youtube.com/@s/live", 720) is None)
print(f"\n{len(fails)} FAILED" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
