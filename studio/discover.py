"""The "Live now" page: who is streaming, the famous-streamer list, and search.

Data comes from the platforms' public endpoints — Twitch's web GraphQL (the
same one profiles.py uses to tell whether a creator is live) and Kick's public
channel API — so no account or key is needed. Answers are cached and shared
by every user: a thousand people opening this page still ask Twitch once.
Where a stale answer exists it is served immediately while a fresh one is
fetched in the background, so nobody waits on the platforms.

Pictures are proxied through this server (the app only shows pictures from
its own address), shrunk to the size they are displayed at, and only ever
fetched from the platforms' own image hosts — this module is the allowlist
that keeps the picture route from becoming an open proxy.
"""
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, quote, urlparse

from . import profiles, safe

GQL = "https://gql.twitch.tv/gql"
TOP_FOR = 120          # seconds the "live right now" list is reused
FAMOUS_FOR = 120       # seconds the famous list's live state is reused
SEARCH_FOR = 300       # seconds a search answer is reused

# Twitch categories that are not a game; the "gaming" view leaves these out.
NOT_GAMING = {'always on',
 'animals, aquariums, and zoos',
 'art',
 'asmr',
 'beauty & body art',
 'co-working & studying',
 'crypto',
 'dj',
 'djs',
 'fitness & health',
 'food & drink',
 'irl',
 'just chatting',
 'makers & crafting',
 'music',
 'politics',
 'pools, hot tubs, and beaches',
 'science & technology',
 'slots',
 'software and game development',
 'special events',
 'sports',
 'talk shows & podcasts',
 'travel & outdoors',
 'virtual casino',
 'watch parties'}
LANGS = {'en': 'English',
 'es': 'Spanish',
 'pt': 'Portuguese',
 'de': 'German',
 'fr': 'French',
 'ru': 'Russian',
 'ja': 'Japanese',
 'ko': 'Korean',
 'it': 'Italian',
 'tr': 'Turkish',
 'ar': 'Arabic',
 'hi': 'Hindi',
 'any': 'Any language'}

# Famous streamers, each channel checked by hand to be the person's own (not
# a fan or clip account). Platforms are listed main-first; all are watched.
FAMOUS = [('Kai Cenat', 'celebs', {'twitch': 'kaicenat'}),
 ('IShowSpeed', 'celebs', {'youtube': '@IShowSpeed', 'twitch': 'ishowspeed'}),
 ('Adin Ross', 'celebs', {'kick': 'adinross', 'twitch': 'adinross'}),
 ('Marlon', 'celebs', {'twitch': 'marlon'}),
 ('Fanum', 'celebs', {'twitch': 'fanum'}),
 ('Duke Dennis', 'celebs', {'twitch': 'duke'}),
 ('Agent 00', 'celebs', {'twitch': 'agent00'}),
 ('PlaqueBoyMax', 'celebs', {'twitch': 'plaqueboymax'}),
 ('Jynxzi', 'celebs', {'twitch': 'jynxzi'}),
 ('Lacy', 'celebs', {'twitch': 'lacy'}),
 ('Silky', 'celebs', {'twitch': 'silky'}),
 ('JasonTheWeen', 'celebs', {'twitch': 'jasontheween'}),
 ('RayAsianBoy', 'celebs', {'twitch': 'rayasianboy'}),
 ('BruceDropEmOff', 'celebs', {'twitch': 'brucedropemoff'}),
 ('DDG', 'celebs', {'twitch': 'ddg'}),
 ('StableRonaldo', 'celebs', {'twitch': 'stableronaldo'}),
 ('CaseOh', 'celebs', {'twitch': 'caseoh_'}),
 ('N3on', 'celebs', {'kick': 'n3on', 'twitch': 'n3on'}),
 ('xQc', 'chatting', {'kick': 'xqc', 'twitch': 'xqc'}),
 ('HasanAbi', 'chatting', {'twitch': 'hasanabi'}),
 ('Asmongold', 'chatting', {'twitch': 'zackrawrr'}),
 ('Pokimane', 'chatting', {'twitch': 'pokimane'}),
 ('Emiru', 'chatting', {'twitch': 'emiru'}),
 ('Mizkif', 'chatting', {'twitch': 'mizkif'}),
 ('Sykkuno', 'chatting', {'twitch': 'sykkuno'}),
 ('ExtraEmily', 'chatting', {'twitch': 'extraemily'}),
 ('Ninja', 'gaming', {'twitch': 'ninja'}),
 ('Tfue', 'gaming', {'twitch': 'tfue'}),
 ('shroud', 'gaming', {'twitch': 'shroud'}),
 ('summit1g', 'gaming', {'twitch': 'summit1g'}),
 ('TimTheTatman', 'gaming', {'twitch': 'timthetatman'}),
 ('NICKMERCS', 'gaming', {'twitch': 'nickmercs'}),
 ('Clix', 'gaming', {'twitch': 'clix'}),
 ('Bugha', 'gaming', {'twitch': 'bugha'}),
 ('TenZ', 'gaming', {'twitch': 'tenz'}),
 ('Tarik', 'gaming', {'twitch': 'tarik'}),
 ('Quackity', 'gaming', {'twitch': 'quackity'}),
 ('moistcr1tikal', 'gaming', {'twitch': 'moistcr1tikal'})]
GROUPS = {'celebs': 'Streamer celebs', 'chatting': 'Just chatting', 'gaming': 'Gaming'}

_cache: dict = {}      # key -> (fetched at, value), shared by every user
_locks: dict = {}      # key -> lock, so one fetch per key runs at a time
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="discover")


def url_for(platform: str, handle: str) -> str:
    if platform == "twitch":
        return "https://www.twitch.tv/" + handle.lower()
    if platform == "kick":
        return "https://kick.com/" + handle.lower()
    return "https://www.youtube.com/" + handle


# ------------------------------------------------------------------ shared cache
def _shared(key, ttl, fn, stale_ok=False):
    """``fn()`` computed once for everyone and reused for ``ttl`` seconds.

    If the platform fails, the last answer — even an old one — beats an
    error. With ``stale_ok``, an out-of-date answer is returned at once and
    refreshed in the background (the famous list takes seconds to rebuild).
    Other modules (campaigns, rising) share this cache too.
    """
    got = _cache.get(key)
    if got and time.time() - got[0] < ttl:
        return got[1]
    with _lock:
        key_lock = _locks.setdefault(key, threading.Lock())
    if got and stale_ok:
        def refresh():
            if key_lock.acquire(blocking=False):
                try:
                    _cache[key] = (time.time(), fn())
                except Exception:  # noqa: BLE001 - the old answer stands
                    pass
                finally:
                    key_lock.release()
        _pool.submit(refresh)
        return got[1]
    with key_lock:
        got = _cache.get(key)
        if got and time.time() - got[0] < ttl:
            return got[1]
        try:
            value = fn()
        except Exception:  # noqa: BLE001
            if got:
                return got[1]
            raise
        _cache[key] = (time.time(), value)
        if len(_cache) > 400:      # searches are the unbounded part; sweep them
            for old in [k for k, v in list(_cache.items()) if time.time() - v[0] > SEARCH_FOR]:
                _cache.pop(old, None)
                _locks.pop(old, None)
        return value


def _gql(query: str, variables: dict) -> dict:
    """One Twitch GraphQL call. Raises on transport or GraphQL errors so the
    cache above can fall back to its last good answer."""
    import httpx
    reply = httpx.post(GQL, json={"query": query, "variables": variables},
                       headers={"Client-ID": profiles._TWITCH_WEB, **profiles.UA}, timeout=10)
    reply.raise_for_status()
    payload = reply.json() or {}
    if payload.get("errors") and not payload.get("data"):
        raise ValueError(str(payload["errors"])[:200])
    return payload.get("data") or {}


# ------------------------------------------------------------------ pictures
SIZES = (160, 640)     # widths pictures are shrunk to: a logo, a cover
# Hosts this server will pass pictures on from: the streaming platforms, plus
# Content Rewards campaign art and YouTube thumbnails (Rising now).
IMG_HOSTS = profiles.PIC_HOSTS + ("crusercontent.com", "i.ytimg.com",
                                  "clipvaultclippings.com", "www.clipvaultclippings.com")
MAX_SOURCE = 4_000_000
_MAX_PIXELS = 40_000_000   # a small file can still claim enormous dimensions

_raw: dict = {}        # "yt:<handle>" -> (until, (bytes, type)) from channel lookups
_imgs: dict = {}       # (address, width) -> (fetched at, (bytes, type))


def pic(url: str, w: int = 160) -> str:
    """This app's address for a picture on an allowed image host, else "".
    ``yt:`` addresses name a YouTube picture already fetched during lookup."""
    url = url or ""
    if url.startswith("yt:"):
        return f"/api/discover/img?u={quote(url, safe='')}&w={w}"
    parsed = urlparse(url)
    if parsed.hostname in IMG_HOSTS and \
            safe.url_is_public(url, hosts=IMG_HOSTS, schemes=("https",)):
        return f"/api/discover/img?u={quote(url, safe='')}&w={w}"
    return ""


class _TooManyPixels(Exception):
    pass


def _shrink(data: bytes, w: int):
    import io
    from PIL import Image
    picture = Image.open(io.BytesIO(data))
    if picture.width * picture.height > _MAX_PIXELS:
        raise _TooManyPixels
    picture.load()
    if picture.width > w:
        picture = picture.resize(
            (w, max(1, round(picture.height * w / picture.width))), Image.LANCZOS)
    if picture.mode not in ("RGB", "RGBA"):
        picture = picture.convert(
            "RGBA" if "A" in picture.getbands() or picture.mode == "P" else "RGB")
    out = io.BytesIO()
    picture.save(out, "WEBP", quality=80, method=4)
    return out.getvalue(), "image/webp"


def image(url: str, w: int = 160):
    """(bytes, type) for a picture on an allowed host, shrunk to ``w`` wide
    and kept a while, or None. Live preview pictures are kept only briefly
    because they change every few minutes."""
    w = w if w in SIZES else SIZES[0]
    key = (url, w)
    got = _imgs.get(key)
    if got and time.time() - got[0] < (300 if "previews-ttv" in url else 3600):
        return got[1]
    if url.startswith("yt:"):
        source = (_raw.get(url) or (0, None))[1]
    else:
        parsed = urlparse(url)
        if (parsed.hostname or "") not in IMG_HOSTS or \
                not safe.url_is_public(url, hosts=IMG_HOSTS, schemes=("https",)):
            return None
        ctype, data = profiles._get(url, "image/*", MAX_SOURCE + 1)
        # Twitch labels some pictures "binary/octet-stream"; Pillow, not the
        # label, decides whether this really is a picture.
        source = (data, ctype.split(";")[0].strip()) if len(data) <= MAX_SOURCE else None
    if not source:
        return None
    try:
        out = _shrink(source[0], w)
    except _TooManyPixels:
        out = None
    except Exception:  # noqa: BLE001 - unreadable picture: pass through only
        # a small file that at least claims to be a common picture type
        out = source if (len(source[0]) <= profiles.MAX_PIC and source[1] in
                         ("image/jpeg", "image/png", "image/webp", "image/gif")) else None
    if out:
        _imgs[key] = (time.time(), out)
        if len(_imgs) > 600:
            for old in sorted(_imgs, key=lambda k: _imgs[k][0])[:150]:
                _imgs.pop(old, None)
    return out


_warming = threading.Lock()


def _warm(addresses: list):
    """Fetch and shrink pictures in the background, so the first person to
    open the page does not wait for dozens of pictures one by one. One warm
    run at a time; pictures already kept are skipped."""
    def fetch_one(address):
        try:
            query = parse_qs(urlparse(address or "").query)
            url = (query.get("u") or [""])[0]
            width = int((query.get("w") or ["160"])[0])
            if url and (url, width) not in _imgs:
                image(url, width)
        except Exception:  # noqa: BLE001 - warming is best effort
            pass

    def run():
        if not _warming.acquire(blocking=False):
            return
        try:
            todo = list(dict.fromkeys(a for a in addresses if a))
            with ThreadPoolExecutor(max_workers=6, thread_name_prefix="discover-warm") as pool:
                list(pool.map(fetch_one, todo))
        finally:
            _warming.release()

    threading.Thread(target=run, daemon=True, name="discover-warm").start()


# ------------------------------------------------------------------ live on Twitch
_STREAM_FIELDS = (
    "viewersCount title language game{displayName} "
    "previewImageURL(width:440,height:248) contentClassificationLabels{id} "
    "broadcaster{login displayName profileImageURL(width:70) followers{totalCount}}")


def _stream_row(node: dict) -> dict:
    broadcaster = node.get("broadcaster") or {}
    login = (broadcaster.get("login") or "").lower()
    return {
        "key": "twitch:" + login,
        "name": broadcaster.get("displayName") or login,
        "platform": "twitch",
        "channels": {"twitch": url_for("twitch", login)},
        "viewers": node.get("viewersCount") or 0,
        "title": (node.get("title") or "").strip()[:140],
        "game": ((node.get("game") or {}).get("displayName") or ""),
        "lang": (node.get("language") or "").lower(),
        "thumb": pic(node.get("previewImageURL") or "", 640),
        "pic": pic(broadcaster.get("profileImageURL") or ""),
        "followers": ((broadcaster.get("followers") or {}).get("totalCount")),
        "gated": bool(node.get("contentClassificationLabels")),
    }


def top_live(lang: str = "en", kind: str = "gaming", n: int = 24) -> list:
    """The biggest live streams on Twitch right now, biggest first."""
    lang = lang if lang in LANGS else "en"
    kind = "all" if kind == "all" else "gaming"

    def fetch():
        options = {"sort": "VIEWER_COUNT"}
        if lang != "any":
            options["languages"] = [lang.upper()]
        # Twitch hands out 30 at a time; two pages leave enough once the
        # non-games are taken out of the gaming view.
        query = ("query($o:StreamOptions,$a:Cursor)"
                 "{streams(first:30,after:$a,options:$o){edges{cursor node{%s}}}}"
                 % _STREAM_FIELDS)
        rows, after = [], None
        for _page in range(2 if kind == "gaming" else 1):
            edges = ((_gql(query, {"o": options, "a": after}).get("streams") or {})
                     .get("edges")) or []
            rows += [_stream_row(e["node"]) for e in edges if e.get("node")]
            after = edges[-1].get("cursor") if edges else None
            if not after:
                break
        if kind == "gaming":
            rows = [r for r in rows if r["game"] and r["game"].lower() not in NOT_GAMING]
        rows = rows[:n]
        _warm([r["thumb"] for r in rows] + [r["pic"] for r in rows])
        return rows

    return _shared(f"top:{lang}:{kind}", TOP_FOR, fetch, stale_ok=True)


GTA_GAMES = ("Grand Theft Auto VI", "Grand Theft Auto V")


def game_live(games=GTA_GAMES, n: int = 30) -> list:
    """Everyone streaming these games on Twitch right now, biggest first,
    any language, each streamer once."""
    def fetch():
        query = "query($n:String!){game(name:$n){streams(first:30){edges{node{%s}}}}}" % _STREAM_FIELDS
        rows = []
        for game in games:
            edges = ((((_gql(query, {"n": game}).get("game") or {}).get("streams")) or {})
                     .get("edges")) or []
            rows += [_stream_row(e["node"]) for e in edges if e.get("node")]
        seen, out = set(), []
        for row in sorted(rows, key=lambda r: -(r["viewers"] or 0)):
            if row["key"] not in seen:
                seen.add(row["key"])
                out.append(row)
        out = out[:n]
        _warm([r["thumb"] for r in out] + [r["pic"] for r in out])
        return out

    return _shared("game:" + "|".join(games), TOP_FOR, fetch, stale_ok=True)


# ------------------------------------------------------------------ famous streamers
def _kick(slug: str) -> dict:
    import json
    _ctype, raw = profiles._get(f"https://kick.com/api/v2/channels/{slug}", "application/json")
    data = json.loads(raw)
    stream = data.get("livestream") or None
    followers = str(data.get("followers_count") or "").strip()
    banner = data.get("offline_banner_image") or {}
    live = None
    if stream:
        thumb = stream.get("thumbnail") or {}
        live = {"platform": "kick", "viewers": stream.get("viewer_count") or 0,
                "title": (stream.get("session_title") or "")[:140],
                "game": ((stream.get("categories") or [{}])[0] or {}).get("name") or "",
                "thumb": thumb.get("src") or thumb.get("url") or ""}
    return {"followers": int(followers) if followers.isdigit() else None,
            "pic": (data.get("user") or {}).get("profile_pic") or "",
            "cover": banner.get("src") or (data.get("banner_image") or {}).get("url") or "",
            "live": live}


def _youtube(handle: str) -> dict:
    url = url_for("youtube", handle)
    out = {"followers": None, "pic": "", "cover": "", "live": None}
    try:
        profile = profiles.fetch(url)        # kept an hour by profiles
        if profile.get("pic"):
            _raw["yt:" + handle] = (time.time() + 3600, profile["pic"])
            out["pic"] = "yt:" + handle
        out["followers_text"] = profile.get("followers") or ""
    except Exception:  # noqa: BLE001 - live state below may still answer
        pass
    live = profiles.live_shared("YouTube", url)
    if live.get("live"):
        video = live.get("embed") if re.fullmatch(r"[\w-]{11}", str(live.get("embed") or "")) else ""
        out["live"] = {"platform": "youtube", "viewers": live.get("viewers") or 0,
                       "title": live.get("title") or "", "game": "", "thumb": "",
                       "embed": video}
    return out


def _twitch_many(logins: list) -> dict:
    """Live state, followers and pictures for many Twitch logins in one call."""
    query = ("query($l:[String!]){users(logins:$l){login displayName "
             "profileImageURL(width:150) followers{totalCount} offlineImageURL bannerImageURL "
             "stream{viewersCount title game{displayName} "
             "previewImageURL(width:440,height:248) contentClassificationLabels{id}}}}")
    out = {}
    for user in (_gql(query, {"l": logins}).get("users") or []):
        if not user or not user.get("login"):
            continue
        stream = user.get("stream")
        live = None
        if stream:
            live = {"platform": "twitch", "viewers": stream.get("viewersCount") or 0,
                    "title": (stream.get("title") or "")[:140],
                    "game": (stream.get("game") or {}).get("displayName") or "",
                    "thumb": stream.get("previewImageURL") or "",
                    "gated": bool(stream.get("contentClassificationLabels"))}
        out[user["login"].lower()] = {
            "followers": (user.get("followers") or {}).get("totalCount"),
            "pic": user.get("profileImageURL") or "",
            "cover": user.get("bannerImageURL") or user.get("offlineImageURL") or "",
            "live": live}
    return out


def _famous_now() -> list:
    # Kick and YouTube are asked in parallel while Twitch answers for everyone
    # at once; a platform that fails simply leaves its streamers offline.
    pending = {}
    for _name, _group, channels in FAMOUS:
        for platform, handle in channels.items():
            if platform == "kick":
                pending[("kick", handle)] = _pool.submit(_kick, handle)
            elif platform == "youtube":
                pending[("youtube", handle)] = _pool.submit(_youtube, handle)
    twitch_logins = [h for _n, _g, ch in FAMOUS for p, h in ch.items() if p == "twitch"]
    try:
        info = {("twitch", login): row for login, row in _twitch_many(twitch_logins).items()}
    except Exception:  # noqa: BLE001
        info = {}
    for key, future in pending.items():
        try:
            info[key] = future.result(timeout=25)
        except Exception:  # noqa: BLE001
            pass

    rows = []
    for name, group, channels in FAMOUS:
        found = [(p, info.get((p, h if p == "youtube" else h.lower())))
                 for p, h in channels.items()]
        found = [(p, row) for p, row in found if row]
        lives = sorted((row["live"] for _p, row in found if row.get("live")),
                       key=lambda live: -(live.get("viewers") or 0))
        followers = max([row["followers"] for _p, row in found
                         if isinstance(row.get("followers"), int)] or [0])
        picture = next((row["pic"] for _p, row in found if row.get("pic")), "")
        cover = next((row["cover"] for _p, row in found if row.get("cover")), "")
        live = dict(lives[0]) if lives else None
        if live:
            live["thumb"] = pic(live.get("thumb") or "", 640)
        rows.append({"key": "famous:" + name.lower().replace(" ", ""), "name": name,
                     "group": group,
                     "channels": {p: url_for(p, h) for p, h in channels.items()},
                     "followers": followers or None,
                     "pic": pic(picture), "cover": pic(cover, 640), "live": live})
    # Live first (biggest audience first), then the biggest names offline.
    rows.sort(key=lambda r: (not r["live"], -((r["live"] or {}).get("viewers") or 0),
                             -(r["followers"] or 0)))
    _warm([r["pic"] for r in rows] + [r["cover"] for r in rows]
          + [(r["live"] or {}).get("thumb") for r in rows])
    return rows


def famous() -> list:
    return _shared("famous", FAMOUS_FOR, _famous_now, stale_ok=True)


def warm_up():
    """At start-up, in the background: build the famous list and the English
    gaming streams before anyone opens Home."""
    def run():
        for build in (famous, lambda: top_live("en", "gaming")):
            try:
                build()
            except Exception:  # noqa: BLE001 - first open builds it instead
                pass
    threading.Thread(target=run, daemon=True, name="discover-warm-up").start()


# ------------------------------------------------------------------ search
def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def search(q: str) -> list:
    """Streamers matching what was typed: the famous list first, then
    Twitch's own search, then a Kick channel with exactly that name."""
    q = (q or "").strip()[:60]
    if len(_squash(q)) < 2:
        return []
    return _shared("s:" + q.lower(), SEARCH_FOR, lambda: _search(q))


def _search(q: str) -> list:
    squashed = _squash(q)
    out, seen_urls = [], set()

    def add(row):
        urls = set(row["channels"].values())
        if not urls & seen_urls:
            seen_urls.update(urls)
            out.append(row)

    try:
        famous_rows = famous()
    except Exception:  # noqa: BLE001
        famous_rows = []
    for row in famous_rows:
        handles = [u.rsplit("/", 1)[-1] for u in row["channels"].values()]
        if squashed in _squash(row["name"]) or any(squashed in _squash(h) for h in handles):
            add(row)

    # Kick is asked in parallel and given only a moment: it can be slow, and
    # it must never hold the whole search up.
    kick_future = (_pool.submit(_kick, squashed)
                   if re.fullmatch(r"[a-z0-9_]{3,25}", squashed) else None)
    try:
        query = ("query($s:String!){searchFor(userQuery:$s,platform:\"web\",target:{index:USER})"
                 "{users{items{login displayName profileImageURL(width:150) offlineImageURL "
                 "bannerImageURL followers{totalCount} stream{viewersCount title "
                 "game{displayName} previewImageURL(width:440,height:248)}}}}}")
        items = ((((_gql(query, {"s": q}).get("searchFor") or {}).get("users") or {})
                  .get("items")) or [])
    except Exception:  # noqa: BLE001
        items = []

    rows = []
    for user in items[:20]:
        login = (user.get("login") or "").lower()
        stream = user.get("stream")
        followers = (user.get("followers") or {}).get("totalCount") or 0
        if followers < 500 and not stream:
            continue                    # an empty or fan account
        live = None
        if stream:
            live = {"platform": "twitch", "viewers": stream.get("viewersCount") or 0,
                    "title": (stream.get("title") or "")[:140],
                    "game": (stream.get("game") or {}).get("displayName") or "",
                    "thumb": pic(stream.get("previewImageURL") or "", 640)}
        rows.append({"key": "twitch:" + login, "name": user.get("displayName") or login,
                     "group": "", "channels": {"twitch": url_for("twitch", login)},
                     "followers": followers, "pic": pic(user.get("profileImageURL") or ""),
                     "cover": pic(user.get("bannerImageURL")
                                  or user.get("offlineImageURL") or "", 640),
                     "live": live})
    rows.sort(key=lambda r: -(r["followers"] or 0))
    for row in rows[:6]:
        add(row)

    if kick_future:
        try:
            kick = kick_future.result(timeout=3)
            if (kick.get("followers") or 0) >= 1000 or kick.get("live"):
                live = kick["live"]
                if live:
                    live = {**live, "thumb": pic(live.get("thumb") or "", 640)}
                add({"key": "kick:" + squashed, "name": squashed, "group": "",
                     "channels": {"kick": url_for("kick", squashed)},
                     "followers": kick.get("followers"), "pic": pic(kick.get("pic") or ""),
                     "cover": pic(kick.get("cover") or "", 640), "live": live})
        except Exception:  # noqa: BLE001
            pass
    return out[:9]
