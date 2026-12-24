"""The "rising now" listing for a person's own streamers.

Recent long-form uploads are ranked by viewing pace; shorts and stale
uploads drop out, a video already clipped is marked, and one channel that
cannot be fetched does not hide the rest. Visibility is per person. Feed
responses are fabricated locally, so nothing is fetched for real.
"""

import os
import sys
import tempfile
import time
from datetime import datetime, timezone

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-rising-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_VERIFY_EMAIL="0")
sys.path.insert(0, ".")

from fastapi.testclient import TestClient  # noqa: E402
from studio import auth, creators, ctx, db, profiles, rising, server  # noqa: E402

db.init()
failures = []
ORIGIN = "https://clips.example.com"
NOW = time.time()
CHANNEL_A = "UC" + "a" * 22
CHANNEL_B = "UC" + "b" * 22


def check(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


def feed_entry(video_id, hours_old, views, short=False):
    published = datetime.fromtimestamp(NOW - hours_old * 3600, timezone.utc).isoformat()
    path = "shorts/" + video_id if short else "watch?v=" + video_id
    link = f"https://www.youtube.com/{path}"
    return (f"""<entry><yt:videoId>{video_id}</yt:videoId><title>Video {video_id}</title>"""
            f"""<link rel="alternate" href="{link}"/>
      <published>{published}</published><media:group><media:community>"""
            f"""<media:statistics views="{views}"/></media:community></media:group></entry>""")


def atom_feed(*entries):
    header = ("""<?xml version="1.0" encoding="UTF-8"?><feed """
              """xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/" """
              """xmlns="http://www.w3.org/2005/Atom">""")
    return (header + "".join(entries) + "</feed>").encode()


FEEDS = {
    CHANNEL_A: atom_feed(
        feed_entry("newfast0001", 10, 50_000),
        feed_entry("shortclip01", 5, 900_000, short=True),
        feed_entry("normal00001", 72, 7_200),
        feed_entry("normal00002", 120, 15_000),
        feed_entry("oldvideo001", 24 * 30, 2_000_000),
    ),
    CHANNEL_B: atom_feed(feed_entry("bbbbbbbbbb1", 48, 4_800)),
}
fetched = []


def stand_in_get(url, accept="text/html", limit=0):
    fetched.append(url)
    if url.startswith(rising.FEED):
        channel_id = url[len(rising.FEED):]
        if channel_id not in FEEDS:
            raise OSError("YouTube said no")
        return "application/atom+xml", FEEDS[channel_id]
    if url == "https://www.youtube.com/@handlechannel":
        page = (f'<html><link rel="canonical" '
                f'href="https://www.youtube.com/channel/{CHANNEL_B}"></html>')
        return "text/html", page.encode()
    raise OSError("offline in tests")


profiles._get = stand_in_get
profiles.refresh = lambda *args, **kwargs: None
profiles.needs_refresh = lambda creator: False

# Resolving a channel link to its id, with the handle lookup cached.
check("a /channel/ link needs no lookup",
      (rising.channel_id(f"https://www.youtube.com/channel/{CHANNEL_A}"), fetched),
      (CHANNEL_A, []))
check("an @handle is looked up once from its page",
      rising.channel_id("https://www.youtube.com/@handlechannel"), CHANNEL_B)
rising.channel_id("https://www.youtube.com/@handlechannel")
check("...and remembered", len(fetched), 1)

# Parsing and pace arithmetic.
parsed = rising.parse(FEEDS[CHANNEL_A], NOW)
check("shorts are left out (they are clips already)",
      "shortclip01" not in [video["id"] for video in parsed])
check("pace is views per hour since it went up",
      [video["per_hour"] for video in parsed if video["id"] == "newfast0001"], [5000.0])
check("a video less than an hour old counts as one hour",
      rising.parse(atom_feed(feed_entry("brandnew001", 0.1, 300)), NOW)[0]["per_hour"],
      300.0)

# The listing as one signed-in person sees it.
owner, _ = auth._create("fan@example.com", "fan", password_hash="x")
client = TestClient(server.app, base_url=ORIGIN, follow_redirects=False)
client.cookies.set(auth.COOKIE, auth.start_session(owner.id))
headers = {"Origin": ORIGIN}
with ctx.as_user(owner.id):
    creators.create({"name": "Alpha", "channel": f"https://www.youtube.com/channel/{CHANNEL_A}"})
    creators.create({"name": "Gone", "channel": "https://www.youtube.com/channel/UC" + "z" * 22})
    creators.create({"name": "Twitchy", "channel": "https://www.twitch.tv/twitchy"})

reply = client.get("/api/rising")
check("the page loads", reply.status_code, 200)
payload = reply.json()
check("fastest first; old videos left out",
      [video["id"] for video in payload["videos"]],
      ["newfast0001", "normal00002", "normal00001"])
fastest = payload["videos"][0]
check("well above the channel's usual pace is rising",
      (fastest["rising"], fastest["pace"] >= rising.HOT), (True, True))
check("an ordinary video is not", payload["videos"][-1]["rising"], False)
check("each video says whose it is", (fastest["creator"], fastest["name"]), ("alpha", "Alpha"))
check("thumbnails come through ClipVault Studio's own address",
      fastest["thumb"].startswith("/api/discover/img?u=https%3A%2F%2Fi.ytimg.com"))
check("a channel YouTube won't answer for is named, the rest still shown",
      payload["failed"], ["Gone"])
check("streamers without YouTube are listed as such", payload["without"], ["Twitchy"])
check("nothing clipped yet",
      [video["clipped"] for video in payload["videos"]], [False, False, False])

rising.discover._cache.clear()
with ctx.as_user(owner.id):
    marked = rising.mine({"normal00001"})
check("a video already clipped here says so",
      [video["id"] for video in marked["videos"] if video["clipped"]], ["normal00001"])

fetches_before = len(fetched)
client.get("/api/rising")
check("YouTube is asked once per channel every 15 minutes (and not straight away again after it refused), not on every visit",
      len(fetched), fetches_before)

# Nobody else sees this person's streamers, signed in or not.
stranger, _ = auth._create("other@example.com", "other", password_hash="x")
stranger_client = TestClient(server.app, base_url=ORIGIN, follow_redirects=False)
stranger_client.cookies.set(auth.COOKIE, auth.start_session(stranger.id))
check("someone else sees none of your streamers' videos",
      stranger_client.get("/api/rising").json()["videos"], [])
check("signed out, the page is not there",
      TestClient(server.app, base_url=ORIGIN).get("/api/rising").status_code in (401, 403))

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
