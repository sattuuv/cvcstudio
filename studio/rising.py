"""Rising now: which of your streamers' new videos to clip first.

Each channel's public YouTube feed (youtube.com/feeds/videos.xml) lists
its latest uploads, when each went up and how many views it has -- free,
and without a key. A video's pace is its views per hour since it went
up; it counts as rising when that pace is well above the channel's
usual one, taken as the middle pace of its recent videos so one old hit
cannot skew the yardstick.

A rough guide, not a forecast: a brand-new video always looks fast in
its first hours, which is why the first hour counts as a whole hour.
Shorts are left out, since they are already clips. A channel is read at
most once every fifteen minutes and everyone who follows it shares that
read; a channel YouTube would not answer for is left alone for a while
instead of being asked again on every visit.
"""
from __future__ import annotations

import re
import statistics
import time
import xml.etree.ElementTree as ET
from datetime import datetime

from . import creators, discover, profiles

FEED = "https://www.youtube.com/feeds/videos.xml?channel_id="
EVERY = 15 * 60         # seconds a channel's feed is reused
DAYS = 14               # only videos newer than this are shown
HOT = 1.5               # this many times the channel's usual pace counts as rising
MAX_FEED = 2_000_000    # bytes; a feed is small, anything bigger is not a feed
RETRY = 5 * 60          # seconds before a channel that failed is asked again
NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}

_CHANNEL_IN_LINK = re.compile(r"/channel/(UC[\w-]{22})")
_VIDEO_ID = re.compile(r"[\w-]{11}")
# Where a channel page states its own id, most trustworthy first: the
# canonical link is the page saying "this is me", the JSON fields are
# fallbacks for pages that omit it.
_ID_ON_PAGE = (
    re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"'),
    re.compile(r'"(?:channelId|externalId)":"(UC[\w-]{22})"'),
)

_ids: dict = {}       # channel link -> its channel id, which never changes
_refused: dict = {}   # channel link -> when YouTube last would not answer for it


def channel_id(url: str) -> str:
    """The UC... id behind a YouTube channel link.

    A /channel/UC... link carries the id itself. A handle or /c/ name
    has to be read from the channel's page, once, and is remembered:
    a channel's id never changes even when its handle does.
    """
    direct = _CHANNEL_IN_LINK.search(url)
    if direct:
        return direct.group(1)
    if url not in _ids:
        _, raw = profiles._get(url)
        page = raw.decode("utf-8", "replace")
        for pattern in _ID_ON_PAGE:
            found = pattern.search(page)
            if found:
                _ids[url] = found.group(1)
                break
        else:
            raise ValueError("YouTube did not say which channel this is")
    return _ids[url]


def _views(entry) -> int:
    """The view count a feed entry claims; unreadable counts as none.

    One malformed entry should cost that video its pace, not the whole
    channel its place on the page.
    """
    stats = entry.find("media:group/media:community/media:statistics", NS)
    try:
        return int((stats.get("views") if stats is not None else 0) or 0)
    except (TypeError, ValueError):
        return 0


def _video(entry, now: float) -> dict | None:
    """One feed entry as a video row, or None when it is not one to show."""
    vid = entry.findtext("yt:videoId", "", NS)
    link = entry.find("a:link", NS)
    if not _VIDEO_ID.fullmatch(vid):
        return None
    if link is not None and "/shorts/" in (link.get("href") or ""):
        return None  # already a clip; nothing to make from it
    try:
        went_up = datetime.fromisoformat(entry.findtext("a:published", "", NS)).timestamp()
    except ValueError:
        return None
    views = _views(entry)
    hours = max(1.0, (now - went_up) / 3600)
    return {
        "id": vid,
        "url": "https://www.youtube.com/watch?v=" + vid,
        "title": entry.findtext("a:title", "", NS)[:200],
        "published": went_up,
        "views": views,
        "per_hour": round(views / hours, 1),
    }


def parse(xml: bytes, now: float) -> list:
    """The feed's videos (shorts left out), each with views and views per hour.

    ``now`` is passed in rather than read here so a whole page of
    channels is judged at the same moment, and so tests can fix it.
    """
    videos, seen = [], set()
    for entry in ET.fromstring(xml).findall("a:entry", NS):
        video = _video(entry, now)
        if video is None or video["id"] in seen:
            continue
        seen.add(video["id"])
        videos.append(video)
    return videos


def channel(url: str) -> list:
    """One channel's recent videos, from the shared fifteen-minute read.

    A failure is remembered for a few minutes: the page naming the
    channel as unreadable is answer enough, and asking YouTube again on
    every visit helps nobody.
    """
    if time.time() - _refused.get(url, 0) < RETRY:
        raise OSError("YouTube did not answer for this channel a moment ago")
    try:
        cid = channel_id(url)

        def read():
            _, raw = profiles._get(FEED + cid, "application/atom+xml", MAX_FEED)
            return parse(raw, time.time())

        return discover._shared("rise:" + cid, EVERY, read)
    except Exception:
        _refused[url] = time.time()
        raise


def _youtube_of(creator: dict) -> str:
    return (creator.get("channels") or {}).get("youtube") or ""


def mine(clipped=()) -> dict:
    """The newest videos of the asker's streamers, fastest first.

    Only streamers with a YouTube channel take part; the rest are named
    under "without" so the page can say why they are missing. Channels
    are read side by side, and one that cannot be read is named under
    "failed" while the others still show. ``clipped`` holds the video
    ids already made into clips here, so the page can say so.
    """
    everyone = creators.all_creators()
    with_channel = [c for c in everyone if _youtube_of(c)]
    reads = {c["id"]: profiles._pool.submit(channel, _youtube_of(c)) for c in with_channel}

    now, videos, failed = time.time(), [], []
    for creator in with_channel:
        try:
            feed = reads[creator["id"]].result(timeout=20)
        except Exception:  # noqa: BLE001 - one unreadable channel leaves the rest shown
            failed.append(creator["name"])
            continue
        usual = statistics.median([v["per_hour"] for v in feed]) if feed else 0
        for video in feed:
            if now - video["published"] > DAYS * 86400:
                continue
            pace = round(video["per_hour"] / usual, 1) if usual else 0
            videos.append({
                **video,
                "creator": creator["id"],
                "name": creator["name"],
                "pace": pace,
                "rising": pace >= HOT,
                "clipped": video["id"] in clipped,
                "thumb": discover.pic(f"https://i.ytimg.com/vi/{video['id']}/mqdefault.jpg", 640),
            })

    videos.sort(key=lambda v: -v["per_hour"])
    return {
        "videos": videos,
        "channels": len(with_channel),
        "failed": failed,
        "without": [c["name"] for c in everyone if not _youtube_of(c)],
    }
