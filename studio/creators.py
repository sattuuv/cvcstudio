"""Creator (streamer) workspaces and the account's campaign library.

Each creator lives in ``users/<user>/creators/<id>/`` with ``videos/``
and ``live/`` folders, a ``creator.json`` settings file and a
``log.jsonl`` activity log. Campaigns are account-level: one list in
``creators/_campaigns/campaigns.json`` (logos beside it), referenced by
creators/videos/recordings through a short key, so a campaign is set up
once and reused everywhere.

JSON files on disk are the source of truth; the in-memory caches here
only avoid re-reading them on every page poll. Anything user-visible
that changes calls ``ctx.bump()``.
"""

import copy
import json
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from . import config, ctx, safe, templates

_lock = threading.RLock()
_mem: dict = {}        # uid -> {creator id: creator}
_lib_mem: dict = {}    # uid -> [campaign, ...]

PLATFORMS = ("youtube", "twitch", "kick")
LOGO_POS = ("tl", "tc", "tr", "bl", "bc", "br", "full")
LOGO_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".mov", ".webm")
MAX_CAMPAIGNS = 10     # campaigns one streamer may use
MAX_LIB = 40           # campaigns in the account library
COLORS = 6             # campaign colour slots in the web UI (.cc0-.cc5)

DEFAULTS = {
    "name": "", "channel": "", "style": "bounce", "layout": "blur",
    "captions": True, "min_len": 15, "max_len": 60, "max_clips": 6,
    "min_score": 80, "auto_watch": False, "buffer_min": 20,
    "live_per_hour": 4, "ai_every_min": 3, "ai_only_on_spike": True,
    "auto_jump_pct": 60, "decide_mode": "both", "must_clip_min": 0,
    "min_gap_min": 2, "game": "", "hook_text": "", "description_text": "",
    "trigger_words": "clip that, clip it",
    "autopost": False, "accounts": [], "post_min_score": 75,
    "post_gap_min": 45, "daily_cap": 6, "privacy": "public",
    "post_footer": "", "rate_per_1k": 0.0, "channels": {},
    # Buffered quality review of live recordings (off by default).
    "live_review": False, "live_review_min": 10, "live_review_focus": "",
    "lang": "en",      # spoken language; selects the speech model
    # Campaigns this creator is clipped for (keys into the account
    # library); campaign_use is the one new work belongs to ("" = none),
    # mirrored into campaign_name/campaign_url/rate_per_1k for readers.
    "campaigns": [], "campaign_keys": [], "campaign_use": "",
    "campaign_name": "", "campaign_url": "",
    "template": "",    # look for new clips ("" = account default)
    # Facecam position in the stream (frame shares): detected on first
    # cam-style clip when cam_auto, or set by hand; cam_none = none found.
    "cam": None, "cam_auto": False, "cam_none": False,
    "cap_lang": "",    # caption language ("" = as spoken)
    "quality": 720,    # fetch quality for videos
}

# Numeric creator settings and their allowed ranges.
NUMERIC = {
    "live_review_min": (10, 15), "min_len": (5, 10800),
    "max_len": (10, 10800), "max_clips": (1, 50), "min_score": (0, 100),
    "buffer_min": (5, 120), "live_per_hour": (1, 60),
    "ai_every_min": (1, 30), "auto_jump_pct": (20, 300),
    "must_clip_min": (0, 240), "min_gap_min": (0, 60),
    "post_min_score": (0, 100), "post_gap_min": (5, 1440),
    "daily_cap": (1, 50),
}

# Per-campaign result rules: numeric ranges plus style/layout/focus.
RULE_NUM = {"min_len": (5, 10800), "max_len": (10, 10800),
            "max_clips": (1, 50), "live_per_hour": (1, 60),
            "min_score": (0, 100)}
RULE_KEYS = tuple(RULE_NUM) + ("style", "layout", "focus")

# Campaign art may only ever be our own proxied picture URL.
_OWN_PIC = r"/api/discover/img\?u=[\w%.\-]{1,400}&w=\d{2,4}"

LOG_MAX_BYTES, LOG_KEEP_LINES, LOG_TAIL_BYTES = 1_000_000, 500, 64 * 1024


def _root() -> Path:
    return config.user_dir(ctx.uid()) / "creators"


def root(cid) -> Path:
    if not re.fullmatch(r"[\w\-]{1,60}", cid or ""):
        raise ValueError("bad creator id")
    return _root() / cid


def _lib_dir() -> Path:
    return _root() / "_campaigns"


# ------------------------------------------------------------ text cleaning

def clean_hook(value) -> str:
    """User-typed heading: one printable line, links/@names kept, <=60 chars."""
    printable = "".join(ch if ch.isprintable() else " " for ch in str(value or ""))
    return " ".join(printable.split())[:60]


def clean_description(value) -> str:
    """User-typed description: line breaks kept, controls dropped, <=2000."""
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for line in text.split("\n"):
        kept = "".join(ch if ch.isprintable() or ch == "\t" else " "
                       for ch in line)
        lines.append(kept.rstrip())
    return "\n".join(lines).strip()[:2000]


def _squash(value, limit):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def tag_list(text: str) -> list:
    """'#TheWeeknd, fayewong #ad' -> ['TheWeeknd', 'fayewong', 'ad'] (max 12)."""
    tags, seen = [], set()
    for token in re.split(r"[\s,]+", text or ""):
        tag = re.sub(r"\W", "", token)[:30]
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
    return tags[:12]


def brief_tags(text: str) -> list:
    """Hashtags a campaign brief asks for, in order.

    '#1' and the '#39' inside a stray '&#39;' are not hashtags.
    """
    found = re.findall(r"(?<![\w&/])#([A-Za-z0-9_]{2,30})", str(text or ""))
    return [t for t in tag_list(" ".join(found)) if not t.isdigit()]


# ------------------------------------------------------------- channel links

def _parse(url):
    raw = str(url or "").strip()
    parsed = urlparse(raw if "://" in raw else "https://" + raw)
    return raw, (parsed.hostname or "").lower(), \
        [part for part in parsed.path.split("/") if part]


def platform_key(url: str) -> str:
    _raw, host, _parts = _parse(url)
    if safe.host_matches(host, ("youtube.com", "youtu.be")):
        return "youtube"
    if safe.host_matches(host, ("twitch.tv",)):
        return "twitch"
    if safe.host_matches(host, ("kick.com",)):
        return "kick"
    return ""


# Channel sub-pages, not the channel itself. Recording from one of these
# asks for an old video instead of the live stream (kick.com/<name>/videos
# was once read as a single video and auto-record failed repeatedly).
CHANNEL_PAGES = {"videos", "about", "clips", "streams", "live", "featured",
                 "shorts", "schedule", "home", "playlists", "community",
                 "posts", "vods", "followers", "following"}


def channel_link(url: str) -> str:
    """Bare channel URL for a link to any channel page; else unchanged."""
    raw, host, parts = _parse(url)
    if not raw or not parts:
        return raw
    # Either the channel alone, or channel + one known sub-page.
    channel_page = len(parts) == 1 or \
        (len(parts) == 2 and parts[1].lower() in CHANNEL_PAGES)
    name = parts[0]

    if host == "kick.com" or host.endswith(".kick.com"):
        if (channel_page and re.fullmatch(r"[\w\-]{2,40}", name)
                and name.lower() not in ("video", "videos", "categories",
                                         "category", "search", "browse",
                                         "following")):
            return "https://kick.com/" + name
    elif host in ("twitch.tv", "www.twitch.tv", "m.twitch.tv"):
        if (channel_page and re.fullmatch(r"\w{2,30}", name)
                and name.lower() not in ("videos", "directory", "search",
                                         "downloads", "p", "settings")):
            return "https://www.twitch.tv/" + name
    elif host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        if name.startswith("@") and channel_page:
            return "https://www.youtube.com/" + name
        if name in ("channel", "c", "user") and len(parts) >= 2 and (
                len(parts) == 2
                or (len(parts) == 3 and parts[2].lower() in CHANNEL_PAGES)):
            return f"https://www.youtube.com/{name}/{parts[1]}"
    return raw


# --------------------------------------------------------------- campaigns

def _clamped_int(value, lo, hi, fallback):
    try:
        return max(lo, min(hi, int(float(value))))
    except (TypeError, ValueError, OverflowError):   # 1e999 arrives as infinity
        return fallback


def _rules(raw, base: dict) -> dict:
    """Campaign result rules; missing/broken values inherit from ``base``."""
    from . import render

    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key, (lo, hi) in RULE_NUM.items():
        try:
            out[key] = max(lo, min(hi, int(float(raw[key]))))
        except (KeyError, TypeError, ValueError, OverflowError):   # 1e999 is infinity
            out[key] = max(lo, min(hi, int(base.get(key, DEFAULTS[key]))))
    for key, allowed in (("style", render.STYLES), ("layout", render.LAYOUTS)):
        if isinstance(raw.get(key), str) and raw.get(key) in allowed:
            out[key] = raw[key]
        elif isinstance(base.get(key), str) and base.get(key) in allowed:
            out[key] = base[key]
        else:
            out[key] = DEFAULTS[key]
    focus = re.sub(r"[\x00-\x1f\x7f<>{}]+", " ", str(raw.get("focus") or ""))
    out["focus"] = re.sub(r"\s+", " ", focus).strip()[:300]
    if out["min_len"] >= out["max_len"]:
        out["min_len"] = max(5, out["max_len"] - 5)
    return out


def _autopost(raw) -> dict:
    """A campaign's auto-post settings (accounts, score floor, pacing)."""
    raw = raw if isinstance(raw, dict) else {}
    accounts = [str(x)[:40] for x in raw["accounts"]][:20] \
        if isinstance(raw.get("accounts"), list) else []

    def num(key, lo, hi, default):
        return _clamped_int(raw.get(key, default), lo, hi, default)

    return {
        "on": bool(raw.get("on")) and bool(accounts),
        "accounts": accounts,
        "min_score": num("min_score", 0, 100, 70),
        "gap_min": num("gap_min", 0, 10080, 300),   # 0 = post immediately
        "cap": num("cap", 1, 50, 6),                # per account per day
    }


def _campaign(entry: dict, base: dict = None):
    """Normalise one campaign dict; None when it has no name."""
    name = _squash(entry.get("name"), 120)
    if not name:
        return None
    key, cid, url, thumb, logo = (
        str(entry.get(field) or "").strip()
        for field in ("key", "id", "url", "thumb", "logo"))

    try:
        rate = float(entry.get("rate") or 0)
        rate = max(0.0, min(1000.0, rate)) if rate == rate and abs(rate) != float("inf") else 0.0
    except (TypeError, ValueError, OverflowError):
        rate = 0.0
    try:
        color = int(entry["color"]) if entry.get("color") is not None else -1
    except (TypeError, ValueError, OverflowError):
        color = -1

    brief = str(entry.get("brief") or "").replace("\r\n", "\n").replace("\r", "\n")
    brief = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]+", " ", brief).strip()[:4000]

    tags = entry.get("hashtags", entry.get("tags"))  # brief name for a day
    if tags is None:
        hashtags = brief_tags(brief)
    elif isinstance(tags, list):
        hashtags = tag_list(" ".join(str(t) for t in tags))
    else:
        hashtags = tag_list(str(tags))

    logo_ok = bool(re.fullmatch(r"logo[\w\-]{0,20}\.\w{3,4}", logo)
                   and Path(logo).suffix.lower() in LOGO_TYPES)
    return {
        "key": key if re.fullmatch(r"[a-z0-9]{8}", key) else secrets.token_hex(4),
        # Listed-campaign UUID; "" for hand-made campaigns.
        "id": cid if re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", cid) else "",
        "name": name,
        "url": url[:300] if re.fullmatch(r"https://\S{4,296}", url) else "",
        "rate": round(rate, 2),
        "brief": brief,
        "thumb": thumb if re.fullmatch(_OWN_PIC, thumb) else "",
        "hashtags": hashtags,
        "color": color if 0 <= color < COLORS else -1,  # -1 = assign on write
        "logo": logo if logo_ok else "",
        "logo_pos": entry.get("logo_pos") if entry.get("logo_pos") in LOGO_POS else "tl",
        "logo_size": entry.get("logo_size") if entry.get("logo_size") in ("s", "m", "l") else "m",
        "overlay_text": re.sub(r"[\x00-\x1f{}\\\\]+", " ",
                               str(entry.get("overlay_text") or "")).strip()[:60],
        "rules": _rules(entry.get("rules"), base or DEFAULTS),
        "autopost": _autopost(entry.get("autopost")),
        "ready": bool(entry.get("ready", True)),
    }


def lib_all() -> list:
    uid = ctx.uid()
    cached = _lib_mem.get(uid)
    if cached is None:
        try:
            raw = json.loads((_lib_dir() / "campaigns.json")
                             .read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            raw = []
        cached = [c for c in (_campaign(e) for e in raw
                              if isinstance(e, dict)) if c] \
            if isinstance(raw, list) else []
        _lib_mem[uid] = cached
    return copy.deepcopy(cached)


def _lib_write(campaigns: list):
    # Give every campaign its own colour while colours remain.
    for index, entry in enumerate(campaigns):
        if entry["color"] < 0:
            used = {x["color"] for x in campaigns}
            entry["color"] = next((n for n in range(COLORS) if n not in used),
                                  index % COLORS)
    with _lock:
        directory = _lib_dir()
        directory.mkdir(parents=True, exist_ok=True)
        tmp = directory / "campaigns.json.tmp"
        tmp.write_text(json.dumps(campaigns, indent=1), encoding="utf-8")
        tmp.replace(directory / "campaigns.json")
        _lib_mem[ctx.uid()] = copy.deepcopy(campaigns)
    ctx.bump()


def _lib_import(campaigns: list, cid: str):
    """Move campaigns stored on a creator into the account library."""
    library = lib_all()
    known = {e["key"] for e in library}
    fresh = [e for e in campaigns if e["key"] not in known]
    if not fresh:
        return
    for entry in fresh:
        if entry.get("logo"):
            src = root(cid) / entry["logo"]
            dst = _lib_dir() / entry["logo"]
            try:
                if src.is_file() and not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dst)
            except OSError:
                pass
    _lib_write(library + fresh)


def campaign(creator: dict, key):
    """Library campaign by key, or None. (``creator`` kept for callers.)"""
    if not key:
        return None
    return next((e for e in lib_all() if e["key"] == key), None)


def lib_add(entry: dict, base: dict = None):
    """Add a campaign to the library awaiting setup.

    A listed campaign already present is refreshed in place (its look is
    kept). Returns (campaign, hashtags it brought).
    """
    library = lib_all()
    incoming = _campaign(
        {**{k: v for k, v in entry.items()
            if k in ("id", "name", "url", "rate", "brief", "thumb")},
         "ready": False}, base)
    if not incoming:
        raise ValueError("Give the campaign a name.")

    existing = next((x for x in library
                     if incoming["id"] and x["id"] == incoming["id"]), None)
    if existing:
        have = {t.lower() for t in existing["hashtags"]}
        brought = [t for t in incoming["hashtags"] if t.lower() not in have]
        merged = _campaign({
            **existing,
            **{k: incoming[k] for k in ("name", "url", "rate", "brief", "thumb")},
            "hashtags": (existing["hashtags"] + brought)[:12],
        })
        library[library.index(existing)] = merged
        incoming = merged
    elif len(library) >= MAX_LIB:
        raise ValueError(f"You can have up to {MAX_LIB} campaigns. Remove one first.")
    else:
        brought = incoming["hashtags"]
        library.append(incoming)

    _lib_write(library)
    return campaign(None, incoming["key"]), brought


def lib_edit(key: str, data: dict):
    """Edit a library campaign. Returns (campaign, hashtags added by brief)."""
    library = lib_all()
    old = next((e for e in library if e["key"] == key), None)
    if not old:
        raise KeyError(key)

    changes = {k: data[k] for k in
               ("name", "url", "rate", "brief", "hashtags", "overlay_text",
                "logo_pos", "logo_size", "color", "ready")
               if data.get(k) is not None}
    if isinstance(data.get("autopost"), dict):
        changes["autopost"] = {**old.get("autopost", {}), **data["autopost"]}
    if isinstance(data.get("rules"), dict):
        changes["rules"] = _rules(
            {**old["rules"],
             **{k: v for k, v in data["rules"].items() if k in RULE_KEYS}},
            old["rules"])

    added = []
    if "brief" in changes and "hashtags" not in changes:
        have = [t.lower() for t in old["hashtags"]]
        added = [t for t in brief_tags(changes["brief"])
                 if t.lower() not in have][:max(0, 12 - len(have))]
        changes["hashtags"] = old["hashtags"] + added

    updated = _campaign({**old, **changes})
    if not updated:
        raise ValueError("Give the campaign a name.")
    if updated["color"] < 0:
        updated["color"] = old["color"]
    library[library.index(old)] = updated
    _lib_write(library)

    if updated["ready"] and not old.get("ready", True):
        # Just became usable: streamers who picked it but use none start now.
        for creator in all_creators():
            if key in creator.get("campaign_keys", []) \
                    and not creator.get("campaign_use"):
                creator["campaign_use"] = key
                _write(_fix(creator))
    return updated, added


def lib_drop(key: str):
    """Remove a campaign everywhere: library, streamers, and its logo."""
    library = lib_all()
    old = next((e for e in library if e["key"] == key), None)
    if not old:
        raise KeyError(key)
    library.remove(old)
    _lib_write(library)
    if old["logo"] and not any(e["logo"] == old["logo"] for e in library):
        (_lib_dir() / old["logo"]).unlink(missing_ok=True)
    for creator in all_creators():
        if key in creator.get("campaign_keys", []) \
                or creator.get("campaign_use") == key:
            creator["campaign_keys"] = [k for k in creator["campaign_keys"]
                                        if k != key]
            if creator.get("campaign_use") == key:
                creator["campaign_use"] = ""
            _write(_fix(creator))
    return old


def lib_logo_dir() -> Path:
    directory = _lib_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def lib_set_logo(key: str, filename: str) -> dict:
    """Record a campaign's logo file ('' removes it)."""
    library = lib_all()
    entry = next((x for x in library if x["key"] == key), None)
    if not entry:
        raise KeyError(key)
    if entry["logo"] and entry["logo"] != filename and not any(
            x["logo"] == entry["logo"] for x in library if x is not entry):
        (_lib_dir() / entry["logo"]).unlink(missing_ok=True)
    entry["logo"] = filename
    _lib_write(library)
    return campaign(None, key)


# ------------------------------------------- creator <-> campaign linking

def add_campaign(cid, entry: dict):
    """Add/find a campaign and let this streamer use it.

    Returns (creator, campaign, hashtags it brought). A campaign added
    from a streamer inherits that streamer's clip settings as its rules.
    """
    creator = get(cid)
    if not creator:
        raise KeyError(cid)
    if len(creator["campaign_keys"]) >= MAX_CAMPAIGNS:
        raise ValueError(
            f"A streamer can use up to {MAX_CAMPAIGNS} campaigns. Remove one first.")
    entry, brought = lib_add(entry, creator)
    if entry["key"] not in creator["campaign_keys"]:
        creator["campaign_keys"].append(entry["key"])
    if not creator.get("campaign_use") and entry.get("ready"):
        creator["campaign_use"] = entry["key"]
    _write(_fix(creator))
    return get(cid), entry, brought


def edit_campaign(cid, key: str, data: dict):
    entry, added = lib_edit(key, data)
    return (get(cid) if cid else None), entry, added


def drop_campaign(cid, key: str):
    """Streamer stops using a campaign (it stays in the library)."""
    creator = get(cid)
    entry = campaign(creator, key)
    if not creator or not entry:
        raise KeyError(key)
    creator["campaign_keys"] = [k for k in creator["campaign_keys"] if k != key]
    if creator.get("campaign_use") == key:
        creator["campaign_use"] = ""
    _write(_fix(creator))
    return creator, entry


def settings_for(creator: dict, key="") -> dict:
    """Creator settings with one campaign's result rules applied."""
    entry = campaign(creator, key) if key else None
    out = {**creator, **entry["rules"]} if entry else dict(creator)
    out["template"], out["look"] = templates.pick(None, creator)
    out["layout"] = out["look"]["layout"]
    return out


def with_tags(creator: dict, tags, key="") -> list:
    """Clip hashtags with the campaign's first (it checks for those)."""
    mine = (campaign(creator, key) or {}).get("hashtags", [])
    mine_lower = {m.lower() for m in mine}
    rest = [t for t in (tags or []) if str(t).lower() not in mine_lower]
    return (mine + rest)[:12]


def logo_path(creator: dict, key):
    entry = campaign(creator, key)
    if not entry or not entry["logo"]:
        return None
    path = _lib_dir() / entry["logo"]
    return path if path.is_file() else None


def clip_extras(creator: dict, key="") -> dict:
    """What a campaign stamps on clips: logo placement and small text."""
    entry = campaign(creator, key)
    out = {}
    path = logo_path(creator, key)
    if path:
        out["logo"] = {"path": str(path), "pos": entry["logo_pos"],
                       "size": entry["logo_size"]}
    if entry and entry["overlay_text"]:
        out["note"] = entry["overlay_text"]
    return out


def set_logo(cid, key: str, filename: str) -> dict:
    lib_set_logo(key, filename)
    return get(cid) if cid else None


# ------------------------------------------------------- creator normalising

def _fix_channels(creator):
    channels = {k: channel_link(v)
                for k, v in (creator.get("channels") or {}).items()
                if k in PLATFORMS and v}
    if creator.get("channel"):
        creator["channel"] = channel_link(creator["channel"])
        platform = platform_key(creator["channel"])
        if platform and creator["channel"] not in channels.values():
            channels.setdefault(platform, creator["channel"])
    creator["channels"] = channels
    if creator.get("channel") not in channels.values():
        creator["channel"] = next(
            (channels[k] for k in PLATFORMS if k in channels), "")


def _legacy_campaigns(creator):
    """Campaigns embedded on the creator, incl. pre-list single campaign."""
    raw = creator.get("campaigns")
    camps = [c for c in (_campaign(e, creator) for e in raw
                         if isinstance(e, dict)) if c] \
        if isinstance(raw, list) else []

    if (creator.get("campaigns_v") or 0) >= 2:
        return camps

    # Before campaigns had their own look, logo/text/hashtags sat on the
    # creator and there was room for a single campaign.
    carried = {
        "logo": creator.get("logo") or "",
        "logo_pos": creator.get("logo_pos"),
        "logo_size": creator.get("logo_size"),
        "overlay_text": creator.get("overlay_text") or "",
        "hashtags": tag_list(creator.get("campaign_tags") or ""),
    }
    if not camps and (creator.get("campaign_name") or creator.get("campaign_url")
                      or carried["logo"] or carried["overlay_text"]
                      or carried["hashtags"]):
        camps = [_campaign({
            "key": "first001",
            "name": creator.get("campaign_name") or "My campaign",
            "url": creator.get("campaign_url"),
            "rate": creator.get("rate_per_1k"),
            "hashtags": [],
        }, creator)]
    if camps and any(carried[k] for k in ("logo", "overlay_text", "hashtags")) \
            and not (camps[0]["logo"] or camps[0]["overlay_text"]):
        camps[0] = _campaign(
            {**camps[0], **{k: v for k, v in carried.items() if v}}, creator)
    if camps and not creator.get("campaign_use") and camps[0].get("ready", True):
        creator["campaign_use"] = camps[0]["key"]
    return camps


def _fix(creator: dict) -> dict:
    """Normalise a creator in place, migrating older saved shapes.

    Invariants restored: one channel per platform with ``channel``
    among them; campaigns live in the account library (creator keeps
    keys); only a set-up campaign can be in use; pre-template streamers
    keep their old look via an equivalent template.
    """
    _fix_channels(creator)
    if not creator.get("ai_every_min"):
        # "Auto" (0) is gone: loudness/chat jumps are always checked.
        # Check frequency itself is the owner's paid choice; untouched.
        creator["ai_every_min"] = DEFAULTS["ai_every_min"]

    camps = _legacy_campaigns(creator)
    for key in ("logo", "logo_pos", "logo_size", "overlay_text", "campaign_tags"):
        creator.pop(key, None)

    if ctx.uid_or_none() is None:
        return creator      # no session: library/templates unreachable

    if not creator.get("template_v"):
        if not creator.get("template") and \
                (creator.get("style"), creator.get("layout")) not in \
                (("bounce", "blur"), (None, None)):
            creator["template"] = templates.for_legacy(
                creator.get("style"), creator.get("layout"))
        creator["template_v"] = 1

    keys = [k for k in (creator.get("campaign_keys") or [])
            if isinstance(k, str)]
    if camps and creator.get("id"):
        _lib_import(camps, creator["id"])
        keys += [e["key"] for e in camps if e["key"] not in keys]

    library = {e["key"]: e for e in lib_all()}
    creator["campaign_keys"] = [k for k in keys if k in library][:MAX_CAMPAIGNS]
    creator["campaigns"], creator["campaigns_v"] = [], 3

    use = creator.get("campaign_use")
    if use not in library or not library[use].get("ready", True):
        use = creator["campaign_use"] = ""
    if use and use not in creator["campaign_keys"]:
        creator["campaign_keys"].insert(0, use)

    main = library.get(use)
    if main:
        creator["campaign_name"] = main["name"]
        creator["campaign_url"] = main["url"]
        creator["rate_per_1k"] = main["rate"]
    else:
        creator["campaign_name"] = creator["campaign_url"] = ""
    return creator


# ------------------------------------------------------------ creator input

def _clean(data: dict) -> dict:
    """Validate creator fields from a request; unknown fields dropped."""
    out = {}
    for key in DEFAULTS:
        if key == "captions":
            if key in data:
                if not isinstance(data[key], bool):
                    raise ValueError("Captions must be on or off.")
                out[key] = data[key]
            continue
        if key not in data or (data[key] is None and key != "cam"):
            continue
        value = data[key]

        if key in NUMERIC:
            lo, hi = NUMERIC[key]
            value = _clamped_int(value, lo, hi, lo)
        elif key in ("auto_watch", "autopost", "ai_only_on_spike", "live_review"):
            value = bool(value)
        elif key == "channels":
            items = value.items() if isinstance(value, dict) else []
            value = {p: channel_link(str(u).strip()[:300])
                     for p, u in items if p in PLATFORMS and str(u).strip()}
        elif key == "channel":
            value = channel_link(str(value).strip()[:300])
        elif key == "accounts":
            value = [str(x) for x in value][:20] if isinstance(value, list) else []
        elif key == "hook_text":
            value = clean_hook(value)
        elif key == "description_text":
            value = clean_description(value)
        elif key == "rate_per_1k":
            try:
                rate = float(value or 0)
            except (TypeError, ValueError, OverflowError):
                rate = 0.0
            value = max(0.0, min(1000.0, rate)) if rate == rate and abs(rate) != float("inf") else 0.0
        elif key == "decide_mode":
            value = value if value in ("both", "either") else "both"
        elif key == "privacy":
            value = value if value in ("public", "unlisted", "private") else "public"
        elif key == "lang":
            from . import fetch_model
            value = value if fetch_model.known(value) else "en"
        elif key in ("campaigns", "campaign_name", "campaign_url"):
            continue        # only the campaign functions change these
        elif key == "campaign_use":
            value = str(value)[:8]          # validated in _fix
        elif key == "campaign_keys":
            value = [str(x)[:8] for x in value][:MAX_CAMPAIGNS] \
                if isinstance(value, list) else []
        elif key == "cam":
            from . import facecam
            value = facecam.clean(value)
        elif key in ("cam_auto", "cam_none"):
            value = bool(value)
        elif key == "cap_lang":
            from . import brain
            value = value if value in brain.CAP_LANGS else ""
        elif key == "quality":
            value = 1080 if str(value) == "1080" else 720
        elif key == "template":
            value = str(value)[:12]
            if value and not templates.get(value):
                raise ValueError("That style isn't there any more. Pick another one.")
        else:
            value = str(value).strip()[:300]
        out[key] = value
    return out


# -------------------------------------------------------------- persistence

def _mine() -> dict:
    uid = ctx.uid()
    cached = _mem.get(uid)
    if cached is None:
        loaded = {}
        for path in sorted(_root().glob("*/creator.json")):
            try:
                creator = _fix({**DEFAULTS,
                                **json.loads(path.read_text(encoding="utf-8"))})
                loaded[creator.get("id") or path.parent.name] = creator
            except Exception:  # noqa: BLE001 - skip unreadable workspaces
                pass
        with _lock:
            cached = _mem.setdefault(uid, loaded)
    return cached


def forget(uid: str):
    """Drop the cache after files changed outside this module."""
    _mem.pop(uid, None)
    ctx.bump(uid)


def all_creators() -> list:
    return [copy.deepcopy(c) for c in list(_mine().values())]


def get(cid):
    if not cid or not re.fullmatch(r"[\w\-]{1,60}", str(cid)):
        return None
    creator = _mine().get(str(cid))
    return copy.deepcopy(creator) if creator else None


def _write(creator):
    with _lock:
        directory = root(creator["id"])
        for sub in ("videos", "live"):
            (directory / sub).mkdir(parents=True, exist_ok=True)
        tmp = directory / "creator.json.tmp"
        tmp.write_text(json.dumps(creator, indent=1), encoding="utf-8")
        tmp.replace(directory / "creator.json")
        _mine()[creator["id"]] = copy.deepcopy(creator)
    ctx.bump()


def create(data: dict) -> dict:
    creator = _fix({**DEFAULTS, "must_clip_v": 1, **_clean(data)})
    if not creator["name"]:
        raise ValueError("Give the creator a name.")
    slug = re.sub(r"[^a-z0-9]+", "-", creator["name"].lower()).strip("-")[:40] \
        or "creator"
    cid, suffix = slug, 2
    while root(cid).exists():
        cid, suffix = f"{slug}-{suffix}", suffix + 1
    creator.update(id=cid, created=time.time())
    _write(creator)
    log(cid, f"Workspace created for {creator['name']}")
    return creator


def update(cid, data: dict) -> dict:
    creator = get(cid)
    if not creator:
        raise KeyError(cid)
    changes = _clean(data)
    if "channels" in changes and "channel" not in changes \
            and creator["channel"] not in changes["channels"].values():
        creator["channel"] = ""     # recording channel removed: fall back
    if "channel" in changes and changes["channel"] \
            and "channels" not in changes:
        platform = platform_key(changes["channel"])
        changes["channels"] = {**creator["channels"],
                               platform: changes["channel"]}
    creator.update(changes)
    _fix(creator)
    if creator["min_len"] >= creator["max_len"]:
        raise ValueError("Shortest clip must be shorter than longest clip.")
    _write(creator)
    return creator


def set_profiles(cid, profiles: dict, extra: dict = None):
    """Store each channel's public profile/live state (profiles.refresh)."""
    with _lock:
        creator = get(cid)
        if not creator:
            return

        def snapshot():
            return json.dumps(
                [creator.get("profiles"),
                 {k: creator.get(k) for k in (extra or {})}],
                sort_keys=True, default=str)

        before = snapshot()
        creator["profiles"] = {k: v for k, v in profiles.items()
                               if k in creator["channels"]}
        main = platform_key(creator["channel"]) if creator["channel"] else ""
        creator["profile"] = creator["profiles"].get(main) or \
            next(iter(creator["profiles"].values()), {})
        creator.update(extra or {})

        # Ignore pure "checked just now" movement: keep it in memory,
        # but there is nothing new to save or show.
        strip_live_at = lambda text: re.sub(r'"live_at": [\d.]+', "", text)  # noqa: E731
        if strip_live_at(before) == strip_live_at(snapshot()):
            _mine()[creator["id"]] = copy.deepcopy(creator)
            return
        _write(creator)


# --------------------------------------------------------------------- log

def log(cid, msg: str):
    if not cid or ctx.uid_or_none() is None or not root(cid).exists():
        return
    path = root(cid) / "log.jsonl"
    with _lock:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"t": time.time(), "msg": msg}) + "\n")
        try:
            if path.stat().st_size > LOG_MAX_BYTES:
                # Weeks-long streams must not grow this file forever.
                lines = path.read_text(encoding="utf-8", errors="ignore") \
                    .splitlines()[-LOG_KEEP_LINES:]
                path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError:
            pass
    ctx.bump()


def read_log(cid, n=40) -> list:
    """Newest ``n`` log entries, newest first; reads only the file tail."""
    path = root(cid) / "log.jsonl"
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - LOG_TAIL_BYTES))
            raw = handle.read()
    except OSError:
        return []
    lines = raw.decode("utf-8", errors="ignore").splitlines()
    if size > LOG_TAIL_BYTES:
        lines = lines[1:]           # first line starts mid-entry
    entries = []
    for line in reversed(lines[-n:]):
        try:
            entries.append(json.loads(line))
        except ValueError:
            pass
    return entries
