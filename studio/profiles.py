"""Who a creator is, and whether they are live right now.

Given a channel link, this module reads the public profile behind it --
display name, picture, follower count -- and answers "are they live?"
for YouTube, Twitch, and Kick. Each platform gives the facts up
differently:

* Kick has a public JSON endpoint carrying all three profile facts and
  the live state.
* Twitch answers through the same web API its own site uses, which is
  fast; the channel page is the slower fallback.
* YouTube puts name, picture, and subscriber count in the channel
  page's share tags, and live state on its ``/live`` page.

Everything here is best effort. A creator works exactly the same
without a profile, so failures are cached briefly and swallowed by
callers rather than surfaced as errors. Two sharing rules keep the
platforms from being hammered: a profile lookup is reused for an hour,
and a live check is shared by everyone following the same channel.
"""
import base64
import html as _html
import json
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from . import creators, ctx, safe

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
# Pictures are only ever taken from the platforms' own image hosts, so a
# crafted channel page cannot point the server at an arbitrary address.
PIC_HOSTS = ("yt3.googleusercontent.com", "yt3.ggpht.com", "static-cdn.jtvnw.net", "files.kick.com")
MAX_PIC = 600_000

_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="profiles")
_live: dict = {}        # channel link -> (when, result): one check shared by all followers
_live_locks: dict = {}  # channel link -> lock, so concurrent askers wait for one answer
LIVE_SHARED_FOR = 75    # seconds a live answer is reused for everybody

_cache: dict = {}       # channel link -> (when, profile or None for a recent failure)
_busy: set = set()      # (user, creator) refreshes currently running
_tried: dict = {}       # (user, creator) -> when a refresh last started
_again: set = set()     # refreshes asked to run once more when they finish
_lock = threading.Lock()

LIVE_EVERY = 120        # seconds between "are they live?" checks while the app is open
PROFILE_EVERY = 86400   # name, picture, and followers change rarely

# The public client id Twitch's own website uses (yt-dlp uses it too).
# One question, answered in about a second; going through yt-dlp for
# the same facts took over ten.
_TWITCH_WEB = "kimne78kx3ncx6brgo4mv6wki5h1ko"

_OFFLINE = {"live": False, "viewers": None, "title": "", "started": None, "embed": ""}


# --------------------------------------------------------------------------
# Small shared helpers
# --------------------------------------------------------------------------

# Every host this module (and discover, through it) may fetch from: the
# platforms, their image CDNs, and the campaign-picture hosts. Redirects
# must stay inside the same list (safe.open_public re-checks each hop),
# so a channel page or picture cannot bounce the server onto its own
# network. Suffix match only: youtube.evil.example never qualifies.
FETCH_HOSTS = ("youtube.com", "youtu.be", "twitch.tv", "kick.com",
               "googleusercontent.com", "ggpht.com", "jtvnw.net",
               "live-video.net", "crusercontent.com", "i.ytimg.com",
               "clipvaultclippings.com")


def _get(url: str, accept: str = "text/html", limit: int = 3_000_000):
    """Fetch ``url`` and return ``(content type, first ``limit`` bytes)``.
    Only FETCH_HOSTS, on their normal ports, redirects included."""
    request = urllib.request.Request(url, headers={**UA, "Accept": accept})
    with safe.open_public(request, timeout=10, hosts=FETCH_HOSTS) as response:
        return response.headers.get("Content-Type") or "", response.read(limit)


def _meta(html: str, prop: str) -> str:
    """The ``content`` of a page's share tag, or "" when it has none.

    Attribute order in a meta tag is not guaranteed -- some pages put
    ``content`` before ``property`` -- so both orders are tried. HTML
    entities in the value are decoded, so a name arrives as a person
    would read it rather than as ``&amp;`` soup.
    """
    name = re.escape(prop)
    match = (
        re.search(r'<meta[^>]+(?:property|name)="%s"[^>]+content="([^"]*)"' % name, html)
        or re.search(r'<meta[^>]+content="([^"]*)"[^>]+(?:property|name)="%s"' % name, html)
    )
    return _html.unescape(match.group(1)) if match else ""


def _picture(url: str):
    """The picture as ``(bytes, type)``, from a platform image host only."""
    parsed = urlparse(url or "")
    if (parsed.hostname or "") not in PIC_HOSTS or \
            not safe.url_is_public(url, hosts=PIC_HOSTS, schemes=("https",)):
        return None
    content_type, data = _get(url, "image/*", MAX_PIC + 1)
    content_type = content_type.split(";")[0].strip()
    if content_type not in ("image/jpeg", "image/png", "image/webp") or len(data) > MAX_PIC:
        return None
    return data, content_type


def _short(n: int) -> str:
    """A follower count the way platforms show it: 999, 1.2K, 34M, 5B."""
    for divisor, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= divisor:
            value = n / divisor
            digits = f"{value:.1f}".rstrip("0").rstrip(".") if value < 100 else f"{value:.0f}"
            return digits + suffix
    return str(n)


def platform_of(url: str) -> str:
    """``"YouTube"``, ``"Twitch"``, ``"Kick"``, or "" for anything else."""
    host = (urlparse(url if "://" in url else "https://" + url).hostname or "").lower()
    if safe.host_matches(host, ("youtube.com", "youtu.be")):
        return "YouTube"
    if safe.host_matches(host, ("twitch.tv",)):
        return "Twitch"
    if safe.host_matches(host, ("kick.com",)):
        return "Kick"
    return ""


def _channel_url(channel: str) -> str:
    """A channel link reduced to the channel itself.

    Adds a missing scheme, drops the query string, and strips a trailing
    section (``/live``, ``/videos``...) so every spelling of the same
    channel shares one cache entry.
    """
    url = channel.strip()
    if "://" not in url:
        url = "https://" + url
    return re.sub(r"/(live|videos|streams|featured)/?$", "", url.split("?")[0].rstrip("/"))


def _first_segment(url: str) -> str:
    """The first path segment of a channel link (its slug or login)."""
    parts = urlparse(url).path.strip("/").split("/")
    return parts[0] if parts else ""


def _unix_time(text, fmt: str):
    """A platform timestamp as unix time, or None when unreadable."""
    import calendar

    try:
        return calendar.timegm(time.strptime(text, fmt))
    except Exception:  # noqa: BLE001 - a missing start time is not an error
        return None


# --------------------------------------------------------------------------
# Reading a profile
# --------------------------------------------------------------------------

def fetch(channel: str) -> dict:
    """``{platform, name, followers, pic}`` for a channel link.

    ``pic`` is ``(bytes, type)`` or None. Raises when the channel cannot
    be read. Successes are reused for an hour; failures for a minute,
    so one bad link is not re-asked of the platform for every user.
    """
    url = _channel_url(channel)
    cached = _cache.get(url)
    if cached and time.time() - cached[0] < (3600 if cached[1] else 60):
        if cached[1] is None:
            raise ValueError("Couldn't find that channel. Check the link.")
        return cached[1]
    try:
        return _fetch(url, platform_of(url))
    except Exception:
        _cache[url] = (time.time(), None)
        raise


def _kick_profile(url: str) -> dict:
    slug = _first_segment(url)
    if not re.fullmatch(r"[\w\-]{2,40}", slug):
        raise ValueError("That doesn't look like a Kick channel link.")
    _, raw = _get(f"https://kick.com/api/v2/channels/{slug}", "application/json")
    data = json.loads(raw)
    user = data.get("user") or {}
    followers = str(data.get("followers_count") or "").strip()  # Kick sends this as text
    return {
        "platform": "Kick",
        "name": user.get("username") or slug,
        "followers": f"{_short(int(followers))} followers" if followers.isdigit() else "",
        "pic_url": user.get("profile_pic") or "",
    }


def _page_profile(url: str, platform: str) -> dict:
    """Name, picture, and (YouTube) subscribers from share tags."""
    _, raw = _get(url)
    page = raw.decode("utf-8", "replace")
    name = _meta(page, "og:title")
    if platform == "Twitch":
        name = re.sub(r"\s*-\s*(Live on )?Twitch\s*$", "", name)
    if not name or name.lower() in ("youtube", "twitch"):
        raise ValueError("Couldn't find that channel. Check the link.")
    subscribers = ""
    if platform == "YouTube":
        found = (re.search(r'"content":"([\d.,]+[KMB]?) subscribers"', page)
                 or re.search(r'([\d.,]+[KMB]?) subscribers', page))
        subscribers = f"{found.group(1)} subscribers" if found else ""
    return {"platform": platform, "name": name[:80], "followers": subscribers,
            "pic_url": _meta(page, "og:image")}


def _fetch(url: str, plat: str) -> dict:
    if plat == "Kick":
        profile = _kick_profile(url)
    elif plat == "Twitch" and (twitch := _twitch_profile(url)):
        profile = twitch
    elif plat in ("YouTube", "Twitch"):
        profile = _page_profile(url, plat)
    else:
        raise ValueError("Channel links must be from YouTube, Twitch or Kick.")
    try:
        profile["pic"] = _picture(profile.pop("pic_url"))
    except Exception:  # noqa: BLE001 - a profile without a picture is still a profile
        profile["pic"] = None
    _cache[url] = (time.time(), profile)
    if len(_cache) > 3000:
        _cache.pop(next(iter(_cache)))
    return profile


def preview(channel: str) -> dict:
    """The profile for the browser, with the picture inline as data."""
    profile = fetch(channel)
    pic = profile.get("pic")
    return {
        "platform": profile["platform"],
        "name": profile["name"],
        "followers": profile["followers"],
        "pic": f"data:{pic[1]};base64," + base64.b64encode(pic[0]).decode() if pic else "",
    }


# --------------------------------------------------------------------------
# Twitch's web API
# --------------------------------------------------------------------------

def _twitch_query(query: str, login: str):
    """One GraphQL question about a Twitch user; the user dict or None."""
    import httpx

    response = httpx.post(
        "https://gql.twitch.tv/gql",
        json={"query": query, "variables": {"l": login}},
        headers={"Client-ID": _TWITCH_WEB, **UA},
        timeout=8,
    )
    response.raise_for_status()
    return ((response.json() or {}).get("data") or {}).get("user")


def _twitch_live(login: str, off: dict) -> dict:
    user = _twitch_query(
        "query($l:String!){user(login:$l){login stream{title viewersCount createdAt type}}}",
        login,
    )
    if user is None:
        return off  # no such channel
    stream = user.get("stream")
    if not stream or stream.get("type") != "live":
        return off
    return {
        "live": True,
        "viewers": stream.get("viewersCount"),
        "title": (stream.get("title") or "")[:140],
        "started": _unix_time(stream.get("createdAt"), "%Y-%m-%dT%H:%M:%SZ"),
        "embed": (user.get("login") or login).lower(),
    }


def _twitch_profile(url: str):
    """Name, picture, followers from Twitch's API; None to fall back.

    About a second, where reading the channel page can take thirty.
    Any failure returns None and the page is read instead.
    """
    login = _first_segment(url).lower()
    if not re.fullmatch(r"\w{2,40}", login):
        return None
    try:
        user = _twitch_query(
            "query($l:String!){user(login:$l){login displayName "
            "profileImageURL(width:300) followers{totalCount}}}",
            login,
        )
    except Exception:  # noqa: BLE001 - the channel page is read instead
        return None
    if not user:
        return None
    total = (user.get("followers") or {}).get("totalCount")
    return {
        "platform": "Twitch",
        "name": (user.get("displayName") or login)[:80],
        "followers": f"{_short(int(total))} followers" if isinstance(total, int) else "",
        "pic_url": user.get("profileImageURL") or "",
    }


# --------------------------------------------------------------------------
# Are they live?
# --------------------------------------------------------------------------

def _ydl_info(url: str) -> dict:
    """Live details from yt-dlp, downloading nothing (no formats fetched)."""
    import yt_dlp

    from .live import _Quiet

    options = {"quiet": True, "no_warnings": True, "skip_download": True,
               "noplaylist": True, "logger": _Quiet(), "socket_timeout": 10}
    with yt_dlp.YoutubeDL(options) as downloader:
        return downloader.extract_info(url, download=False) or {}


def _no_date(title: str) -> str:
    """yt-dlp appends the date and time to live titles; strip it back off."""
    return re.sub(r"\s*\(live\)\s*\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"
                  r"|\s+\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", "", title or "").strip()


def _kick_live(slug: str, off: dict) -> dict:
    _, raw = _get(f"https://kick.com/api/v2/channels/{slug}", "application/json")
    stream = json.loads(raw).get("livestream")
    if not stream:
        return off
    return {
        "live": True,
        "viewers": stream.get("viewer_count"),
        "title": stream.get("session_title") or "",
        "started": _unix_time(stream.get("start_time") or stream.get("created_at"),
                              "%Y-%m-%d %H:%M:%S"),
        "embed": slug,
    }


def _youtube_live(url: str, off: dict) -> dict:
    base = re.sub(r"/(live|videos|streams|featured)$", "", url)
    _, raw = _get(base + "/live")
    page = raw.decode("utf-8", "replace")
    if '"isLiveNow":true' not in page:
        return off
    canonical = re.search(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([\w-]{11})"', page)
    video_id = canonical.group(1) if canonical else ""
    result = {"live": True, "viewers": None, "title": _meta(page, "og:title"),
              "started": None, "embed": video_id}
    try:  # the page says "live"; yt-dlp fills in viewers, title, start
        info = _ydl_info(base + "/live")
        result.update(
            viewers=info.get("concurrent_view_count"),
            title=_no_date(info.get("title")) or result["title"],
            started=info.get("release_timestamp") or info.get("timestamp"),
            embed=info.get("id") or video_id,
        )
    except Exception:  # noqa: BLE001 - live with partial details beats offline
        pass
    return result


def _twitch_live_slow(url: str, login: str, off: dict) -> dict:
    """The yt-dlp route, when Twitch's own API did not answer."""
    try:
        info = _ydl_info(url)
    except Exception:  # noqa: BLE001
        return off
    if not info.get("is_live"):
        return off
    title = _no_date(info.get("title"))
    if (not title or title.lower() == (info.get("uploader_id") or "").lower()) and info.get("description"):
        title = str(info["description"]).splitlines()[0][:140]  # Twitch keeps the real title here
    return {
        "live": True,
        "viewers": info.get("concurrent_view_count"),
        "title": title,
        "started": info.get("timestamp"),
        "embed": (info.get("uploader_id") or login).lower(),
    }


def live_now(platform: str, url: str) -> dict:
    """``{live, viewers, title, started, embed}`` for one channel.

    ``started`` is unix time; ``embed`` is what the platform's own
    player needs -- the Twitch login, YouTube video id, or Kick name.
    """
    url = url.rstrip("/")
    off = dict(_OFFLINE)
    if platform == "Kick":
        return _kick_live(_first_segment(url), off)
    if platform == "YouTube":
        return _youtube_live(url, off)
    if platform == "Twitch":
        login = _first_segment(url).lower()
        if re.fullmatch(r"\w{2,40}", login):
            try:
                return _twitch_live(login, off)
            except Exception:  # noqa: BLE001 - fall back to the slower way
                pass
        return _twitch_live_slow(url, login, off)
    return off


def live_shared(platform: str, url: str) -> dict:
    """``live_now``, asked at most once per channel per sharing window.

    If a thousand users follow the same creator, the platform is asked
    once, not a thousand times: the first asker looks it up while the
    rest wait for that answer. A platform hiccup keeps the last answer
    (or "offline") for a short while instead of retrying per follower.
    """
    key = url.rstrip("/").lower()
    cached = _live.get(key)
    if cached and time.time() - cached[0] < LIVE_SHARED_FOR:
        return dict(cached[1])
    with _lock:
        channel_lock = _live_locks.setdefault(key, threading.Lock())
    with channel_lock:
        cached = _live.get(key)
        if cached and time.time() - cached[0] < LIVE_SHARED_FOR:
            return dict(cached[1])
        try:
            result = live_now(platform, url)
        except Exception:  # noqa: BLE001 - hiccup or no such channel
            result = cached[1] if cached else dict(_OFFLINE)
            # Backdated so the answer is retried in ~45s, not held the
            # full sharing window, but not re-asked instantly either.
            _live[key] = (time.time() - LIVE_SHARED_FOR + 45, result)
            return dict(result)
        _live[key] = (time.time(), result)
        if len(_live) > 5000:
            stale = [k for k, v in list(_live.items()) if time.time() - v[0] > 600]
            for stale_key in stale:
                _live.pop(stale_key, None)
                _live_locks.pop(stale_key, None)
        return dict(result)


# --------------------------------------------------------------------------
# Keeping a creator's stored profiles fresh
# --------------------------------------------------------------------------

def _clean_name(c: dict) -> dict:
    """Undo names auto-filled mid-stream with " - Live on Twitch" attached."""
    match = re.match(r"^(.*?)\s*-\s*(Live on )?Twitch$", c.get("name") or "")
    return {"name": match.group(1)} if match and match.group(1) else {}


def _profiles(cid, c, old, lives, force, now) -> dict:
    """Merge fresh profile/live facts into what is already stored.

    The profile itself is re-read only when forced, missing, or a day
    old; the live answer (already running in parallel) always lands.
    A failed re-read keeps the previous facts rather than blanking them.
    """
    merged = {}
    for key, url in c["channels"].items():
        previous = old.get(key) or {}
        entry = dict(previous) if previous.get("channel") == url else {}
        try:
            if force or not entry or now - entry.get("at", 0) > PROFILE_EVERY:
                fresh = fetch(url)
                pic = fresh.get("pic")
                if pic:
                    (creators.root(cid) / f"avatar-{key}.img").write_bytes(pic[0])
                entry.update(
                    platform=fresh["platform"],
                    name=fresh["name"],
                    followers=fresh["followers"],
                    pic=pic[1] if pic else entry.get("pic", ""),
                    channel=url,
                    at=now,
                )
        except Exception:  # noqa: BLE001 - keep whatever was known before
            entry.setdefault("platform", platform_of(url))
            entry.setdefault("channel", url)
        try:
            entry.update(lives[key].result(timeout=30))
        except Exception:  # noqa: BLE001 - live state simply stays as it was
            pass
        entry["live_at"] = now
        merged[key] = entry
    return merged


def refresh(cid: str, force: bool = False):
    """Update every channel of a creator, on a background thread.

    Profile facts refresh daily, live state every couple of minutes.
    Safe to call from a request: repeat calls while one is running are
    folded into it, and a forced call mid-run schedules one more pass
    (the channels may have just changed under the running lookup).
    """
    uid = ctx.uid()
    key = (uid, cid)
    with _lock:
        if key in _busy:
            if force:
                _again.add(key)
            return
        if not force and time.time() - _tried.get(key, 0) < LIVE_EVERY - 5:
            return
        _busy.add(key)
        _tried[key] = time.time()

    def work():
        with ctx.as_user(uid):
            try:
                creator = creators.get(cid)
                if not creator:
                    return
                old = creator.get("profiles") or {}
                now = time.time()
                if force:
                    for url in creator["channels"].values():
                        _live.pop(url.rstrip("/").lower(), None)
                # "Are they live?" for every channel at once, while the
                # profile pictures are fetched alongside.
                with ThreadPoolExecutor(max(1, len(creator["channels"]))) as executor:
                    lives = {k: executor.submit(live_shared, platform_of(u), u)
                             for k, u in creator["channels"].items()}
                    updated = _profiles(cid, creator, old, lives, force, now)
                creators.set_profiles(cid, updated, _clean_name(creator))
            except Exception:  # noqa: BLE001 - best effort; next check retries
                pass
            finally:
                with _lock:
                    _busy.discard(key)
                    rerun = key in _again
                    _again.discard(key)
                if rerun:
                    refresh(cid, force=True)

    _pool.submit(work)


def needs_refresh(c: dict) -> bool:
    """True when any channel's profile or live answer has gone stale."""
    stored = c.get("profiles") or {}
    now = time.time()
    for key, url in (c.get("channels") or {}).items():
        entry = stored.get(key) or {}
        if (entry.get("channel") != url
                or now - entry.get("at", 0) > PROFILE_EVERY
                or now - entry.get("live_at", 0) > LIVE_EVERY):
            return True
    return False
