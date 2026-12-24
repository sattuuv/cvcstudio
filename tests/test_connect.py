"""One-click Connect for YouTube, Instagram and TikTok, plus posting to each.

The platforms are stand-ins that answer the way their documentation says.
Covered: admin-only app setup, secrets never reaching the page, each
platform's sign-in round trip (including Instagram through Facebook login
and finding the account via a shared Page), signed clip links, uploads,
private posting for unreviewed TikTok apps, and Meta's data-deletion
callbacks. Nothing leaves this machine.
"""
import json
import os
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlparse
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-connect-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_ACCOUNTS="1",
    CLIPVAULT_STUDIO_PUBLIC_URL="https://clips.example.com", CLIPVAULT_STUDIO_VERIFY_EMAIL="0",
    GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="",
    CLIPVAULT_STUDIO_IG_APP_ID="", CLIPVAULT_STUDIO_IG_APP_SECRET="",
    CLIPVAULT_STUDIO_TIKTOK_CLIENT_KEY="", CLIPVAULT_STUDIO_TIKTOK_CLIENT_SECRET="")
sys.path.insert(0, ".")
from pathlib import Path
import sqlalchemy as sa
from fastapi.testclient import TestClient
from studio import accounts, auth, config, ctx, db, server
db.init()
problems = []

def verify(label, actual, expected=True):
    matched = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if matched else "FAIL ") + label + ("" if matched else f"   got {actual!r}"))
    if not matched:
        problems.append(label)


BASE_URL = "https://clips.example.com"
ORIGIN_HEADER = {"Origin": BASE_URL}

def make_person(email, admin=False):
    created_user, _ = auth._create(email, email.split("@")[0], password_hash="x")
    if admin:
        with db.engine.begin() as conn:
            conn.execute(db.users.update().where(db.users.c.id == created_user.id).values(
                is_admin=True))
    cl = TestClient(server.app, base_url=BASE_URL, follow_redirects=False)
    cl.cookies.set(auth.COOKIE, auth.start_session(created_user.id))
    return (created_user, cl)


admin_user, admin_client = make_person("boss@example.com", admin=True)
normal_user, user_client = make_person("user@example.com")
status_payload = user_client.get("/api/status").json()

# Before setup: buttons explain themselves, only an admin can set up.
verify("nothing can be connected before setup", status_payload["connect"], {"youtube": False,
    "instagram": False, "tiktok": False, "twitter": False, "linkedin": False, "threads": False})
verify("a normal user cannot see the setup", user_client.get("/api/apps").status_code, 404)
verify("...or change it", user_client.put("/api/apps", json={"platform": "tiktok",
    "client_id": "abcd", "client_secret": "x"}, headers=ORIGIN_HEADER).status_code, 404)
response = user_client.get("/oauth/instagram/start")
verify("Connect before setup comes back with a reason", (response.status_code,
    "connect_error" in response.headers.get("location", "")), (303, True))
verify("setup from another website is refused", admin_client.put("/api/apps",
    json={"platform": "tiktok", "client_id": "abcd1234", "client_secret": "s"},
    headers={"Origin": "https://evil.example"}).status_code, 403)
verify("a bad id is refused", admin_client.put("/api/apps", json={"platform": "tiktok",
    "client_id": "a b<", "client_secret": "s"}, headers=ORIGIN_HEADER).status_code, 400)
for pf, client_id_value in (("youtube", "g-client-123.apps"), ("instagram", "1234567890"),
    ("tiktok", "awtiktokkey123")):
    response = admin_client.put("/api/apps", json={"platform": pf, "client_id": client_id_value,
        "client_secret": f'{pf}-secret-value'}, headers=ORIGIN_HEADER)
    verify(f'{pf} app saved', (response.status_code, response.json()[pf]["ready"]), (200, True))
apps_payload = admin_client.get("/api/apps").json()
verify("secrets are never sent back",
    any(("secret-value" in json.dumps(app_info) for app_info in apps_payload.values())), False)
verify("each platform shows the address to register", apps_payload["tiktok"]["redirect"],
    BASE_URL + "/oauth/tiktok/callback")
response = admin_client.put("/api/apps", json={"platform": "tiktok", "client_id": "",
    "client_secret": "tiktok-secret-value2"}, headers=ORIGIN_HEADER)
verify("a new secret alone keeps the saved id", accounts.app_keys("tiktok"), ("awtiktokkey123",
    "tiktok-secret-value2"))
verify("everyone can connect now (only the three apps set up here)",
    user_client.get("/api/status").json()["connect"], {"youtube": True, "instagram": True,
    "tiktok": True, "twitter": False, "linkedin": False, "threads": False})
response = admin_client.put("/api/apps", json={"platform": "tiktok", "client_id": "awtiktokkey123",
    "client_secret": "", "open": False}, headers=ORIGIN_HEADER)
verify("an admin can keep a platform to testers only", (response.status_code,
    response.json()["tiktok"]["open"]), (200, False))
verify("...then ordinary users are not offered it",
    user_client.get("/api/status").json()["connect"]["tiktok"], False)
verify("...but the admin still is, to test",
    admin_client.get("/api/status").json()["connect"]["tiktok"], True)
verify("...and Home's Connect pill follows what is open to everyone",
    admin_client.get("/api/status").json()["open"]["tiktok"], False)
response = user_client.get("/oauth/tiktok/start")
verify("...a user pressing Connect anyway is told why", (response.status_code,
    "connect_error" in response.headers["location"]), (303, True))
admin_client.put("/api/apps", json={"platform": "tiktok", "client_id": "awtiktokkey123",
    "client_secret": "", "open": True}, headers=ORIGIN_HEADER)
verify("opened again: everyone can connect",
    user_client.get("/api/status").json()["connect"]["tiktok"], True)

class StubReply:

    def __init__(self, code, data=None, headers=None, text=None):
        self.status_code, self._d, self.headers = (code, data, headers or {})
        self.text = text if text is not None else json.dumps(data)

    def json(self):
        if self._d is None:
            raise ValueError
        return self._d


http_calls, upload_calls, tiktok_state = ([], [], {"audited": False, "status": 0})

def stub_post(url, data=None, json=None, headers=None, params=None, timeout=None, content=None):
    http_calls.append(("POST", url, data or json, headers or {}))
    if url == "https://oauth2.googleapis.com/token":
        return StubReply(200, {"access_token": "yt-access", "refresh_token": "yt-refresh",
            "expires_in": 3600})
    if url == "https://api.instagram.com/oauth/access_token":
        if data["code"] != "igcode":
            return StubReply(400, {"error_message": "bad code"})
        return StubReply(200, {"data": [{"access_token": "ig-short", "user_id": "17841",
            "permissions": "instagram_business_basic,instagram_business_content_publish"}]})
    if url.endswith("/oauth/token/"):
        if data.get("grant_type") == "refresh_token":
            return StubReply(200, {"access_token": "tt-access-2", "refresh_token": "tt-refresh-2",
                "expires_in": 7200, "open_id": "oid", "scope": "user.info.basic,video.publish"})
        return StubReply(200, {"access_token": "tt-access", "refresh_token": "tt-refresh",
            "expires_in": 7200, "open_id": "oid", "scope": "user.info.basic,video.publish"})
    if url.endswith("/creator_info/query/"):
        return StubReply(200, {"data": {"creator_username": "streamerclips",
            "creator_nickname": "Streamer Clips", "privacy_level_options": ["PUBLIC_TO_EVERYONE",
            "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"]}, "error": {"code": "ok"}})
    if url.endswith("/post/publish/video/init/"):
        privacy_level = json["post_info"]["privacy_level"]
        tiktok_state["init"] = json
        if privacy_level != "SELF_ONLY" and (not tiktok_state["audited"]):
            return StubReply(403,
                {"error": {"code": "unaudited_client_can_only_post_to_private_accounts",
                "message": "private only"}})
        return StubReply(200, {"data": {"publish_id": "v_pub_1",
            "upload_url": "https://open-upload.tiktokapis.com/video/?upload_id=1"},
            "error": {"code": "ok"}})
    if url.endswith("/post/publish/status/fetch/"):
        tiktok_state["status"] += 1
        if tiktok_state["status"] < 2:
            return StubReply(200, {"data": {"status": "PROCESSING_UPLOAD"},
                "error": {"code": "ok"}})
        return StubReply(200, {"data": {"status": "PUBLISH_COMPLETE",
            "publicaly_available_post_id": [7300] if tiktok_state["audited"] else []},
            "error": {"code": "ok"}})
    if url.endswith("/17841/media") or url.endswith("/9001/media"):
        return StubReply(200, {"id": "container1"})
    if url.endswith("/17841/media_publish") or url.endswith("/9001/media_publish"):
        return StubReply(200, {"id": "media1"})
    return StubReply(404, {})

def stub_get(url, params=None, headers=None, timeout=None):
    http_calls.append(("GET", url, params, headers or {}))
    if url.endswith("/youtube/v3/channels"):
        return StubReply(200, {"items": [{"id": "UC123", "snippet": {"title": "My Channel"}}]})
    if url == "https://graph.instagram.com/access_token":
        return StubReply(200, {"access_token": "ig-long", "token_type": "bearer",
            "expires_in": 5183944})
    if url == "https://graph.instagram.com/me":
        return StubReply(200, {"user_id": "17841", "username": "clipper",
            "account_type": "MEDIA_CREATOR"})
    if url == "https://graph.facebook.com/v21.0/oauth/access_token":
        if params.get("grant_type") == "fb_exchange_token":
            return StubReply(200, {"access_token": "fb-long-token", "expires_in": 5184000})
        return StubReply(200,
            {"access_token": "fb-short-token"}) if params.get("code") == "fbcode" else StubReply(
            400, {"error": {"message": "bad code"}})
    if url == "https://graph.facebook.com/v21.0/debug_token":
        return StubReply(200, {"data": {"granular_scopes": [{"scope": "instagram_basic",
            "target_ids": ["9001"]}, {"scope": "instagram_content_publish",
            "target_ids": ["9001"]}]}})
    if url == "https://graph.facebook.com/v21.0/9001":
        return StubReply(200, {"id": "9001", "username": "fbclipper", "account_type": "BUSINESS"})
    if url.endswith("/container1"):
        return StubReply(200, {"status_code": "FINISHED"})
    if url.endswith("/media1"):
        return StubReply(200, {"permalink": "https://www.instagram.com/reel/abc/"})
    return StubReply(404, {})

def stub_put(url, content=None, headers=None, timeout=None):
    upload_calls.append((url, len(content), headers))
    return StubReply(201, None, text="")


accounts.httpx.post, accounts.httpx.get, accounts.httpx.put = (stub_post, stub_get, stub_put)
accounts.time.sleep = lambda s: None

def run_connect_flow(cl, pf, code="code1"):
    response = cl.get(f'/oauth/{pf}/start')
    redirect = urlparse(response.headers["location"])
    oauth_state = parse_qs(redirect.query)["state"][0]
    callback_response = cl.get(f'/oauth/{pf}/callback', params={"code": code, "state": oauth_state})
    return (redirect, callback_response)


redirect, callback_response = run_connect_flow(user_client, "youtube")

# Each platform's sign-in round trip, as the user experiences it.
verify("YouTube: Google's page, asking to upload", (redirect.netloc,
    "youtube.upload" in parse_qs(redirect.query)["scope"][0]), ("accounts.google.com", True))
verify("YouTube: back on Connected apps, connected", (callback_response.status_code,
    callback_response.headers["location"].startswith("/app/settings/apps?connected=youtube")), (303,
    True))
redirect, callback_response = run_connect_flow(user_client, "instagram", "igcode#_")
query = parse_qs(redirect.query)
verify("Instagram: Instagram's own page, with publishing permission", (redirect.netloc,
    query["client_id"][0], "instagram_business_content_publish" in query["scope"][0]),
    ("www.instagram.com", "1234567890", True))
verify("Instagram: connected, with the #_ Instagram adds to the code removed",
    "connected=instagram" in callback_response.headers["location"])
redirect, callback_response = run_connect_flow(user_client, "tiktok")
query = parse_qs(redirect.query)
verify("TikTok: TikTok's own page, asking to post", (redirect.netloc, query["client_key"][0],
    query["scope"][0]), ("www.tiktok.com", "awtiktokkey123",
    "user.info.basic,video.publish,video.upload"))
verify("TikTok: connected", "connected=tiktok" in callback_response.headers["location"])
accounts_by_platform = {account_item["platform"]: account_item for account_item in user_client.get(
    "/api/accounts").json()}
verify("all three accounts are listed with their names", (accounts_by_platform["youtube"]["name"],
    accounts_by_platform["instagram"]["name"], accounts_by_platform["tiktok"]["name"]),
    ("My Channel", "@clipper", "@streamerclips"))
verify("tokens never reach the page",
    any((token_text in user_client.get("/api/accounts").text for token_text in ("ig-long",
    "tt-access", "yt-refresh"))), False)
verify("someone else's accounts are not mine", admin_client.get("/api/accounts").json(), [])
response = user_client.get("/oauth/tiktok/callback", params={"code": "x", "state": "made-up"})
verify("a made-up return is refused", "connect_error" in response.headers["location"])
response = user_client.get("/oauth/tiktok/callback", params={"error": "access_denied"})
verify("cancelling on the platform says so", "cancelled" in response.headers["location"])
redirect = urlparse(admin_client.get("/oauth/tiktok/start").headers["location"])
response = user_client.get("/oauth/tiktok/callback", params={"code": "c",
    "state": parse_qs(redirect.query)["state"][0]})
verify("one person's sign-in cannot be finished by another",
    "connect_error" in response.headers["location"])
verify("an unknown platform does not exist", user_client.get("/oauth/myspace/start").status_code,
    404)
with ctx.as_user(normal_user.id):
    clips_dir = config.user_dir(normal_user.id) / "jobs" / "job-12345678" / "clips"
clips_dir.mkdir(parents=True)
(clips_dir.parent / "job.json").write_text(json.dumps({"id": "job-12345678", "user": normal_user.id,
    "dir": str(clips_dir.parent), "clips": [], "status": "done", "creator": None,
    "created": time.time(), "options": {}, "source": {"type": "file"}}), encoding="utf-8")
(clips_dir / "clip01.mp4").write_bytes(b'\x00' * 6000)
from studio import jobs
jobs.load_user(normal_user.id)
with ctx.as_user(normal_user.id):
    signed_link = accounts.clip_link("job-12345678", "clip01.mp4")
anon_client = TestClient(server.app, base_url=BASE_URL)
link_path = urlparse(signed_link).path

# Signed clip links: valid ones serve, changed or expired ones do not.
verify("a signed link serves the clip to anyone, no sign-in",
    (anon_client.get(link_path).status_code, len(anon_client.get(link_path).content)), (200, 6000))
bad_path = link_path.replace(".mp4", "x.mp4")
verify("a changed link does not", anon_client.get(bad_path).status_code, 404)
verify("a made-up link does not", anon_client.get("/pub/abc.def.mp4").status_code, 404)
with ctx.as_user(normal_user.id):
    expired_link = accounts.clip_link("job-12345678", "clip01.mp4", seconds=-5)
verify("an expired link does not", anon_client.get(urlparse(expired_link).path).status_code, 404)
with ctx.as_user(normal_user.id):
    instagram_account, tiktok_account = (accounts.get(accounts_by_platform["instagram"]["id"]),
        accounts.get(accounts_by_platform["tiktok"]["id"]))
    http_calls.clear()
    remote_id, url = accounts.instagram_upload(instagram_account, clips_dir / "clip01.mp4",
        "My caption", "job-12345678")
    media_call = next((conn for conn in http_calls if conn[1].endswith("/17841/media")))
    # Posting: Instagram Reels and TikTok privacy behaviour.
    verify("Instagram: a Reel from the signed link", (media_call[2]["media_type"],
        media_call[2]["video_url"].startswith(BASE_URL + "/pub/")), ("REELS", True))
    verify("Instagram: published, with its link", (remote_id, url), ("media1",
        "https://www.instagram.com/reel/abc/"))
    upload_calls.clear()
    tiktok_state.update(audited=False, status=0)
    remote_id, url = accounts.tiktok_upload(tiktok_account, clips_dir / "clip01.mp4",
        "My caption #fyp", "public")
    verify("TikTok: an app not yet reviewed posts privately instead of failing",
        (tiktok_state["init"]["post_info"]["privacy_level"], url), ("SELF_ONLY", ""))
    verify("TikTok: the whole file in one piece, with the right range", (len(upload_calls),
        upload_calls[0][2]["Content-Range"]), (1, "bytes 0-5999/6000"))
    verify("TikTok: the account says why posts are private",
        "private" in accounts.get(tiktok_account["id"]).get("detail", ""))
    tiktok_state.update(audited=True, status=0)
    remote_id, url = accounts.tiktok_upload(tiktok_account, clips_dir / "clip01.mp4", "My caption",
        "public")
    verify("TikTok: once reviewed, public, with the video's link",
        (tiktok_state["init"]["post_info"]["privacy_level"], url), ("PUBLIC_TO_EVERYONE",
        "https://www.tiktok.com/@streamerclips/video/7300"))
    verify("TikTok: big files go in pieces, the last taking the rest",
        accounts._tt_chunks(150000123), (10000000, 15))
    account_row = accounts.get(tiktok_account["id"])
    account_row["expires"] = 0
    accounts._put(account_row)
    accounts._tt_token(accounts.get(tiktok_account["id"]))
    verify("TikTok: an old sign-in is renewed, and the new refresh token kept",
        accounts.get(tiktok_account["id"])["refresh_token"], "tt-refresh-2")
response = admin_client.put("/api/apps", json={"platform": "instagram", "client_id": "",
    "client_secret": "", "config_id": "12ab"}, headers=ORIGIN_HEADER)

# Instagram through Facebook login, for newer Meta apps.
verify("a configuration id that is not digits is refused", response.status_code, 400)
response = admin_client.put("/api/apps", json={"platform": "instagram", "client_id": "",
    "client_secret": "newer-app-secret", "config_id": "1122334455667788"}, headers=ORIGIN_HEADER)
verify("the configuration id is saved with the app", (response.status_code,
    response.json()["instagram"]["facebook"]), (200, True))
verify("...and never sent back whole", "1122334455667788" in json.dumps(response.json()), False)
redirect, callback_response = run_connect_flow(user_client, "instagram", "fbcode")
query = parse_qs(redirect.query)
verify("Instagram (Facebook login): Facebook's page, asking by configuration, as a code",
    (redirect.netloc, query["config_id"][0], query["override_default_response_type"][0],
    query["response_type"][0]), ("www.facebook.com", "1122334455667788", "true", "code"))
verify("Instagram (Facebook login): connected",
    "connected=instagram" in callback_response.headers["location"])
verify("...and the person is asked to sign in, so they can choose Instagram", query.get("prompt"),
    ["login"])
facebook_account = next((account_item for account_item in user_client.get("/api/accounts").json(
    ) if account_item["name"] == "@fbclipper"))
verify("the shared Instagram account is listed with its type", facebook_account["detail"],
    "Business account")
verify("its token never reaches the page",
    any((token_text in user_client.get("/api/accounts").text for token_text in ("fb-short-token",
    "fb-long-token"))), False)
with ctx.as_user(normal_user.id):
    facebook_instagram = accounts.get(facebook_account["id"])
    verify("the short-lived token is swapped for a long-lived one", facebook_instagram["token"],
        "fb-long-token")
    http_calls.clear()
    remote_id, url = accounts.instagram_upload(facebook_instagram, clips_dir / "clip01.mp4",
        "From Facebook login", "job-12345678")
    media_call = next((conn for conn in http_calls if conn[1].endswith("/9001/media")))
    verify("posting goes through Facebook's address, as a Reel from the signed link",
        (media_call[1].startswith("https://graph.facebook.com/v21.0/"), media_call[2]["media_type"],
        media_call[2]["video_url"].startswith(BASE_URL + "/pub/")), (True, "REELS", True))
    verify("...and publishes", (remote_id, url), ("media1", "https://www.instagram.com/reel/abc/"))
    facebook_instagram["token_time"] = 0
    accounts._put(facebook_instagram)
    verify("an old token is renewed (the swap again) and the time reset",
        (accounts._ig_token(accounts.get(facebook_account["id"])),
        time.time() - accounts.get(facebook_account["id"])["token_time"] < 5), ("fb-long-token",
        True))
response = user_client.get("/oauth/instagram/callback", params={"code": "wrong",
    "state": parse_qs(urlparse(user_client.get(
    "/oauth/instagram/start").headers["location"]).query)["state"][0]})
verify("a wrong code says it was not connected", "connect_error" in response.headers["location"])

def facebook_variant(debug, pages, page_lookup):

    def g(url, params=None, headers=None, timeout=None):
        if url == "https://graph.facebook.com/v21.0/debug_token":
            return StubReply(200, {"data": debug})
        if url == "https://graph.facebook.com/v21.0/me/accounts":
            return StubReply(200, {"data": pages})
        if url.startswith("https://graph.facebook.com/v21.0/page"):
            return StubReply(200, page_lookup)
        if url == "https://graph.instagram.com/me":
            return StubReply(400, {"error": {"code": 190}})
        if url == "https://graph.facebook.com/v21.0/9002":
            return StubReply(200, {"id": "9002", "username": "pageclipper",
                "account_type": "MEDIA_CREATOR"})
        return stub_get(url, params, headers, timeout)
    return g


both_scopes = ["instagram_basic", "instagram_content_publish", "pages_show_list",
    "pages_read_engagement"]
accounts.httpx.get = facebook_variant({"user_id": "fbp", "scopes": both_scopes,
    "granular_scopes": [{"scope": "pages_show_list", "target_ids": ["page77"]}]}, [],
    {"id": "page77", "connected_instagram_account": {"id": "9002"}})
redirect, callback_response = run_connect_flow(user_client, "instagram", "fbcode")

# Finding the Instagram account after Facebook login, and the
# plain reasons given when there is none to find.
verify("an Instagram account linked to a Page shared through a business is found",
    "connected=instagram" in callback_response.headers["location"])
accounts.httpx.get = facebook_variant({"user_id": "fbp", "scopes": both_scopes,
    "granular_scopes": []}, [], {})
redirect, callback_response = run_connect_flow(user_client, "instagram", "fbcode")
verify("no Page shared: says to tick the Page", "Page" in callback_response.headers["location"] and
    "connect_error" in callback_response.headers["location"])
saved_variant_get = facebook_variant({"user_id": "fbp", "scopes": ["instagram_basic",
    "instagram_content_publish"], "granular_scopes": []}, [], {})
accounts.httpx.get = lambda url, params=None, headers=None, timeout=None: StubReply(200,
    {"data": [{"id": "9002"}]}) if url.endswith("/me/instagram_accounts") else saved_variant_get(
    url, params, headers, timeout)
redirect, callback_response = run_connect_flow(user_client, "instagram", "fbcode")
verify("a business sign-in with no Page: its Instagram account is still found",
    "connected=instagram" in callback_response.headers["location"])
accounts.httpx.get = facebook_variant({"user_id": "fbp", "scopes": both_scopes,
    "granular_scopes": []}, [{"id": "page1"}], {})
redirect, callback_response = run_connect_flow(user_client, "instagram", "fbcode")
verify("a Page without Instagram: says to link Instagram to it",
    "linked" in callback_response.headers["location"])
accounts.httpx.get = facebook_variant({"user_id": "fbp", "scopes": ["pages_show_list"],
    "granular_scopes": []}, [], {})
redirect, callback_response = run_connect_flow(user_client, "instagram", "fbcode")
verify("Instagram permission left unticked: says to leave every permission ticked",
    "ticked" in callback_response.headers["location"])
accounts.httpx.get = stub_get
import base64
import hashlib
import hmac as _hmac

def signed_request(uid, secret):
    payload_part = base64.urlsafe_b64encode(json.dumps({"user_id": uid,
        "algorithm": "HMAC-SHA256"}).encode()).rstrip(b'=').decode()
    signature_part = base64.urlsafe_b64encode(_hmac.new(secret.encode(), payload_part.encode(),
        hashlib.sha256).digest()).rstrip(b'=').decode()
    return f'{signature_part}.{payload_part}'


deletion_page = anon_client.get("/data-deletion")

# Meta's live-app requirements: deletion page and signed callbacks.
verify("a data-deletion page, public, says how to remove data", (deletion_page.status_code,
    "Disconnect" in deletion_page.text), (200, True))
current_secret = accounts.app_keys("instagram")[1]
with ctx.as_user(normal_user.id):
    facebook_account_row = accounts.get(facebook_account["id"])
    verify("the Instagram account remembers which Facebook person shared it",
        facebook_account_row.get("fb_user"), "")
    facebook_account_row["fb_user"] = "fbperson42"
    accounts._put(facebook_account_row)
response = anon_client.post("/webhooks/meta/data-deletion",
    data={"signed_request": signed_request("fbperson42", "wrong-secret")})
verify("a request not signed by Meta is refused", response.status_code, 400)
response = anon_client.post("/webhooks/meta/data-deletion",
    data={"signed_request": signed_request("fbperson42", current_secret)})
verify("Meta's deletion request: answered with a page and a confirmation code",
    (response.status_code, response.json()["url"].startswith(BASE_URL + "/data-deletion?code="),
    len(response.json()["confirmation_code"])), (200, True, 16))
verify("...and that person's Instagram account is gone",
    any((account_item["id"] == facebook_account["id"] for account_item in user_client.get(
    "/api/accounts").json())), False)
verify("...while other accounts stay",
    any((account_item["platform"] == "tiktok" for account_item in user_client.get(
    "/api/accounts").json())), True)
print("ALL PASSED" if not problems else f'{len(problems)} failed')
import shutil
db.engine.dispose()
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if problems else 0)
