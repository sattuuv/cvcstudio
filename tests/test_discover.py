"""Live now: the top-live list keeps games only, famous streamers who are
live come first, search finds the real person before fan accounts, and
"Clip 24/7" adds a streamer once with auto-record on. Twitch and Kick are
stand-ins here, so nothing leaves this machine."""
import os
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-discover-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_VERIFY_EMAIL="0")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient   # noqa: E402
from studio import auth, creators, ctx, db, discover, live, profiles, server   # noqa: E402

db.init()
failures = []


def check(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


def live_row(login, game, viewers):
    return {"viewersCount": viewers, "title": f"{login} live", "language": "EN",
            "game": {"displayName": game},
            "previewImageURL": f"https://static-cdn.jtvnw.net/previews-ttv/live_user_{login}-440x248.jpg",
            "broadcaster": {"login": login, "displayName": login.title(),
                            "profileImageURL": "https://static-cdn.jtvnw.net/x.png",
                            "followers": {"totalCount": 1000}}}


def fake_graphql(query, variables):
    if "streams(" in query:
        rows = [live_row("chatter", "Just Chatting", 9000), live_row("gamer", "Fortnite", 8000),
                live_row("irl", "IRL", 7000), live_row("dota", "Dota 2", 6000)]
        return {"streams": {"edges": [{"cursor": None, "node": row} for row in rows]}}
    if "users(logins" in query:
        return {"users": [
            {"login": "marlon", "displayName": "Marlon",
             "profileImageURL": "https://static-cdn.jtvnw.net/m.png",
             "followers": {"totalCount": 2900000},
             "stream": {"viewersCount": 40000, "title": "w/ kai",
                        "game": {"displayName": "GTA V"},
                        "previewImageURL": "https://static-cdn.jtvnw.net/p.jpg"}},
            {"login": "kaicenat", "displayName": "KaiCenat", "profileImageURL": "",
             "followers": {"totalCount": 21000000}, "stream": None}]}
    if "searchFor" in query:
        return {"searchFor": {"users": {"items": [
            {"login": "marlonfan", "displayName": "marlonfan",
             "followers": {"totalCount": 12}, "stream": None},
            {"login": "marlonjlp", "displayName": "marlonjlp",
             "followers": {"totalCount": 54000}, "stream": None},
            {"login": "marlon", "displayName": "Marlon",
             "followers": {"totalCount": 2900000}, "stream": None}]}}}
    return {}


def offline(*args, **kwargs):
    raise OSError("offline in tests")


discover._gql = fake_graphql
profiles._get = offline
profiles.fetch = offline
profiles.live_shared = lambda *a, **k: {"live": False}
profiles.refresh = lambda *a, **k: None
record_checks = []
live.check_now = lambda cid: record_checks.append(cid)

top = discover.top_live("en", "gaming")
check("gaming leaves out Just Chatting and IRL", [row["name"] for row in top], ["Gamer", "Dota"])
check("everything keeps them, biggest first",
      [row["name"] for row in discover.top_live("en", "all")][:2], ["Chatter", "Gamer"])
check("thumbnails come through ClipVault Studio's own address",
      top[0]["thumb"].startswith("/api/discover/img?u=https%3A%2F%2Fstatic-cdn.jtvnw.net"))

famous = discover.famous()
check("famous streamers who are live come first",
      (famous[0]["name"], famous[0]["live"]["viewers"]), ("Marlon", 40000))
check("then the biggest", famous[1]["name"], "Kai Cenat")
check("every famous streamer is listed, live or not", len(famous), len(discover.FAMOUS))

results = discover.search("marlon")
check("search finds the real Marlon first", results[0]["channels"],
      {"twitch": "https://www.twitch.tv/marlon"})
check("the real one isn't listed twice",
      sum(1 for row in results if "https://www.twitch.tv/marlon" in row["channels"].values()), 1)
check("fan accounts with a handful of followers are left out",
      any("marlonfan" in str(row["channels"]) for row in results), False)
check("one letter searches nothing", discover.search("m"), [])

# Covers: big banners are shrunk here, even when Twitch labels them
# "binary/octet-stream".
import io   # noqa: E402
from PIL import Image   # noqa: E402

buffer = io.BytesIO()
Image.new("RGB", (1200, 480), (200, 80, 20)).save(buffer, "JPEG")
banner_bytes = buffer.getvalue()
profiles._get = lambda url, accept="", limit=0: ("binary/octet-stream", banner_bytes)
shrunk = discover.image(
    "https://static-cdn.jtvnw.net/jtv_user_pictures/x-profile_banner-480.jpeg", 640)
check("a banner labelled as plain data still comes through", bool(shrunk))
check("shrunk to 640 wide, as WebP",
      shrunk and (Image.open(io.BytesIO(shrunk[0])).width, shrunk[1]), (640, "image/webp"))
check("and much smaller than it came", shrunk and len(shrunk[0]) < len(banner_bytes))
profiles._get = lambda url, accept="", limit=0: ("text/html", b"<html>not a picture</html>")
check("a page that isn't a picture is refused",
      discover.image("https://static-cdn.jtvnw.net/jtv_user_pictures/y.png", 160), None)
check("covers are offered at the cover size", famous[0]["live"]["thumb"].endswith("&w=640"))
profiles._get = offline

BASE = "https://clips.example.com"
fan, _ = auth._create("fan@example.com", "fan", password_hash="x")
client = TestClient(server.app, base_url=BASE, follow_redirects=False)
client.cookies.set(auth.COOKIE, auth.start_session(fan.id))
HEADERS = {"Origin": BASE}

reply = client.post("/api/discover/follow",
                    json={"name": "Marlon", "channels": {"twitch": "https://www.twitch.tv/marlon"},
                          "live_on": "twitch"}, headers=HEADERS)
check("Clip 24/7 adds the streamer", reply.status_code, 200)
added = reply.json()
with ctx.as_user(fan.id):
    mine = creators.all_creators()
check("as one creator", len(mine), 1)
check("with auto-record on", mine[0]["auto_watch"], True)
check("recording from their channel", mine[0]["channel"], "https://www.twitch.tv/marlon")
check("and ClipVault Studio looks right away whether they are live", record_checks, [mine[0]["id"]])
reply = client.post("/api/discover/follow",
                    json={"name": "Marlon again",
                          "channels": {"twitch": "https://www.twitch.tv/Marlon/"}}, headers=HEADERS)
check("pressing it again uses the same creator",
      (reply.json()["existed"], reply.json()["creator"]["id"]), (True, added["creator"]["id"]))
with ctx.as_user(fan.id):
    check("...and adds no second one", len(creators.all_creators()), 1)
    kai = creators.create({"name": "Kai", "channel": "https://www.twitch.tv/kaicenat"})
check("a creator added by hand starts with auto-record off", kai["auto_watch"], False)
client.post("/api/discover/follow",
            json={"name": "Kai Cenat", "channels": {"twitch": "https://www.twitch.tv/kaicenat"}},
            headers=HEADERS)
with ctx.as_user(fan.id):
    check("Clip 24/7 on someone already added turns auto-record on",
          creators.get(kai["id"])["auto_watch"], True)
    check("without adding them twice", len(creators.all_creators()), 2)

# The sidebar "+" only adds: no recording, auto-record stays off until asked.
record_checks.clear()
reply = client.post("/api/discover/follow",
                    json={"name": "Lacy", "channels": {"twitch": "https://www.twitch.tv/lacy"},
                          "live_on": "twitch", "record": False}, headers=HEADERS)
check("adding only: the creator is there with auto-record off",
      (reply.status_code, reply.json()["creator"]["auto_watch"], reply.json()["existed"]),
      (200, False, False))
check("...and no recording is started", record_checks, [])
reply = client.post("/api/discover/follow",
                    json={"name": "Kai Cenat",
                          "channels": {"twitch": "https://www.twitch.tv/kaicenat"}, "record": False},
                    headers=HEADERS)
check("adding someone already there leaves their auto-record as it was",
      (reply.json()["existed"], reply.json()["creator"]["auto_watch"]), (True, True))
check("links from other websites are refused",
      client.post("/api/discover/follow",
                  json={"name": "x", "channels": {"twitch": "https://evil.example.com/x"}},
                  headers=HEADERS).status_code, 400)
check("pictures from other websites are not passed through",
      client.get("/api/discover/img?u=https://evil.example.com/a.png").status_code, 404)
profiles._get = lambda url, accept="", limit=0: ("image/jpeg", banner_bytes)
picture = client.get("/api/discover/img?u=https%3A%2F%2Fstatic-cdn.jtvnw.net%2Fjtv_user_pictures%2Fz-profile_image-70x70.png&w=160")
check("a streamer's picture is served through ClipVault Studio's own address",
      (picture.status_code, picture.headers.get("content-type")), (200, "image/webp"))
check("the famous list loads in the app",
      len(client.get("/api/discover/famous").json()["streamers"]), len(discover.FAMOUS))

other, _ = auth._create("other@example.com", "other", password_hash="x")
other_client = TestClient(server.app, base_url=BASE, follow_redirects=False)
other_client.cookies.set(auth.COOKIE, auth.start_session(other.id))
check("anyone can press Clip 24/7: nothing to buy first",
      other_client.post("/api/discover/follow",
                        json={"name": "x", "channels": {"twitch": "https://www.twitch.tv/x"}},
                        headers=HEADERS).status_code, 200)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
