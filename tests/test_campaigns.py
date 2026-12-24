"""The Campaigns page, fed by Content Rewards' public pages.

Listings and briefs are parsed out of their markup, cleaned up and
shown; an unreachable or reshaped page produces a plain message rather
than a crash. Their site is replaced with stand-in pages here."""
import io
import json
import os
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-camps-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_VERIFY_EMAIL="0")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from studio import (  # noqa: E402
    auth,
    campaigns,
    creators,
    ctx,
    db,
    discover,
    jobs,
    server,
)

db.init()
failures = []


def verify(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


def next_f_page(*chunks):
    """Wrap payload chunks the way their Next.js pages embed them."""
    scripts = "".join(
        f"<script>self.__next_f.push([1,{json.dumps(chunk)}])</script>"
        for chunk in chunks
    )
    return f"<html>{scripts}</html>"


FIRST_ID = "33c3d5a9-84a9-40c8-b6e4-9904e4816339"
SECOND_ID = "0b178e3c-fbd3-4294-8ded-394e3da9c62f"

listing_payload = {"initialResults": [{"campaigns": [
    {
        "id": FIRST_ID,
        "title": "TJR $$50,000 Clipping Campaign",
        "brand": "Reach",
        "category": "Streamer",
        "description": "Get paid to clip TJR.\nKick: kick.com/tjr",
        "payoutSortRaw": 0.75,
        "type": "cpm",
        "budgetTotalRaw": 50000,
        "budgetSpentRaw": 38754.34,
        "availableBudgetRaw": 11245.66,
        "creatorCountRaw": 516,
        "platforms": ["instagram", "tiktok", "youtube", "<script>"],
        "isVerified": True,
        "requiresApplication": False,
        "launchedAtMs": 1793890164000,
        "thumbnail": "https://crusercontent.com/x/campaigns/thumbnails/a.webp",
        "avatar": "https://evil.example.com/logo.png",
    },
    {
        "id": SECOND_ID,
        "title": "$$9,000 Jason Pool Campaign",
        "brand": "Reach",
        "type": "pool",
        "budgetTotalRaw": 9000,
        "platforms": ["x"],
    },
    {"id": "not-an-id", "title": "bad"},
    {"id": FIRST_ID, "title": "the same one again"},
]}]}
# Compact JSON, split across two pushes exactly as their page sends it.
listing_chunk = "1a:" + json.dumps(listing_payload, separators=(",", ":"))
listing_html = next_f_page(listing_chunk[:200], listing_chunk[200:])

parsed = campaigns.parse(listing_html)
verify(
    "campaigns are read out of the page, once each, bad ones left out",
    [row["id"] for row in parsed],
    [FIRST_ID, SECOND_ID],
)
first, second = parsed
verify(
    "the doubled dollar sign in their titles is tidied",
    (first["title"], second["title"]),
    ("TJR $50,000 Clipping Campaign", "$9,000 Jason Pool Campaign"),
)
verify(
    "pay per 1,000 views, budget and what is left",
    (first["rate"], first["budget"], first["left"], first["creators"]),
    (0.75, 50000.0, 11245.66, 516),
)
verify(
    "when it started is kept, so the newest can be shown first",
    (first["launched"], second["launched"]),
    (1793890164.0, 0.0),
)
verify("only real platforms are kept", first["platforms"], ["Instagram", "TikTok", "YouTube"])
verify("a prize pool campaign is marked as one", (second["pool"], second["rate"]), (True, 0.0))
verify(
    "its page on their site",
    first["url"],
    "https://contentrewards.com/c/campaigns/" + FIRST_ID,
)
verify(
    "campaign art comes through ClipVault Studio's own address",
    first["thumb"].startswith("/api/discover/img?u=https%3A%2F%2Fcrusercontent.com"),
)
verify("pictures from anywhere else are not passed on", first["logo"], "")
verify("a page with nothing in it gives no campaigns", campaigns.parse("<html>hello</html>"), [])

account, _ = auth._create("c@example.com", "c", password_hash="x")
client = TestClient(server.app, base_url="https://clips.example.com", follow_redirects=False)
client.cookies.set(auth.COOKIE, auth.start_session(account.id))


def clear_campaign_cache():
    for key in [key for key in discover._cache if str(key).startswith("campaign")]:
        discover._cache.pop(key, None)


campaigns._fetch = lambda: parsed
discover._cache.pop("campaigns", None)
response = client.get("/api/campaigns")
verify(
    "the app gets the list",
    (response.status_code, len(response.json()["campaigns"]), response.json()["source"]),
    (200, 2, "Content Rewards"),
)


def site_down():
    raise OSError("their site is down")


campaigns._fetch = site_down
discover._cache.pop("campaigns", None)
response = client.get("/api/campaigns")
verify(
    "their site down: a plain message, not a crash",
    (response.status_code, "Couldn't load the campaigns" in response.text),
    (503, True),
)

# One campaign's own page: full brief, per-platform pay, joining terms.
detail_payload = {"queries": [
    {"queryKey": ["user", "me"], "state": {"data": None}},
    {"queryKey": ["campaigns", "detail", FIRST_ID], "state": {"data": {
        "id": FIRST_ID,
        "name": "TJR $50,000 Clipping Campaign",
        "description": (
            "Clip TJR.\r\n\r\n\r\n\r\nUse #TJR and #ad, tag @tjr.\x07 "
            "Kick: kick.com/@notatag"
        ),
        "configuration": {
            "requirement": {"preApproval": True},
            "payoutModel": [
                {"platform": "tiktok", "rate": 75, "minPayout": 375, "maxPayout": 75000},
                {"platform": "myspace", "rate": 900},
            ],
        },
        "briefCounts": {"contentRules": 1, "creatorRequirements": 4, "references": 2},
    }}},
    {"queryKey": ["campaigns", "discover-card", FIRST_ID], "state": {"data": {
        "name": "the card's own name",
        "description": "short",
        "requiresApplication": False,
    }}},
    {"queryKey": ["campaigns", "detail", SECOND_ID], "state": {"data": {
        "name": "another campaign",
        "description": "not this one",
    }}},
]}
detail_chunk = "18:" + json.dumps(detail_payload, separators=(",", ":"))
detail_page = next_f_page(detail_chunk)
detail = campaigns.parse_detail(detail_page, FIRST_ID)
verify(
    "the campaign's own page gives its name and whole brief, tidied",
    (detail["title"], detail["brief"]),
    (
        "TJR $50,000 Clipping Campaign",
        "Clip TJR.\n\nUse #TJR and #ad, tag @tjr.  Kick: kick.com/@notatag",
    ),
)
verify(
    "pay on each platform, in dollars, real platforms only",
    detail["payouts"],
    [{"platform": "TikTok", "rate": 0.75, "min": 3.75, "max": 750.0}],
)
verify(
    "how much brief there is after joining, and whether you must be accepted",
    (detail["rules"], detail["requirements"], detail["files"], detail["approval"]),
    (1, 4, 2, True),
)
verify(
    "a page for some other campaign gives nothing",
    campaigns.parse_detail(detail_page, "ffffffff-ffff-4fff-8fff-ffffffffffff"),
    {},
)
verify(
    "hashtags and @names are read out of a brief; names inside links are not",
    campaigns.read_brief(detail["brief"] + " mail me@x.com #1 &#39; #TJR"),
    {"tags": ["TJR", "ad"], "names": ["tjr"]},
)

# A streamer can run several campaigns: add, switch, edit, remove.
campaigns._fetch = lambda: parsed


def fetch_detail(campaign_id):
    if campaign_id == FIRST_ID:
        return campaigns.parse_detail(detail_page, campaign_id)
    if campaign_id != SECOND_ID:
        return {}
    return {
        "id": campaign_id,
        "title": "$9,000 Jason Pool Campaign",
        "brief": "Clip Jason. Use #jason and #ad",
        "payouts": [],
    }


campaigns._fetch_detail = fetch_detail
clear_campaign_cache()
ORIGIN = {"Origin": "https://clips.example.com"}
streamer = client.post("/api/creators", json={"name": "TJR"}, headers=ORIGIN).json()
CAMPAIGNS_URL = f"/api/creators/{streamer['id']}/campaigns"


class SavedCampaign:
    """Add-then-save in one step, as the page does after setup.

    A campaign only counts once set up and saved; this wrapper merges
    the save response's creator into the add response for assertions.
    """

    def __init__(self, added, saved):
        self.status_code = added.status_code
        self.text = added.text
        self._added = added
        self._saved = saved

    def json(self):
        payload = dict(self._added.json())
        if self._saved is not None:
            payload["creator"] = self._saved.json()["creator"]
        return payload


def add_and_save(url, **kwargs):
    added = client.post(url, **kwargs)
    saved = None
    if added.status_code == 200:
        key = added.json()["campaign"]["key"]
        saved = client.put(
            f"{url}/{key}", json={"ready": True}, headers=kwargs.get("headers")
        )
    return SavedCampaign(added, saved)


def campaign_names(creator):
    library = {
        entry["key"]: entry["name"]
        for entry in client.get("/api/my-campaigns").json()["campaigns"]
    }
    return [library[key] for key in creator["campaign_keys"]]


verify("a new creator has no campaigns", streamer["campaign_keys"], [])
brief_response = client.get(f"/api/campaigns/{FIRST_ID}")
verify(
    "the brief of a listed campaign can be read",
    (brief_response.status_code, brief_response.json()["files"]),
    (200, 2),
)
verify(
    "an address that isn't a campaign is refused",
    client.get("/api/campaigns/../../etc").status_code in (404, 405),
    True,
)
unset = client.post(CAMPAIGNS_URL, json={"name": "Not set up yet"}, headers=ORIGIN).json()
verify(
    "a new campaign waits to be set up: not ready, not in use",
    (unset["campaign"]["ready"], unset["creator"]["campaign_use"]),
    (False, ""),
)
client.delete(f"/api/my-campaigns/{unset['campaign']['key']}", headers=ORIGIN)

added = add_and_save(CAMPAIGNS_URL, json={"id": FIRST_ID}, headers=ORIGIN)
creator_now, entry_one = added.json()["creator"], added.json()["campaign"]
verify(
    "one click adds a listed campaign with its name, link, pay and brief",
    (
        added.status_code,
        len(creator_now["campaign_keys"]),
        entry_one["id"],
        entry_one["name"],
        entry_one["url"],
        entry_one["rate"],
        entry_one["brief"][:9],
    ),
    (
        200, 1, FIRST_ID, "TJR $50,000 Clipping Campaign",
        "https://contentrewards.com/c/campaigns/" + FIRST_ID, 0.75, "Clip TJR.",
    ),
)
verify(
    "...its hashtags, its cover and a colour of its own",
    (
        added.json()["tags"],
        entry_one["hashtags"],
        entry_one["thumb"].startswith("/api/discover/img?u="),
        entry_one["color"],
    ),
    (["TJR", "ad"], ["TJR", "ad"], True, 0),
)
verify(
    "the first campaign added is the one in use; earnings use its pay",
    (creator_now["campaign_use"], creator_now["rate_per_1k"], creator_now["campaign_name"]),
    (entry_one["key"], 0.75, "TJR $50,000 Clipping Campaign"),
)

added = add_and_save(CAMPAIGNS_URL, json={"id": SECOND_ID}, headers=ORIGIN)
creator_now, entry_two = added.json()["creator"], added.json()["campaign"]
verify(
    "a second campaign joins the first, with its own hashtags and colour",
    (
        campaign_names(creator_now),
        entry_two["hashtags"],
        entry_two["color"],
        creator_now["campaign_use"],
    ),
    (
        ["TJR $50,000 Clipping Campaign", "$9,000 Jason Pool Campaign"],
        ["jason", "ad"], 1, entry_one["key"],
    ),
)

added = add_and_save(CAMPAIGNS_URL, json={"id": FIRST_ID}, headers=ORIGIN)
verify(
    "adding the same campaign again doesn't double it",
    (len(added.json()["creator"]["campaign_keys"]), added.json()["campaign"]["key"]),
    (2, entry_one["key"]),
)

added = add_and_save(CAMPAIGNS_URL, json={
    "name": "  My brand deal ",
    "url": "javascript:alert(1)",
    "rate": "2.5",
    "brief": "Post daily.\r\nUse #brand #AD",
    "thumb": "https://evil.example.com/x.png",
    "id": "",
}, headers=ORIGIN)
manual = added.json()["campaign"]
verify(
    "a campaign can be set up by hand (Clipster, a brand deal)",
    (added.status_code, manual["name"], manual["rate"], manual["brief"], manual["id"]),
    (200, "My brand deal", 2.5, "Post daily.\nUse #brand #AD", ""),
)
verify(
    "...only a real link and ClipVault Studio's own picture address are kept",
    (manual["url"], manual["thumb"]),
    ("", ""),
)
verify(
    "...with the hashtags of its own brief",
    (added.json()["tags"], manual["hashtags"]),
    (["brand", "AD"], ["brand", "AD"]),
)
verify(
    "a campaign needs a name",
    client.post(CAMPAIGNS_URL, json={"name": " ", "brief": "x"}, headers=ORIGIN).status_code,
    400,
)
verify(
    "a campaign that isn't listed is refused",
    client.post(
        CAMPAIGNS_URL,
        json={"id": "ffffffff-ffff-4fff-8fff-ffffffffffff"},
        headers=ORIGIN,
    ).status_code,
    404,
)
verify(
    "someone else's creator can't be given a campaign",
    client.post(
        "/api/creators/nobody/campaigns", json={"id": FIRST_ID}, headers=ORIGIN
    ).status_code,
    404,
)

client.put(f"/api/creators/{streamer['id']}", json={
    "campaigns": [{"name": "sneaked in"}],
    "campaign_name": "sneaked",
    "campaign_use": "nokey123",
}, headers=ORIGIN)
with ctx.as_user(account.id):
    stored = creators.get(streamer["id"])
verify(
    "the settings form can't change the campaign list, or use a campaign that isn't there",
    (campaign_names(stored)[-1], stored["campaign_name"], stored["campaign_use"]),
    ("My brand deal", "", ""),
)

switched = client.put(
    f"/api/creators/{streamer['id']}",
    json={"campaign_use": entry_two["key"]},
    headers=ORIGIN,
).json()
verify(
    "another campaign can be put in use; earnings follow it",
    (switched["campaign_use"], switched["campaign_name"], switched["rate_per_1k"]),
    (entry_two["key"], "$9,000 Jason Pool Campaign", 0.0),
)

edited = client.put(
    f"{CAMPAIGNS_URL}/{manual['key']}",
    json={"name": "My brand deal 2", "brief": "Use #brandnew #brand"},
    headers=ORIGIN,
).json()
verify(
    "editing a campaign's brief adds its new hashtags to the ones it has",
    (
        edited["campaign"]["name"],
        edited["campaign"]["rate"],
        edited["tags"],
        edited["campaign"]["hashtags"],
    ),
    ("My brand deal 2", 2.5, ["brandnew"], ["brand", "AD", "brandnew"]),
)
restyled = client.put(
    f"{CAMPAIGNS_URL}/{manual['key']}",
    json={"color": 4, "hashtags": "#only #these"},
    headers=ORIGIN,
).json()["campaign"]
verify(
    "its colour and hashtags can be set by hand",
    (restyled["color"], restyled["hashtags"], restyled["name"]),
    (4, ["only", "these"], "My brand deal 2"),
)
verify(
    "a colour that doesn't exist is not taken",
    client.put(
        f"{CAMPAIGNS_URL}/{manual['key']}", json={"color": 99}, headers=ORIGIN
    ).json()["campaign"]["color"],
    4,
)

# New videos inherit the campaign in use; creator-less ones get none.
with ctx.as_user(account.id):
    owned_job = jobs.create(
        {"type": "url", "url": "https://kick.com/x", "name": "x"},
        {}, enqueue=False, creator=streamer["id"],
    )
    unowned_job = jobs.create(
        {"type": "url", "url": "https://kick.com/x", "name": "x"},
        {}, enqueue=False,
    )
verify(
    "a new video belongs to the creator's campaign in use; one without a creator to none",
    (owned_job["campaign"], unowned_job["campaign"], jobs.public(owned_job)["campaign"]),
    (entry_two["key"], "", entry_two["key"]),
)
verify(
    "a campaign that isn't there can't be edited",
    client.put(f"{CAMPAIGNS_URL}/nokey123", json={"name": "x"}, headers=ORIGIN).status_code,
    404,
)

logo_buffer = io.BytesIO()
Image.new("RGBA", (64, 64), (255, 139, 51, 255)).save(logo_buffer, "WEBP")
campaigns.brand_logo = (
    lambda campaign_id: (logo_buffer.getvalue(), "image/webp")
    if campaign_id == FIRST_ID else None
)
logo_response = client.post(f"{CAMPAIGNS_URL}/{entry_one['key']}/logo/brand", headers=ORIGIN)
with ctx.as_user(account.id):
    verify(
        "a listed campaign's brand picture can be used as its clip logo",
        (
            logo_response.status_code,
            creators.campaign(logo_response.json(), entry_one["key"])["logo"],
        ),
        (200, f"logo-{entry_one['key']}.webp"),
    )
verify(
    "a campaign set up by hand has no brand picture",
    client.post(f"{CAMPAIGNS_URL}/{manual['key']}/logo/brand", headers=ORIGIN).status_code,
    404,
)

detached = client.request(
    "DELETE", f"{CAMPAIGNS_URL}/{entry_two['key']}", headers=ORIGIN
).json()["creator"]
library_keys = [entry["key"] for entry in client.get("/api/my-campaigns").json()["campaigns"]]
verify(
    "a streamer can stop using the campaign in use: it then uses none, and the campaign stays in My campaigns",
    (campaign_names(detached), detached["campaign_use"], entry_two["key"] in library_keys),
    (["TJR $50,000 Clipping Campaign", "My brand deal 2"], "", True),
)

client.request("DELETE", f"/api/my-campaigns/{entry_one['key']}", headers=ORIGIN)
with ctx.as_user(account.id):
    logo_gone = not (creators._lib_dir() / f"logo-{entry_one['key']}.webp").exists()
    remaining_keys = creators.get(streamer["id"])["campaign_keys"]
verify(
    "removing a campaign from My campaigns removes its logo file and takes it off every streamer",
    (logo_gone, entry_one["key"] in remaining_keys),
    (True, False),
)
verify(
    "removing it twice is refused",
    client.request("DELETE", f"/api/my-campaigns/{entry_one['key']}", headers=ORIGIN).status_code,
    404,
)

for index in range(creators.MAX_CAMPAIGNS - 1):
    add_and_save(CAMPAIGNS_URL, json={"name": f"extra {index}"}, headers=ORIGIN)
verify(
    "there is a limit to how many campaigns one streamer uses",
    client.post(CAMPAIGNS_URL, json={"name": "one too many"}, headers=ORIGIN).status_code,
    400,
)

# Single-campaign-era creators keep theirs, look included, in My campaigns.
with ctx.as_user(account.id):
    legacy = creators._fix({
        **creators.DEFAULTS,
        "id": "old-one",
        "name": "Old",
        "campaign_name": "FaZe Flank",
        "campaign_url": "https://contentrewards.com/c/campaigns/x",
        "rate_per_1k": 1.5,
        "logo": "logo.png",
        "logo_pos": "tr",
        "overlay_text": "@faze",
        "campaign_tags": "#a #b",
    })
    migrated = creators.campaign(None, legacy["campaign_use"]) or {}
verify(
    "an older creator's single campaign moves to My campaigns, in use, with its look",
    (
        len(legacy["campaign_keys"]),
        migrated.get("name"),
        migrated.get("rate"),
        migrated.get("logo"),
        migrated.get("logo_pos"),
        migrated.get("overlay_text"),
        migrated.get("hashtags"),
        legacy["campaign_use"] == migrated.get("key"),
    ),
    (1, "FaZe Flank", 1.5, "logo.png", "tr", "@faze", ["a", "b"], True),
)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
