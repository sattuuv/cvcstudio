"""Connected social accounts and per-user settings (alerts, posting pause).

Everything personal lives under users/<user>/accounts. Connecting an account
(YouTube, Instagram, TikTok, X, LinkedIn, Threads) is a one-click sign-in on
the platform's own page; the server operator registers one app per platform
(id + secret, from .env or Settings -> Connected apps) and those credentials
belong to the server, never to individual users.

Sign-in safety, in one place: every connect redirect carries a single-use
``state`` value bound to the user who started it (15 minutes), X additionally
uses PKCE (S256), tokens are stored server-side only in 0600 files, and when
a platform rotates a refresh token the replacement is saved immediately.
"""
import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx

from . import config, ctx

_lock = threading.RLock()
_states: dict = {}   # connect redirects in flight: state -> (user id, started at, platform)
_pkce: dict = {}     # X only: state -> the secret half of its PKCE proof

SECRET_KEYS = ("discord_webhook", "telegram_token")
SETTING_DEFAULTS = {"discord_webhook": "", "telegram_token": "", "telegram_chat": "", "paused": False,
                    "digest_hour": 8, "last_digest": "", "tour_done": False, "os_seen": False, "rated": False, "day_limit": 3}

YT_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
IG = "https://graph.instagram.com"
FB = "https://graph.facebook.com/v21.0"      # Instagram through Facebook login lives here
IG_UPLOAD = "https://rupload.facebook.com/ig-api-upload/v21.0"
IG_SCOPES = "instagram_business_basic,instagram_business_content_publish"
TT = "https://open.tiktokapis.com/v2"
TT_SCOPES = "user.info.basic,video.publish,video.upload"    # video.upload: clips sent to the TikTok drafts
XAPI = "https://api.x.com/2"
X_SCOPES = "tweet.read tweet.write users.read media offline.access"
LI_AUTH = "https://www.linkedin.com/oauth/v2"
LI_API = "https://api.linkedin.com"
LI_SCOPES = "openid profile w_member_social"
TH = "https://graph.threads.com"
TH_SCOPES = "threads_basic,threads_content_publish"
# "twitter" is X
PLATFORM_NAMES = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok", "twitter": "X", "linkedin": "LinkedIn",
                  "threads": "Threads"}

_WEEK = 7 * 86400          # Meta/Threads tokens live 60 days; renew weekly so they never lapse in use
_STATE_TTL = 900           # a connect redirect must come back within 15 minutes


# ------------------------------------------------------------------ small shared pieces
def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _until(tok: dict, default: int, margin: int) -> float:
    """When a token stops being trusted: its stated lifetime, less a safety margin."""
    return time.time() + int(tok.get("expires_in", default)) - margin


def _private_replace(path: Path, tmp: Path, text: str):
    """Write via a neighbouring temp file, owner-readable only, then swap into place:
    a crash mid-write can never leave a half-written token file behind."""
    tmp.write_text(text, encoding="utf-8")
    try:
        tmp.chmod(0o600)                 # these hold posting tokens: readable by the app only
    except OSError:
        pass
    tmp.replace(path)


def _wait(attempts: int, delay: float, step, timeout_message: str, sleep_first: bool = False):
    """Poll ``step`` until it returns (True, value); it may raise to stop early.
    Sleeping happens after every unfinished check (or before each, when asked),
    exactly as the platforms' processing loops always have."""
    for _ in range(attempts):
        if sleep_first:
            time.sleep(delay)
        done, value = step()
        if done:
            return value
        if not sleep_first:
            time.sleep(delay)
    raise RuntimeError(timeout_message)


def _check(r, what):
    if r.status_code >= 400:
        raise RuntimeError(f"{what} failed ({r.status_code}): {r.text[:300]}")
    return r


# ------------------------------------------------------------------ this user's files
def _dir() -> Path:
    d = config.user_dir(ctx.uid()) / "accounts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read(name, default):
    f = _dir() / name
    if not f.exists():
        return default
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return default


def _write(name, data):
    with _lock:
        d = _dir()
        _private_replace(d / name, d / (name + ".tmp"), json.dumps(data, indent=1))
        if name == "settings.json":
            _settings_mem[ctx.uid()] = {**SETTING_DEFAULTS, **data}
    ctx.bump()


# ------------------------------------------------------------------ the server's apps with each platform
# name -> (what the platform calls the id, what it calls the secret, .env names for both)
APPS = {"google": ("Client ID", "Client secret", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
        "instagram": ("Instagram app ID", "Instagram app secret", "CLIPVAULT_STUDIO_IG_APP_ID", "CLIPVAULT_STUDIO_IG_APP_SECRET"),
        "tiktok": ("Client key", "Client secret", "CLIPVAULT_STUDIO_TIKTOK_CLIENT_KEY", "CLIPVAULT_STUDIO_TIKTOK_CLIENT_SECRET"),
        "x": ("Client ID", "Client secret", "CLIPVAULT_STUDIO_X_CLIENT_ID", "CLIPVAULT_STUDIO_X_CLIENT_SECRET"),
        "linkedin": ("Client ID", "Primary client secret", "CLIPVAULT_STUDIO_LINKEDIN_CLIENT_ID", "CLIPVAULT_STUDIO_LINKEDIN_CLIENT_SECRET"),
        "threads": ("Threads app ID", "Threads app secret", "CLIPVAULT_STUDIO_THREADS_APP_ID", "CLIPVAULT_STUDIO_THREADS_APP_SECRET")}
APP_FOR = {"youtube": "google", "instagram": "instagram", "tiktok": "tiktok", "twitter": "x", "linkedin": "linkedin", "threads": "threads"}
_apps_seen = {"at": None, "data": {}}


def _apps_file() -> Path:
    return config.DATA_DIR / "apps.json"


def _apps_saved() -> dict:
    """Apps saved from the dashboard, re-read only when the file changes."""
    f = _apps_file()
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    if _apps_seen["at"] != at:
        try:
            data = json.loads(f.read_text(encoding="utf-8")) if at else {}
        except (OSError, ValueError):
            data = {}
        _apps_seen.update(at=at, data=data if isinstance(data, dict) else {})
    return _apps_seen["data"]


def _saved_app(name: str) -> dict:
    return _apps_saved().get(name) or {}


def app_keys(name: str) -> tuple:
    """(id, secret) of the server's app with this platform: what the dashboard saved, or else .env."""
    saved = _saved_app(name)
    if saved.get("id") and saved.get("secret"):
        return saved["id"], saved["secret"]
    if name == "google":
        return config.google_client()
    _id_label, _secret_label, id_env, secret_env = APPS[name]
    return (config.env(id_env) or "").strip(), (config.env(secret_env) or "").strip()


def ig_config() -> str:
    """The Facebook login configuration id for Instagram (set in the dashboard or CLIPVAULT_STUDIO_IG_CONFIG_ID). When there
    is one, Instagram connects through Facebook login; without it, through Instagram's own login."""
    return str(_saved_app("instagram").get("config") or config.env("CLIPVAULT_STUDIO_IG_CONFIG_ID") or "").strip()


def app_open(platform: str) -> bool:
    """Is this platform's app open to everyone? Yes unless an admin unticked it: until a platform approves an app
    only its testers can sign in, so ordinary users are then not offered a Connect button that would fail; admins
    always see it to test."""
    return bool(_saved_app(APP_FOR[platform]).get("open", True))


def can_connect(platform: str) -> bool:
    return all(app_keys(APP_FOR[platform]))


def redirect_for(platform: str) -> str:
    return f"{config.PUBLIC_URL}/oauth/{platform}/callback"


def _hint(value: str) -> str:
    return value[:6] + "…" if len(value) > 10 else value


def apps_public() -> dict:
    """For the setup panel: whether each app is set, never its secret."""
    out = {}
    for platform, name in APP_FOR.items():
        cid, secret = app_keys(name)
        out[platform] = {"ready": bool(cid and secret), "id_label": APPS[name][0], "secret_label": APPS[name][1],
                         "id_hint": _hint(cid), "redirect": redirect_for(platform),
                         "https": config.PUBLIC_URL.startswith("https://"),
                         "from_dashboard": bool(_saved_app(name).get("id")), "open": app_open(platform)}
    cfg = ig_config()
    out["instagram"].update(config_label="Login configuration ID (Facebook login, newer Meta apps)", facebook=bool(cfg),
                            config_hint=_hint(cfg))
    return out


def save_app(platform: str, cid: str, secret: str, config_id=None, opened=None) -> dict:
    """Save the server's app for a platform, from the dashboard. An empty secret keeps the saved one."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    name = APP_FOR[platform]
    cid, secret = str(cid or "").strip()[:200], str(secret or "").strip()[:300]
    old = _saved_app(name)
    if not cid and not secret:
        raise ValueError(f"Paste the {APPS[name][0]} and {APPS[name][1]}.")
    cid = cid or old.get("id", "")                # only a new secret typed: keep the saved id
    if not re.fullmatch(r"[\w.\-]{4,200}", cid):
        raise ValueError(f"Paste the {APPS[name][0]} exactly as the platform shows it.")
    secret = secret or (old.get("secret") if old.get("id") == cid else "")
    if not secret:
        raise ValueError(f"Paste the {APPS[name][1]} too.")
    cfg = str(config_id if config_id is not None else old.get("config", "")).strip()[:60]
    if cfg and not re.fullmatch(r"\d{5,30}", cfg):
        raise ValueError("The login configuration ID is only digits. Paste it exactly as Meta shows it.")
    with _lock:
        data = dict(_apps_saved())
        was_open = _saved_app(name).get("open", True)
        data[name] = {"id": cid, "secret": secret, "open": bool(opened) if opened is not None else was_open,
                      **({"config": cfg} if cfg and platform == "instagram" else {})}
        _private_replace(_apps_file(), _apps_file().with_suffix(".tmp"), json.dumps(data))
        _apps_seen["at"] = None
    return apps_public()


# ------------------------------------------------------------------ connect: out to the platform, and back
def _new_state(platform: str) -> str:
    now = time.time()
    for key in [k for k, v in list(_states.items()) if now - v[1] > _STATE_TTL]:
        _states.pop(key, None)
    # One person hammering Connect must not grow this without bound
    # (or slow every later Connect with the sweep above): keep only
    # their newest few sign-ins in flight, oldest dropped first.
    mine = sorted((v[1], k) for k, v in _states.items() if v[0] == ctx.uid())
    for _at, key in mine[:max(0, len(mine) - 19)]:
        _states.pop(key, None)
    for key in [k for k in list(_pkce) if k not in _states]:   # proofs whose sign-in was abandoned
        _pkce.pop(key, None)
    state = secrets.token_urlsafe(16)
    _states[state] = (ctx.uid(), now, platform)
    return state


def _take_state(state: str, platform: str):
    got = _states.pop(state or "", None)          # one-time: taken whether it passes or not
    if not got or got[0] != ctx.uid() or got[2] != platform or time.time() - got[1] > _STATE_TTL:
        raise ValueError("This sign-in has expired. Press Connect again.")


def connect_url(platform: str) -> str:
    """Where the Connect button sends the browser: the platform's own sign-in page."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    if not can_connect(platform):
        raise ValueError(f"Connecting {PLATFORM_NAMES[platform]} isn't set up on this server yet.")
    cid, _secret = app_keys(APP_FOR[platform])
    state, redirect = _new_state(platform), redirect_for(platform)
    if platform == "youtube":
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": YT_SCOPES,
            "access_type": "offline", "prompt": "consent", "state": state})
    if platform == "instagram" and ig_config():
        # exactly the login link Meta's dashboard gives for an "Instagram Login Compatible" configuration: the page
        # leads with "Continue with Instagram", so people sign in with Instagram, not a Facebook account
        return "https://www.facebook.com/dialog/oauth?" + urlencode({
            "client_id": cid, "config_id": ig_config(), "display": "popup", "override_default_response_type": "true",
            "redirect_uri": redirect, "response_type": "code", "state": state, "prompt": "login"})
    if platform == "instagram":
        return "https://www.instagram.com/oauth/authorize?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": IG_SCOPES, "state": state})
    if platform == "twitter":
        verifier = secrets.token_urlsafe(48)
        _pkce[state] = verifier
        challenge = _b64e(hashlib.sha256(verifier.encode()).digest())
        return "https://x.com/i/oauth2/authorize?" + urlencode({
            "response_type": "code", "client_id": cid, "redirect_uri": redirect, "scope": X_SCOPES, "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256"}, quote_via=quote)
    if platform == "linkedin":
        return f"{LI_AUTH}/authorization?" + urlencode({
            "response_type": "code", "client_id": cid, "redirect_uri": redirect, "scope": LI_SCOPES, "state": state}, quote_via=quote)
    if platform == "threads":
        return "https://threads.com/oauth/authorize?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": TH_SCOPES, "state": state})
    return "https://www.tiktok.com/v2/auth/authorize/?" + urlencode({
        "client_key": cid, "redirect_uri": redirect, "response_type": "code", "scope": TT_SCOPES, "state": state})


def connect_finish(platform: str, code: str, state: str) -> dict:
    _take_state(state, platform)
    verifier = _pkce.pop(state or "", "")
    code = (code or "").split("#")[0]           # Instagram and Threads add "#_" to the code
    if not code:
        raise ValueError("The platform did not send a sign-in code. Try again.")
    if platform == "twitter":
        return _x_finish(code, verifier)
    return {"youtube": _youtube_finish, "instagram": _instagram_finish, "tiktok": _tiktok_finish,
            "linkedin": _linkedin_finish, "threads": _threads_finish}[platform](code)


# ------------------------------------------------------------------ links the platforms can fetch a clip from
# Instagram and Threads take a video by address, not as an upload. Each address
# works for one clip, for one hour, and is signed, so it cannot be guessed or
# changed to reach anything else.
def _link_key() -> bytes:
    f = config.DATA_DIR / "link.key"
    if not f.exists():
        with _lock:
            if not f.exists():
                tmp = f.with_suffix(".tmp")
                tmp.write_bytes(secrets.token_bytes(32))
                try:
                    tmp.chmod(0o600)
                except OSError:
                    pass
                tmp.replace(f)
    return f.read_bytes()


def _sign(body: str) -> str:
    return _b64e(hmac.new(_link_key(), body.encode(), hashlib.sha256).digest()[:18])


def clip_link(job_id: str, file_name: str, seconds: int = 3600) -> str:
    body = _b64e(json.dumps([ctx.uid(), job_id, file_name, int(time.time() + seconds)],
                            separators=(",", ":")).encode())
    return f"{config.PUBLIC_URL}/pub/{body}.{_sign(body)}.mp4"


def read_clip_link(token: str):
    """(user id, job id, file name) for a valid, unexpired link, else None."""
    try:
        body, sig = token.split(".")
        if not hmac.compare_digest(sig, _sign(body)):
            return None
        uid, job_id, name, until = json.loads(_b64d(body))
        if time.time() > until or not re.fullmatch(r"[\w\-]+\.mp4", name):
            return None
        return uid, job_id, name
    except (ValueError, TypeError):
        return None


def _public_link_ok() -> bool:
    """Can a platform fetch a clip from this server? Only from a public https address."""
    return config.PUBLIC_URL.startswith("https://") and not any(
        h in config.PUBLIC_URL for h in ("localhost", "127.0.0.1", "[::1]", ".local", ".test"))


# ------------------------------------------------------------------ settings
_settings_mem: dict = {}
_BOOL_SETTINGS = ("paused", "tour_done", "os_seen", "rated")
_RANGED_SETTINGS = {"digest_hour": (0, 23), "day_limit": (1, 20)}   # day_limit: most posts the schedule takes on one day


def settings() -> dict:
    u = ctx.uid()
    if u not in _settings_mem:
        saved = _read("settings.json", {})
        _settings_mem[u] = {**SETTING_DEFAULTS, **(saved if isinstance(saved, dict) else {})}
    return dict(_settings_mem[u])


def save_settings(patch: dict) -> dict:
    with _lock:
        s = settings()
        for k, v in patch.items():
            if k not in SETTING_DEFAULTS:
                continue
            if k in _BOOL_SETTINGS:
                v = bool(v)
            elif k in _RANGED_SETTINGS:
                low, high = _RANGED_SETTINGS[k]
                v = max(low, min(high, int(v)))
            else:
                v = str(v).strip()[:300]
                if k == "discord_webhook" and v and not v.startswith("https://discord.com/api/webhooks/"):
                    raise ValueError("That doesn't look like a Discord webhook link.")
                if k in SECRET_KEYS and v == "":
                    continue  # blank means "keep what is saved"
            s[k] = v
        _write("settings.json", s)
        return s


def public_settings() -> dict:
    """Settings as the page may see them: secrets only as "is one saved"."""
    return {k: (bool(v) if k in SECRET_KEYS else v) for k, v in settings().items()}


# ------------------------------------------------------------------ the account store
def _all() -> list:
    rows = _read("accounts.json", [])
    if not isinstance(rows, list):
        return []
    return [a for a in rows if isinstance(a, dict) and a.get("platform") in PLATFORM_NAMES]


def get(aid):
    return next((a for a in _all() if a.get("id") == aid), None)


def list_accounts() -> list:
    out = []
    for a in _all():
        row = {"id": a["id"], "platform": a["platform"], "label": PLATFORM_NAMES[a["platform"]], "name": a["name"],
               "added": a["added"], "detail": a.get("detail", "")}
        if a["platform"] == "tiktok":
            # a TikTok account connected before drafts: connected once more, it can be sent drafts
            row["reconnect"] = "video.upload" not in a.get("scopes", "")
        out.append(row)
    return out


def _put(acc):
    with _lock:
        _write("accounts.json", [a for a in _all() if a.get("id") != acc["id"]] + [acc])


def remove(aid):
    with _lock:
        _write("accounts.json", [a for a in _all() if a.get("id") != aid])


def _save(acc: dict) -> dict:
    _put(acc)
    return acc


# ------------------------------------------------------------------ YouTube
def youtube_ready() -> bool:
    return can_connect("youtube")


def _google_token(form: dict, what: str) -> dict:
    cid, secret = app_keys("google")
    return _check(httpx.post("https://oauth2.googleapis.com/token",
                             data={"client_id": cid, "client_secret": secret, **form}, timeout=30), what).json()


def _youtube_finish(code: str) -> dict:
    tok = _google_token({"code": code, "redirect_uri": redirect_for("youtube"),
                         "grant_type": "authorization_code"}, "Google sign-in")
    if "refresh_token" not in tok:
        raise ValueError("Google did not return a long-lived sign-in. Remove ClipVault Studio's access in your Google account and connect again.")
    ch = _check(httpx.get("https://www.googleapis.com/youtube/v3/channels", params={"part": "snippet", "mine": "true"},
                          headers=_bearer(tok["access_token"]), timeout=30), "Reading the channel").json()
    if not ch.get("items"):
        raise ValueError("That Google account has no YouTube channel. Create one on YouTube, then connect again.")
    item = ch["items"][0]
    return _save({"id": f"yt_{item['id']}", "platform": "youtube", "name": item["snippet"]["title"], "added": time.time(),
                  "refresh_token": tok["refresh_token"], "access_token": tok["access_token"],
                  "expires": _until(tok, 3600, 60)})


def _yt_token(acc) -> str:
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    tok = _google_token({"refresh_token": acc["refresh_token"], "grant_type": "refresh_token"},
                        "Refreshing the YouTube sign-in")
    acc.update(access_token=tok["access_token"], expires=_until(tok, 3600, 60))
    _put(acc)
    return acc["access_token"]


def youtube_upload(acc, path: Path, title: str, description: str, tags: list, privacy: str, lang: str = "", recorded: float = 0):
    """Upload a clip as a Short. `lang`: the language spoken and written (two letters), so YouTube shows it to the
    right viewers and captions it properly; `recorded`: when the stream or video was recorded."""
    auth = _bearer(_yt_token(acc))
    clean = lambda text, limit: re.sub(r"[<>]", "", text)[:limit]   # noqa: E731 - YouTube rejects angle brackets
    meta = {"snippet": {"title": clean(title, 100) or "Clip", "description": clean(description, 4900),
                        "tags": tags[:15], "categoryId": "20"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False, "embeddable": True,
                       "publicStatsViewable": True, "license": "youtube", "containsSyntheticMedia": False}}
    if re.fullmatch(r"[a-z]{2}", lang or ""):
        meta["snippet"].update(defaultLanguage=lang, defaultAudioLanguage=lang)
    parts = "snippet,status"
    if recorded:
        meta["recordingDetails"] = {"recordingDate": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(recorded))}
        parts += ",recordingDetails"
    start = _check(httpx.post("https://www.googleapis.com/upload/youtube/v3/videos",
                              params={"uploadType": "resumable", "part": parts}, json=meta,
                              headers={**auth, "X-Upload-Content-Type": "video/mp4",
                                       "X-Upload-Content-Length": str(path.stat().st_size)}, timeout=60),
                   "Starting the YouTube upload")
    with path.open("rb") as f:
        done = _check(httpx.put(start.headers["Location"], content=f.read(),
                                headers={**auth, "Content-Type": "video/mp4"}, timeout=900),
                      "Uploading to YouTube").json()
    return done["id"], f"https://www.youtube.com/shorts/{done['id']}"


def _yt_video_rows(acc, ids: list, part: str, what: str):
    """Yield (batch of ids, rows YouTube returned for it), 50 ids at a time."""
    for i in range(0, len(ids), 50):
        batch = ids[i:i + 50]
        r = _check(httpx.get("https://www.googleapis.com/youtube/v3/videos",
                             params={"part": part, "id": ",".join(batch)},
                             headers=_bearer(_yt_token(acc)), timeout=30), what).json()
        yield batch, r.get("items", [])


def youtube_states(acc, ids: list) -> dict:
    """{video id: (state, why)} for uploaded videos: "processed" once YouTube has finished with it and it can be
    watched, "uploaded" while YouTube is still processing, or "failed" / "rejected" / "deleted" (why: YouTube's reason)."""
    out = {}
    for batch, items in _yt_video_rows(acc, ids, "status,processingDetails", "Checking the YouTube upload"):
        seen = set()
        for it in items:
            st = it.get("status") or {}
            seen.add(it["id"])
            state = st.get("uploadStatus") or "uploaded"
            if (it.get("processingDetails") or {}).get("processingStatus") == "failed":
                state = "failed"
            out[it["id"]] = (state, st.get("failureReason") or st.get("rejectionReason") or "")
        for v in batch:
            if v not in seen:
                out[v] = ("deleted", "")
    return out


def youtube_views(acc, ids: list) -> dict:
    out = {}
    for _batch, items in _yt_video_rows(acc, ids, "statistics", "Reading YouTube views"):
        for it in items:
            out[it["id"]] = int(it["statistics"].get("viewCount", 0))
    return out


# ------------------------------------------------------------------ Instagram (Instagram Login, professional accounts)
_IG_KINDS = {"BUSINESS": "Business account", "MEDIA_CREATOR": "Creator account"}


def _fb_long(token: str, cid: str = "", secret: str = "") -> str:
    """A short-lived Facebook token swapped for a long-lived (60 day) one; the same call renews a long-lived one."""
    if not cid:
        cid, secret = app_keys("instagram")
    r = _check(httpx.get(f"{FB}/oauth/access_token", params={"grant_type": "fb_exchange_token", "client_id": cid,
                                                            "client_secret": secret, "fb_exchange_token": token}, timeout=30),
               "Keeping the Instagram sign-in").json()
    return r.get("access_token") or token


def _fb_shared(token: str, cid: str, secret: str):
    """What the sign-in shared, from the token itself: (Instagram ids, Facebook user, scopes, Page ids)."""
    ids, page_ids, scopes, fb_user = [], [], set(), ""
    try:
        info = _check(httpx.get(f"{FB}/debug_token", params={"input_token": token, "access_token": f"{cid}|{secret}"}, timeout=30),
                      "Reading what was shared").json().get("data", {})
        fb_user = str(info.get("user_id") or "")
        scopes = set(info.get("scopes") or [])
        for g in info.get("granular_scopes") or []:
            sc = str(g.get("scope", ""))
            scopes.add(sc)
            targets = [str(i) for i in g.get("target_ids") or []]
            if sc.startswith("instagram"):
                ids += targets
            elif sc.startswith("pages_"):
                page_ids += targets
    except Exception:  # noqa: BLE001 - keep whatever was read; the Pages read below may still name the accounts
        pass
    return ids, fb_user, scopes, page_ids


def _fb_pages(token: str, page_ids: list) -> list:
    """The Pages the person manages, plus any shared through a business, each with its linked Instagram account."""
    fields = "instagram_business_account{id},connected_instagram_account{id}"
    try:
        pages = _check(httpx.get(f"{FB}/me/accounts", params={"fields": "id," + fields, "limit": 100, "access_token": token}, timeout=30),
                       "Reading the Instagram accounts").json().get("data", []) or []
    except Exception:  # noqa: BLE001
        pages = []
    seen = {str(p.get("id")) for p in pages}
    for pid in [p for p in dict.fromkeys(page_ids) if p not in seen][:20]:
        try:
            pages.append(_check(httpx.get(f"{FB}/{pid}", params={"fields": "id," + fields, "access_token": token}, timeout=30),
                                "Reading a Page").json())
        except Exception:  # noqa: BLE001
            pass
    return pages


def _page_ig_ids(pages: list) -> list:
    return [str(p[k]["id"]) for p in pages for k in ("instagram_business_account", "connected_instagram_account")
            if (p.get(k) or {}).get("id")]


def _instagram_finish_fb(code: str) -> dict:
    """Facebook login: the code becomes the person's access token (swapped for a 60-day one and renewed weekly), which
    names the Instagram accounts they shared; every one of them is connected, and the first is returned."""
    cid, secret = app_keys("instagram")
    tok = _check(httpx.get(f"{FB}/oauth/access_token", params={
        "client_id": cid, "client_secret": secret, "redirect_uri": redirect_for("instagram"), "code": code}, timeout=30),
        "Instagram sign-in").json()
    try:        # a person's token is swapped for a 60-day one; a business (system user) token never expires and stays as it is
        token = _fb_long(tok["access_token"], cid, secret)
    except Exception:  # noqa: BLE001
        token = tok["access_token"]
    ids, fb_user, scopes, page_ids = _fb_shared(token, cid, secret)
    pages = _fb_pages(token, page_ids)
    ids = list(dict.fromkeys(ids + _page_ig_ids(pages)))
    notes = []
    if not ids:     # a business (system user) sign-in: the Instagram account is an asset of that user, not behind a Page
        ids, notes = _ig_probe(token)
        if ids and ids[0] == "ig":      # only Instagram's own API knows this sign-in
            return _instagram_save(token)
    # what came back, for working out a failed connect (counts and permission names only, nothing personal)
    print(f"instagram connect: scopes={sorted(scopes)} pages={len(pages)} instagram={len(ids)} probe={notes}", flush=True)
    if not ids:
        why = f" (Meta shared: {', '.join(sorted(scopes)) or 'no permissions'}; Pages: {len(pages)}; {' '.join(notes)})"
        if scopes and not {"instagram_basic", "instagram_content_publish"} <= scopes:
            raise ValueError("Instagram was not shared. Connect again and leave every permission ticked." + why)
        if not pages:
            raise ValueError("No Instagram account was shared. Connect again and pick your Instagram account when Meta asks." + why)
        raise ValueError("The shared Facebook Page has no Instagram account linked. Link your Instagram Business or Creator "
                         "account to that Page (Instagram: Settings, Account type and tools, or the Page's settings), then connect again." + why)
    first = None
    for ig_id in ids[:5]:               # every shared account is connected; the first is returned
        acc = _instagram_save_fb(token, ig_id, fb_user)
        first = first or acc
    return first


def _ig_probe(token: str):
    """Other places a sign-in can name its Instagram accounts. Returns (ids, notes): ids is ["ig"] when only
    Instagram's own API answers; notes say what each place returned (codes and counts only, nothing personal)."""
    ids, notes = [], []
    sub = "id,instagram_business_account{id},connected_instagram_account{id}"
    tries = [("me", f"{FB}/me", {"fields": "id"}),
             # where Meta's Unified login (every app made since late 2026) lists the Instagram accounts it shared
             ("assigned_ig", f"{FB}/me/assigned_instagram_accounts", {"fields": "id", "limit": 100}),
             ("assigned_pages", f"{FB}/me/assigned_pages", {"fields": sub}),
             ("ig_accounts", f"{FB}/me/instagram_accounts", {"fields": "id"}),
             ("ig_business", f"{FB}/me/instagram_business_accounts", {"fields": "id"})]
    for name, url, params in tries:
        try:
            r = httpx.get(url, params={**params, "access_token": token}, timeout=20)
        except Exception:  # noqa: BLE001
            notes.append(f"{name}:x")
            continue
        try:
            j = r.json() or {}
        except Exception:  # noqa: BLE001
            j = {}
        if r.status_code >= 400:
            notes.append(f"{name}:{(j.get('error') or {}).get('code', r.status_code)}")
            continue
        rows = j.get("data") if isinstance(j.get("data"), list) else None
        notes.append(f"{name}:{len(rows) if rows is not None else 'ok'}")
        if name == "assigned_pages":
            ids += _page_ig_ids(rows or [])
        else:
            ids += [str(row["id"]) for row in rows or [] if row.get("id")]
    if not ids:
        try:
            r = httpx.get(f"{IG}/me", params={"fields": "user_id"}, headers=_bearer(token), timeout=20)
            notes.append(f"instagram_api:{r.status_code}")
            if r.status_code < 400 and r.json().get("user_id"):
                return ["ig"], notes
        except Exception:  # noqa: BLE001
            notes.append("instagram_api:x")
    return list(dict.fromkeys(ids)), notes


def _instagram_save_fb(token: str, ig_id: str, fb_user: str = "") -> dict:
    # account_type only exists on Instagram's own API; asking Facebook's for it fails the whole read
    me = _check(httpx.get(f"{FB}/{ig_id}", params={"fields": "id,username", "access_token": token}, timeout=30),
                "Reading the Instagram account").json()
    kind = str(me.get("account_type") or "")
    return _save({"id": f"ig_{me.get('id') or ig_id}", "platform": "instagram", "api": "facebook",
                  "name": "@" + str(me.get("username") or ig_id), "added": time.time(),
                  "user_id": str(me.get("id") or ig_id), "token": token, "token_time": time.time(),
                  "fb_user": fb_user, "detail": _IG_KINDS.get(kind.upper(), "")})


def meta_user(signed_request: str) -> str:
    """The Facebook user id inside a signed request from Meta (the removal and deletion callbacks), after checking
    it was signed with this app's secret. Raises ValueError if it was not."""
    try:
        sig, payload = (signed_request or "").split(".", 1)
        want = _b64e(hmac.new(app_keys("instagram")[1].encode(), payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, want):
            raise ValueError
        return str(json.loads(_b64d(payload))["user_id"])
    except Exception:  # noqa: BLE001
        raise ValueError("That request was not signed by Meta.") from None


def forget_facebook_user(fb_user: str) -> int:
    """Remove every Instagram account connected by this Facebook person, for whoever in ClipVault Studio connected it."""
    if not fb_user:
        return 0
    removed = 0
    users = config.DATA_DIR / "users"
    for d in users.iterdir() if users.is_dir() else []:
        f = d / "accounts" / "accounts.json"
        try:
            items = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(items, list):
            continue
        keep = [a for a in items if not (isinstance(a, dict) and a.get("platform") == "instagram" and a.get("fb_user") == fb_user)]
        if len(keep) != len(items):
            with _lock:
                _private_replace(f, f.with_suffix(".tmp"), json.dumps(keep, indent=1))
            removed += len(items) - len(keep)
    return removed


def _instagram_finish(code: str) -> dict:
    if ig_config():
        return _instagram_finish_fb(code)
    cid, secret = app_keys("instagram")
    short = _check(httpx.post("https://api.instagram.com/oauth/access_token", data={
        "client_id": cid, "client_secret": secret, "grant_type": "authorization_code",
        "redirect_uri": redirect_for("instagram"), "code": code}, timeout=30), "Instagram sign-in").json()
    if isinstance(short.get("data"), list) and short["data"]:
        short = short["data"][0]
    if "instagram_business_content_publish" not in str(short.get("permissions", "instagram_business_content_publish")):
        raise ValueError("ClipVault Studio needs permission to publish. Connect again and leave every box ticked.")
    long = _check(httpx.get(f"{IG}/access_token", params={"grant_type": "ig_exchange_token", "client_secret": secret,
                                                          "access_token": short["access_token"]}, timeout=30),
                  "Keeping the Instagram sign-in").json()
    return _instagram_save(long["access_token"])


def _instagram_save(token: str) -> dict:
    me = _check(httpx.get(f"{IG}/me", params={"fields": "user_id,username,account_type"},
                          headers=_bearer(token), timeout=30), "Reading the Instagram account").json()
    kind = str(me.get("account_type") or "")
    return _save({"id": f"ig_{me['user_id']}", "platform": "instagram", "name": "@" + me["username"], "added": time.time(),
                  "user_id": str(me["user_id"]), "token": token, "token_time": time.time(),
                  "detail": _IG_KINDS.get(kind.upper(), "")})


def instagram_add(token: str) -> dict:
    """An account added with a token pasted from the Meta app dashboard (older way; Connect is the normal one)."""
    return _instagram_save(token.strip())


def _ig_host(acc) -> str:
    return FB if acc.get("api") == "facebook" else IG


def _ig_token(acc) -> str:
    """The current token, renewed weekly so it never lapses while ClipVault Studio is used.
    A failed renewal keeps the current token until it truly expires."""
    if time.time() - acc.get("token_time", 0) > _WEEK:
        try:
            if acc.get("api") == "facebook":
                fresh = _fb_long(acc["token"])
            else:
                fresh = _check(httpx.get(f"{IG}/refresh_access_token", params={"grant_type": "ig_refresh_token"},
                                         headers=_bearer(acc["token"]), timeout=30), "Refreshing").json()["access_token"]
            acc.update(token=fresh, token_time=time.time())
            _put(acc)
        except Exception:  # noqa: BLE001
            pass
    return acc["token"]


def instagram_upload(acc, path: Path, caption: str, job_id: str = ""):
    """A Reel. On a public site Instagram fetches the clip from a one-hour signed link; on a computer it cannot
    reach, the file is sent instead (only possible for some app types)."""
    token = _ig_token(acc)
    auth = _bearer(token)
    uid, host = acc["user_id"], _ig_host(acc)
    if _public_link_ok() and job_id:
        box = _check(httpx.post(f"{host}/{uid}/media", data={"media_type": "REELS", "video_url": clip_link(job_id, path.name),
                                                             "caption": caption[:2200], "share_to_feed": "true"},
                                headers=auth, timeout=60), "Starting the Instagram post").json()
    else:
        box = _check(httpx.post(f"{host}/{uid}/media", data={"media_type": "REELS", "upload_type": "resumable",
                                                             "caption": caption[:2200], "share_to_feed": "true"},
                                headers=auth, timeout=60), "Starting the Instagram upload").json()
        with path.open("rb") as f:
            _check(httpx.post(f"{IG_UPLOAD}/{box['id']}", content=f.read(),
                              headers={"Authorization": f"OAuth {token}", "offset": "0",
                                       "file_size": str(path.stat().st_size)}, timeout=900),
                   "Uploading to Instagram (posting from a computer needs a public https address)")

    def processed():
        st = _check(httpx.get(f"{host}/{box['id']}", params={"fields": "status_code,status"}, headers=auth, timeout=30),
                    "Checking the Instagram upload").json()
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram rejected the video: {st.get('status', st['status_code'])}")
        return st.get("status_code") in ("FINISHED", "PUBLISHED"), None

    _wait(90, 6, processed, "Instagram took too long to process the video.")
    pub = _check(httpx.post(f"{host}/{uid}/media_publish", data={"creation_id": box["id"]}, headers=auth, timeout=60),
                 "Publishing on Instagram").json()
    link = ""
    try:
        link = httpx.get(f"{host}/{pub['id']}", params={"fields": "permalink"}, headers=auth, timeout=30).json().get("permalink", "")
    except Exception:  # noqa: BLE001
        pass
    return pub["id"], link


def instagram_views(acc, media_id: str):
    r = httpx.get(f"{_ig_host(acc)}/{media_id}/insights", params={"metric": "views"},
                  headers=_bearer(_ig_token(acc)), timeout=30)
    if r.status_code != 200:
        return None
    data = r.json().get("data", [])
    return int(data[0]["values"][0]["value"]) if data else None


# ------------------------------------------------------------------ TikTok (Login Kit + Content Posting API)
def _tt(r, what):
    """TikTok answers with an "error" object even on success; anything but "ok" is a failure."""
    try:
        data = r.json()
    except ValueError:
        data = {}
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    if r.status_code >= 400 or (err and err.get("code") not in (None, "ok")) or isinstance(data.get("error"), str):
        code = err.get("code") or data.get("error") or r.status_code
        msg = err.get("message") or data.get("error_description") or r.text[:200]
        e = RuntimeError(f"{what} failed ({code}): {msg}")
        e.code = code
        raise e
    return data


def _tt_tokens(form: dict) -> dict:
    cid, secret = app_keys("tiktok")
    return _tt(httpx.post(f"{TT}/oauth/token/", data={"client_key": cid, "client_secret": secret, **form},
                          headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30), "TikTok sign-in")


def _tiktok_finish(code: str) -> dict:
    tok = _tt_tokens({"code": code, "grant_type": "authorization_code", "redirect_uri": redirect_for("tiktok")})
    if "video.publish" not in str(tok.get("scope", "")):
        raise ValueError("ClipVault Studio needs permission to post videos. Connect again and allow posting.")
    acc = {"id": f"tt_{tok['open_id']}", "platform": "tiktok", "name": "TikTok account", "added": time.time(),
           "open_id": tok["open_id"], "access_token": tok["access_token"], "refresh_token": tok["refresh_token"],
           "scopes": str(tok.get("scope", "")), "expires": _until(tok, 7200, 120)}
    try:
        info = _tiktok_creator(acc)
        acc["name"] = "@" + info["creator_username"] if info.get("creator_username") else info.get("creator_nickname") or acc["name"]
    except Exception:  # noqa: BLE001 - the name is only for showing
        pass
    return _save(acc)


def _tt_token(acc) -> str:
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    tok = _tt_tokens({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]})
    # every refresh hands out a new refresh token and retires the old one: keep the new one straight away
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token", acc["refresh_token"]),
               expires=_until(tok, 7200, 120))
    _put(acc)
    return acc["access_token"]


def _tt_post(acc, path_, body, what):
    return _tt(httpx.post(f"{TT}{path_}", json=body, timeout=60,
                          headers={**_bearer(_tt_token(acc)), "Content-Type": "application/json; charset=UTF-8"}),
               what).get("data") or {}


def _tiktok_creator(acc) -> dict:
    return _tt_post(acc, "/post/publish/creator_info/query/", {}, "Reading the TikTok account")


# ClipVault Studio's visibility setting -> what TikTok calls it, best first
TT_PRIVACY = {"public": ["PUBLIC_TO_EVERYONE", "FOLLOWER_OF_CREATOR", "MUTUAL_FOLLOW_FRIENDS"],
              "unlisted": ["MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR"], "private": ["SELF_ONLY"]}
TT_LEVELS = ("PUBLIC_TO_EVERYONE", "FOLLOWER_OF_CREATOR", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY")


def _tt_chunks(size: int) -> tuple:
    """(chunk size, how many). Up to 64 MB goes in one piece; bigger files in 10 MB pieces, the last one taking the rest."""
    if size <= 64_000_000:
        return size, 1
    return 10_000_000, size // 10_000_000


def _tt_source(path: Path):
    """(size, chunk, count, the source_info TikTok's init calls want)."""
    size = path.stat().st_size
    chunk, count = _tt_chunks(size)
    return size, chunk, count, {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}


def _tt_send(box: dict, path: Path, size: int, chunk: int, count: int):
    with path.open("rb") as f:
        for n in range(count):
            first = n * chunk
            last = size - 1 if n == count - 1 else first + chunk - 1
            part = f.read(last - first + 1)
            r = httpx.put(box["upload_url"], content=part, timeout=900, headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(part)), "Content-Range": f"bytes {first}-{last}/{size}"})
            if r.status_code not in (200, 201, 206):
                raise RuntimeError(f"Uploading to TikTok failed ({r.status_code}): {r.text[:200]}")


def _tt_wait(acc, publish_id: str, done: tuple, timeout_message: str = "TikTok took too long with the video.") -> dict:
    def step():
        st = _tt_post(acc, "/post/publish/status/fetch/", {"publish_id": publish_id}, "Checking the TikTok post")
        if st.get("status") == "FAILED":
            raise RuntimeError(f"TikTok did not publish the video: {st.get('fail_reason') or 'no reason given'}")
        return st.get("status") in done, st

    return _wait(120, 5, step, timeout_message)


def _tt_result(box: dict, st: dict, info: dict):
    ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
    user = info.get("creator_username") or ""
    url = f"https://www.tiktok.com/@{user}/video/{ids[0]}" if ids and user else ""
    return str(ids[0]) if ids else box["publish_id"], url


def _tt_unaudited(e) -> bool:
    return "unaudited" in str(getattr(e, "code", ""))


def tiktok_upload(acc, path: Path, caption: str, privacy: str = "public"):
    info = _tiktok_creator(acc)
    options = info.get("privacy_level_options") or ["SELF_ONLY"]
    level = next((p for p in TT_PRIVACY.get(privacy, ["SELF_ONLY"]) if p in options),
                 "SELF_ONLY" if "SELF_ONLY" in options else options[0])
    size, chunk, count, source = _tt_source(path)

    def init(lv):
        return _tt_post(acc, "/post/publish/video/init/", {
            "post_info": {"title": caption[:2200], "privacy_level": lv, "disable_duet": False, "disable_comment": False,
                          "disable_stitch": False, "video_cover_timestamp_ms": 1000},
            "source_info": source}, "Starting the TikTok post")

    note = ""
    try:
        box = init(level)
    except RuntimeError as e:
        # A TikTok app that has not passed TikTok's review can only post privately: post privately, and say so.
        if not _tt_unaudited(e) or level == "SELF_ONLY" or "SELF_ONLY" not in options:
            raise
        level, note = "SELF_ONLY", "Posted as private: this server's TikTok app hasn't passed TikTok's review yet."
        box = init(level)
    _tt_send(box, path, size, chunk, count)
    st = _tt_wait(acc, box["publish_id"], ("PUBLISH_COMPLETE",), "TikTok took too long to publish the video.")
    if note:
        acc["detail"] = "Posts are private until this server's TikTok app is reviewed"
        _put(acc)
    return _tt_result(box, st, info)


def tiktok_info(aid) -> dict:
    """What TikTok says about an account, for the posting screen: asked fresh every time the screen opens."""
    acc = get(aid)
    if not acc or acc.get("platform") != "tiktok":
        raise ValueError("That TikTok account isn't connected.")
    d = _tiktok_creator(acc)
    return {"nickname": d.get("creator_nickname") or acc["name"], "username": d.get("creator_username") or "",
            "privacy": [x for x in d.get("privacy_level_options") or [] if x in TT_LEVELS],
            "comment_off": bool(d.get("comment_disabled")), "duet_off": bool(d.get("duet_disabled")),
            "stitch_off": bool(d.get("stitch_disabled")), "max_seconds": int(d.get("max_video_post_duration_sec") or 0)}


def tiktok_choices(raw):
    """What was chosen on the posting screen for TikTok: {"mode": "draft"} (the clip goes to the person's TikTok
    drafts), or the person's own choices for a post straight from ClipVault Studio. None when nothing was chosen (automatic
    posts): then it is posted the way it always was (tiktok_upload)."""
    if not isinstance(raw, dict) or raw.get("mode") not in ("draft", "direct"):
        return None
    if raw["mode"] == "draft":
        return {"mode": "draft"}
    if raw.get("privacy") not in TT_LEVELS:
        raise ValueError("Choose who can see the TikTok post.")
    out = {"mode": "direct", "privacy": raw["privacy"], "title": str(raw.get("title") or "").strip()[:2200],
           **{k: raw.get(k) is True for k in ("comment", "duet", "stitch", "own_brand", "branded")}}
    if raw.get("disclose") is not True:
        out["own_brand"] = out["branded"] = False
    elif not (out["own_brand"] or out["branded"]):
        raise ValueError("Say if the video promotes yourself, a third party, or both.")
    if out["branded"] and out["privacy"] == "SELF_ONLY":
        raise ValueError("Branded content visibility cannot be set to private.")
    return out


def tiktok_draft(acc, path: Path):
    """The clip sent to the person's TikTok inbox: they finish it (words, who can see it) and post it in TikTok."""
    if "video.upload" not in acc.get("scopes", ""):
        raise ValueError("Connect this TikTok account again (Settings, Connected apps) so clips can go to its drafts.")
    size, chunk, count, source = _tt_source(path)
    box = _tt_post(acc, "/post/publish/inbox/video/init/", {"source_info": source}, "Sending the clip to TikTok")
    _tt_send(box, path, size, chunk, count)
    _tt_wait(acc, box["publish_id"], ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"))
    return box["publish_id"], ""


def tiktok_direct(acc, path: Path, choices: dict):
    """A post straight from ClipVault Studio, exactly as the person chose it on the posting screen (tiktok_choices)."""
    info = _tiktok_creator(acc)
    level = choices["privacy"]
    if level not in (info.get("privacy_level_options") or []):
        raise ValueError("TikTok no longer offers that choice of who can see it. Post it again and choose again.")
    most = float(info.get("max_video_post_duration_sec") or 0)
    from . import media
    if most and media.probe(path)["duration"] > most + 0.5:
        raise ValueError(f"This TikTok account can post videos up to {int(most)} seconds. Make the clip shorter.")
    size, chunk, count, source = _tt_source(path)
    try:
        box = _tt_post(acc, "/post/publish/video/init/", {
            "post_info": {"title": choices["title"], "privacy_level": level,
                          "disable_comment": not choices["comment"] or bool(info.get("comment_disabled")),
                          "disable_duet": not choices["duet"] or bool(info.get("duet_disabled")),
                          "disable_stitch": not choices["stitch"] or bool(info.get("stitch_disabled")),
                          "brand_organic_toggle": choices["own_brand"], "brand_content_toggle": choices["branded"],
                          "video_cover_timestamp_ms": 1000},
            "source_info": source}, "Starting the TikTok post")
    except RuntimeError as e:
        if _tt_unaudited(e):
            raise ValueError("This server's TikTok app hasn't passed TikTok's review yet, so it can only post as "
                             "Only you. Choose Only you, or post this clip again with Send to my drafts.")
        raise
    _tt_send(box, path, size, chunk, count)
    st = _tt_wait(acc, box["publish_id"], ("PUBLISH_COMPLETE",))
    return _tt_result(box, st, info)


def _fit(text: str, n: int) -> str:
    """The post text cut to what the network allows, ending on "…" when shortened."""
    text = (text or "").strip()
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


# ------------------------------------------------------------------ X (OAuth 2.0 with PKCE, v2 media upload)
def _x_tokens(form: dict) -> dict:
    cid, secret = app_keys("x")
    return _check(httpx.post(f"{XAPI}/oauth2/token", data={**form, "client_id": cid}, auth=(cid, secret), timeout=30),
                  "X sign-in").json()


def _x_finish(code: str, verifier: str) -> dict:
    if not verifier:
        raise ValueError("This sign-in has expired. Press Connect again.")
    tok = _x_tokens({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_for("twitter"),
                     "code_verifier": verifier})
    scope = str(tok.get("scope", ""))
    if "tweet.write" not in scope or not ("media" in scope.split() or "media.write" in scope.split()):
        raise ValueError("ClipVault Studio needs permission to post and upload videos. Connect again and allow both.")
    me = _check(httpx.get(f"{XAPI}/users/me", headers=_bearer(tok["access_token"]), timeout=30),
                "Reading the X account").json().get("data") or {}
    return _save({"id": f"x_{me['id']}", "platform": "twitter", "name": "@" + me.get("username", "account"), "added": time.time(),
                  "user_id": str(me["id"]), "username": me.get("username", ""), "access_token": tok["access_token"],
                  "refresh_token": tok.get("refresh_token", ""), "expires": _until(tok, 7200, 120)})


def _x_token(acc) -> str:
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    if not acc.get("refresh_token"):
        raise RuntimeError("The X sign-in has ended. Connect X again in Settings, Connected apps.")
    tok = _x_tokens({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]})
    # X hands out a new refresh token each time and retires the old one: keep the new one straight away
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token", acc["refresh_token"]),
               expires=_until(tok, 7200, 120))
    _put(acc)
    return acc["access_token"]


X_CHUNK = 4 * 1024 * 1024        # X takes pieces of up to 8 MB; 4 MB keeps each request quick


def _x_processing(auth: dict, mid: str):
    """Wait until X has processed the uploaded video, asking as often as X suggests."""
    info = (_check(httpx.post(f"{XAPI}/media/upload/{mid}/finalize", headers=auth, timeout=60), "Finishing the X upload")
            .json().get("data") or {}).get("processing_info")
    for _ in range(120):
        if not info or info.get("state") == "succeeded":
            return
        if info.get("state") == "failed":
            why = (info.get("error") or {}).get("message") if isinstance(info.get("error"), dict) else ""
            raise RuntimeError(f"X couldn't process the video{': ' + why if why else '.'}")
        time.sleep(max(1, min(30, int(info.get("check_after_secs") or 5))))
        info = (_check(httpx.get(f"{XAPI}/media/upload", params={"command": "STATUS", "media_id": mid}, headers=auth, timeout=30),
                       "Checking the X upload").json().get("data") or {}).get("processing_info")
    raise RuntimeError("X took too long to process the video.")


def x_upload(acc, path: Path, text: str):
    """A video post on X: the file goes up in pieces, X processes it, then the post is made with it."""
    auth = _bearer(_x_token(acc))
    box = _check(httpx.post(f"{XAPI}/media/upload/initialize",
                            json={"media_type": "video/mp4", "total_bytes": path.stat().st_size,
                                  "media_category": "tweet_video"},
                            headers=auth, timeout=60), "Starting the X upload").json()
    mid = str((box.get("data") or {}).get("id") or "")
    if not mid:
        raise RuntimeError("X didn't say where to upload the video.")
    with path.open("rb") as f:
        segment = 0
        while part := f.read(X_CHUNK):
            _check(httpx.post(f"{XAPI}/media/upload/{mid}/append", data={"segment_index": str(segment)},
                              files={"media": ("clip.mp4", part, "application/octet-stream")}, headers=auth, timeout=300),
                   "Uploading to X")
            segment += 1
    _x_processing(auth, mid)
    post = _check(httpx.post(f"{XAPI}/tweets", json={"text": _fit(text, 280), "media": {"media_ids": [mid]}},
                             headers=auth, timeout=60), "Posting on X").json().get("data") or {}
    pid = str(post.get("id") or "")
    user = acc.get("username") or ""
    return pid, (f"https://x.com/{user}/status/{pid}" if pid and user else "")


# ------------------------------------------------------------------ LinkedIn (OpenID sign-in, Videos and Posts APIs)
def _li_headers(acc) -> dict:
    return {**_bearer(_li_token(acc)), "LinkedIn-Version": config.LINKEDIN_VERSION,
            "X-Restli-Protocol-Version": "2.0.0"}


def _li_token_request(form: dict, what: str) -> dict:
    cid, secret = app_keys("linkedin")
    return _check(httpx.post(f"{LI_AUTH}/accessToken", data={**form, "client_id": cid, "client_secret": secret},
                             timeout=30), what).json()


def _linkedin_finish(code: str) -> dict:
    tok = _li_token_request({"grant_type": "authorization_code", "code": code,
                             "redirect_uri": redirect_for("linkedin")}, "LinkedIn sign-in")
    if "w_member_social" not in str(tok.get("scope", "w_member_social")):
        raise ValueError("ClipVault Studio needs permission to post. Connect again and allow it.")
    me = _check(httpx.get(f"{LI_API}/v2/userinfo", headers=_bearer(tok["access_token"]), timeout=30),
                "Reading the LinkedIn profile").json()
    until = _until(tok, 5184000, 3600)
    return _save({"id": f"li_{me['sub']}", "platform": "linkedin", "name": me.get("name") or "LinkedIn profile",
                  "added": time.time(), "urn": f"urn:li:person:{me['sub']}", "access_token": tok["access_token"],
                  "refresh_token": tok.get("refresh_token", ""), "expires": until,
                  "detail": "Connect again by " + time.strftime("%d %b %Y", time.localtime(until))})


def _li_token(acc) -> str:
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    if not acc.get("refresh_token"):
        # LinkedIn gives ordinary apps a 60-day sign-in with no way to renew it in the background
        raise RuntimeError("The LinkedIn sign-in has ended (LinkedIn makes it last 60 days). Connect LinkedIn again in "
                           "Settings, Connected apps, then retry.")
    tok = _li_token_request({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]},
                            "Refreshing the LinkedIn sign-in")
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token", acc["refresh_token"]),
               expires=_until(tok, 5184000, 3600))
    _put(acc)
    return acc["access_token"]


_LITTLE = re.compile(r"([\\|{}@\[\]()<>#*_~])")


def _li_text(text: str) -> str:
    """LinkedIn reads post text in its own format, where these characters mean something: they are escaped, so the
    text shows exactly as written."""
    return _LITTLE.sub(r"\\\1", _fit(text, 2900))


def _li_send_parts(path: Path, steps: list) -> list:
    """Upload each part LinkedIn asked for, returning the etags it answers with."""
    tags = []
    with path.open("rb") as f:
        for st in steps:
            first, last = int(st["firstByte"]), int(st["lastByte"])
            f.seek(first)
            r = httpx.put(st["uploadUrl"], content=f.read(last - first + 1), timeout=600,
                          headers={"Content-Type": "application/octet-stream"})
            if r.status_code >= 400:
                raise RuntimeError(f"Uploading to LinkedIn failed ({r.status_code}).")
            tags.append(r.headers.get("etag", ""))
    return tags


def linkedin_upload(acc, path: Path, text: str, title: str):
    """A video post on the member's own LinkedIn profile."""
    h = _li_headers(acc)
    init = _check(httpx.post(f"{LI_API}/rest/videos", params={"action": "initializeUpload"}, headers=h, timeout=60, json={
        "initializeUploadRequest": {"owner": acc["urn"], "fileSizeBytes": path.stat().st_size,
                                    "uploadCaptions": False, "uploadThumbnail": False}}),
        "Starting the LinkedIn upload").json().get("value") or {}
    video, steps = init.get("video"), init.get("uploadInstructions") or []
    if not video or not steps:
        raise RuntimeError("LinkedIn didn't say where to upload the video.")
    tags = _li_send_parts(path, steps)
    _check(httpx.post(f"{LI_API}/rest/videos", params={"action": "finalizeUpload"}, headers=h, timeout=60, json={
        "finalizeUploadRequest": {"video": video, "uploadToken": init.get("uploadToken", ""), "uploadedPartIds": tags}}),
        "Finishing the LinkedIn upload")

    def available():
        st = _check(httpx.get(f"{LI_API}/rest/videos/{quote(video, safe='')}", headers=h, timeout=30),
                    "Checking the LinkedIn upload").json()
        if st.get("status") == "PROCESSING_FAILED":
            raise RuntimeError(f"LinkedIn couldn't process the video: {st.get('processingFailureReason') or 'no reason given'}")
        return st.get("status") == "AVAILABLE", None

    _wait(120, 5, available, "LinkedIn took too long to process the video.")
    r = _check(httpx.post(f"{LI_API}/rest/posts", headers=h, timeout=60, json={
        "author": acc["urn"], "commentary": _li_text(text), "visibility": "PUBLIC",
        "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
        "content": {"media": {"title": (title or "Clip")[:200], "id": video}},
        "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}), "Posting on LinkedIn")
    urn = r.headers.get("x-restli-id", "")
    return urn, (f"https://www.linkedin.com/feed/update/{urn}/" if urn else "")


# ------------------------------------------------------------------ Threads (Meta's Threads API)
def _threads_finish(code: str) -> dict:
    cid, secret = app_keys("threads")
    short = _check(httpx.post(f"{TH}/oauth/access_token", data={
        "client_id": cid, "client_secret": secret, "grant_type": "authorization_code",
        "redirect_uri": redirect_for("threads"), "code": code}, timeout=30), "Threads sign-in").json()
    long = _check(httpx.get(f"{TH}/access_token", params={"grant_type": "th_exchange_token", "client_secret": secret,
                                                          "access_token": short["access_token"]}, timeout=30),
                  "Keeping the Threads sign-in").json()
    uid = str(short.get("user_id") or "")
    me = _check(httpx.get(f"{TH}/v1.0/{uid or 'me'}", params={"fields": "id,username"},
                          headers=_bearer(long["access_token"]), timeout=30), "Reading the Threads profile").json()
    uid = str(me.get("id") or uid)
    return _save({"id": f"th_{uid}", "platform": "threads", "name": "@" + (me.get("username") or "threads"),
                  "added": time.time(), "user_id": uid, "token": long["access_token"], "token_time": time.time()})


def _th_token(acc) -> str:
    if time.time() - acc.get("token_time", 0) > _WEEK:      # tokens last 60 days; renewed weekly so they never lapse
        try:
            r = _check(httpx.get(f"{TH}/refresh_access_token", params={"grant_type": "th_refresh_token", "access_token": acc["token"]},
                                 timeout=30), "Refreshing").json()
            acc.update(token=r["access_token"], token_time=time.time())
            _put(acc)
        except Exception:  # noqa: BLE001 - keep using the current token until it truly expires
            pass
    return acc["token"]


TH_REASONS = {"FAILED_DOWNLOADING_VIDEO": "Threads couldn't download the clip from this server.",
              "INVALID_DURATION": "Threads takes videos of up to 5 minutes.", "INVALID_ASPEC_RATIO": "Threads didn't accept the video's shape.",
              "FAILED_PROCESSING_VIDEO": "Threads couldn't process the video.", "FAILED_PROCESSING_AUDIO": "Threads couldn't process the sound."}


def threads_upload(acc, path: Path, text: str, job_id: str):
    """A video post on Threads. Threads fetches the clip itself, from a one-hour signed link to this server."""
    if not _public_link_ok():
        raise RuntimeError("Threads fetches the clip from this server, so ClipVault Studio needs a public https address "
                           "(CLIPVAULT_STUDIO_PUBLIC_URL).")
    auth = _bearer(_th_token(acc))
    uid = acc["user_id"]
    box = _check(httpx.post(f"{TH}/v1.0/{uid}/threads", data={"media_type": "VIDEO", "video_url": clip_link(job_id, path.name),
                                                              "text": _fit(text, 500)}, headers=auth, timeout=60),
                 "Starting the Threads post").json()

    def processed():
        st = _check(httpx.get(f"{TH}/v1.0/{box['id']}", params={"fields": "status,error_message"}, headers=auth, timeout=30),
                    "Checking the Threads post").json()
        if st.get("status") in ("ERROR", "EXPIRED"):
            why = st.get("error_message") or st["status"]
            raise RuntimeError(TH_REASONS.get(why) or f"Threads didn't accept the video ({why}).")
        return st.get("status") in ("FINISHED", "PUBLISHED"), None

    _wait(60, 10, processed, "Threads took too long to process the video.", sleep_first=True)
    pub = _check(httpx.post(f"{TH}/v1.0/{uid}/threads_publish", data={"creation_id": box["id"]}, headers=auth, timeout=60),
                 "Publishing on Threads").json()
    link = ""
    try:
        link = httpx.get(f"{TH}/v1.0/{pub['id']}", params={"fields": "permalink"}, headers=auth, timeout=30).json().get("permalink", "")
    except Exception:  # noqa: BLE001 - the post is up; the link is only for showing
        pass
    return pub["id"], link
