"""Getting video in: link download, probing, audio extraction, loudness.

Everything that fetches from the outside world lives here, behind a few
rules that the rest of the studio relies on:

* Only known video sites are fetched (:func:`site_allowed`). Links come
  from users and the server opens them, so arbitrary addresses are refused
  rather than fetched — that is what keeps this from being an open proxy
  into the machine's own network.
* A playlist handed to ffmpeg is rebuilt from pieces whose addresses are
  http/https and nothing else (:func:`_small_playlist`). Playlists come
  from outside too, and ffmpeg would happily open a ``file:`` or ``data:``
  address named in one.
* Pictures for the page come back inline as data URIs, size-capped and
  type-checked, because the page may only load images from this site.

YouTube deserves its own paragraph. It sometimes refuses a server's
downloads altogether ("sign in to confirm you're not a bot"), or hands
over the page and then refuses the video data itself (HTTP 403). That is a
refusal of one way of asking from one address, not of the video, so
:func:`_yt` asks several ways in turn: straight from this machine; from
this machine as another YouTube app (those are often still answered); then
through each address in ``CLIPVAULT_STUDIO_YT_PROXIES`` if any are set
(optional, the operator's own). A way that was refused is skipped for a
few minutes, and the way that worked is tried first next time. Only when
every way is refused is the link turned away, with a clear message and a
short pause before YouTube is asked again — retrying a refusal instantly
and endlessly is how a temporary refusal becomes a longer one.
"""
import base64
import json
import re
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf

from . import config, safe

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# --------------------------------------------------------------- YouTube refusing this server

YT_PAUSE = 600                       # seconds a refused way of asking is skipped
_yt_refused_until = 0.0              # until when YouTube links are turned away at once
_ROUTE_REFUSED: dict = {}            # route name -> refused until
_ROUTE_LAST = ""                     # the last route that worked: tried first next time

YT_BLOCKED = ("YouTube isn't letting ClipVault Studio download videos right now. Upload the video file instead, or use a "
              "Twitch or Kick link. "
              "YouTube links will be tried again in a few minutes.")

_BOT_CHECK = re.compile(r"not a bot|confirm you.?re not|sign in to confirm(?! your age)", re.I)
# YouTube can also hand over the page and then refuse the video itself
# ("unable to download video data: HTTP Error 403: Forbidden"): that is a
# refusal too, so the next way is tried. A stretch of a video comes through
# ffmpeg, which reports the same refusal as exiting with code 8.
_DATA_REFUSED = re.compile(r"HTTP Error 403|403: Forbidden|ffmpeg exited with code 8", re.I)
_PROXY_DOWN = re.compile(r"Unable to connect to proxy|ProxyError|Tunnel connection failed|Connection refused", re.I)

# Asked as these YouTube apps, in this order, when the plain way is refused.
_PLAYER_CLIENTS = ["web_safari", "mweb", "android_vr"]


class YouTubeBlocked(RuntimeError):
    """Every way of asking YouTube is refused right now. The message is the
    plain-language one shown to the person; callers catch this type to
    offer the upload-a-file path instead."""


def _host(url) -> str:
    return (urllib.parse.urlparse((url or "").strip()).hostname or "").lower()


def is_youtube(url: str) -> bool:
    host = _host(url)
    return host in ("youtube.com", "youtu.be") or host.endswith((".youtube.com", ".youtu.be"))


def youtube_paused() -> bool:
    return time.time() < _yt_refused_until


def check_youtube(url: str):
    """Raise YouTubeBlocked straight away if YouTube is refusing this
    server right now, instead of making the person wait for it to fail."""
    if is_youtube(url) and youtube_paused():
        raise YouTubeBlocked(YT_BLOCKED)


def note_refusal(url: str, err) -> bool:
    """Is this error YouTube refusing the server? (The routes in _yt are
    already tried by then.)"""
    return bool(is_youtube(url) and (_BOT_CHECK.search(str(err)) or _DATA_REFUSED.search(str(err))))


def _routes() -> list:
    """Every way of asking YouTube, best first: plain, as another app, then
    both of those through each configured proxy address."""
    as_apps = {"extractor_args": {"youtube": {"player_client": _PLAYER_CLIENTS}}}
    routes = [("direct", {}), ("apps", dict(as_apps))]
    for n, proxy in enumerate(config.YT_PROXIES):
        routes.append((f"via{n}", {"proxy": proxy}))
        routes.append((f"via{n}-apps", {"proxy": proxy, **as_apps}))
    if _ROUTE_LAST:
        routes.sort(key=lambda r: r[0] != _ROUTE_LAST)
    return routes


def _refused(route_options, error) -> bool:
    """Was this failure a refusal of this way of asking (try the next way),
    rather than a real problem with the video (report it as it is)?"""
    message = str(error)
    if _BOT_CHECK.search(message) or _DATA_REFUSED.search(message):
        return True
    # Our other address being down says nothing about the video either.
    return bool(route_options.get("proxy") and _PROXY_DOWN.search(message))


def _yt(url, work):
    """Run ``work(extra yt-dlp options)`` for a link. Other sites are asked
    once, plainly. For YouTube, every route is tried in turn until one is
    not refused."""
    global _yt_refused_until, _ROUTE_LAST
    if not is_youtube(url):
        return work({})
    check_youtube(url)
    now = time.time()
    tried = 0
    for name, extra in _routes():
        if _ROUTE_REFUSED.get(name, 0) > now:
            continue
        tried += 1
        try:
            try:
                got = work(extra)
            except Exception as e:  # noqa: BLE001
                # One refused download is often a hiccup: once more, on
                # fresh links. A bot check is not a hiccup, so it moves
                # straight to the next way of asking.
                if not _DATA_REFUSED.search(str(e)) or _BOT_CHECK.search(str(e)):
                    raise
                time.sleep(3)
                got = work(extra)
        except Exception as e:  # noqa: BLE001
            if not _refused(extra, e):
                raise
            _ROUTE_REFUSED[name] = time.time() + YT_PAUSE
            continue
        _ROUTE_LAST = name
        return got
    # Every way is refused right now: turn YouTube links away for a little
    # while instead of each one waiting to fail. If no route was even
    # available to try, the pause is shorter — they are already cooling down.
    _yt_refused_until = time.time() + (YT_PAUSE if tried else 60)
    raise YouTubeBlocked(YT_BLOCKED)


def site_allowed(url: str) -> bool:
    """Links are fetched by the server, so only known video sites are
    accepted (never arbitrary addresses)."""
    try:
        parsed = urllib.parse.urlparse((url or "").strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https"):
        return False
    # The allowed host on another port, or with userinfo dressing it
    # up, is not the allowed site.
    if not safe.url_is_public(url, hosts=config.ALLOWED_SITES):
        return False
    return any(host == site or host.endswith("." + site) for site in config.ALLOWED_SITES)


# --------------------------------------------------------------- running ffmpeg and friends

def run(cmd, cwd=None, timeout=3600):
    """Run a media tool and return its stdout. Failures say which tool and
    show the tail of its own error, which is the part that explains it."""
    try:
        done = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", creationflags=NO_WINDOW, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{Path(str(cmd[0])).name} took too long and was stopped.")
    if done.returncode != 0:
        raise RuntimeError(f"{Path(str(cmd[0])).name} failed: {done.stderr[-1500:]}")
    return done.stdout


class _Quiet:
    """yt-dlp's logger, silenced: its progress chatter is not the person's
    business, and its errors come back as exceptions we already handle."""
    def debug(self, m): pass
    def info(self, m): pass
    def warning(self, m): pass
    def error(self, m): pass


def _ydl(opts):
    import yt_dlp
    # A channel or playlist link is answered as "a list" straight away,
    # never walked video by video.
    return yt_dlp.YoutubeDL({"noplaylist": True, "quiet": True, "no_warnings": True, "logger": _Quiet(),
                             "extract_flat": "in_playlist", "playlistend": 1, "socket_timeout": 20,
                             "concurrent_fragment_downloads": 4,
                             # Windows can briefly lock a just-finished file (antivirus, OneDrive), so
                             # renaming it failed with "[WinError 5] Access is denied": the downloader
                             # now waits and tries again.
                             "file_access_retries": 10, **opts})


def _video_format(height):
    """Prefer H.264 video with M4A audio at or under the asked height —
    the combination every player and editor downstream accepts — and fall
    back step by step rather than failing."""
    return f"bv*[height<={height}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={height}]+ba/b[height<={height}]/b"


def _biggest(job_dir: Path, stem: str) -> Path:
    """The file a download produced: the largest finished file with that
    stem (partial-download leftovers do not count)."""
    files = sorted((p for p in job_dir.glob(stem + ".*") if p.suffix not in (".part", ".ytdl")),
                   key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        raise RuntimeError("Download finished but no file was produced.")
    return files[0]


def _fetch(url, limit, timeout):
    """Read at most ``limit`` bytes of a web address. Returns
    (bytes, content type). Raises on any failure; callers decide whether a
    missing picture is worth mentioning (usually it is not)."""
    # Thumbnail/storyboard addresses come from the site being clipped,
    # so they are untrusted: https only, a public host, normal port,
    # and every redirect hop re-checked (safe.open_public). A picture
    # that fails this is simply missing, as callers already handle.
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with safe.open_public(request, timeout=timeout, schemes=("https",)) as answer:
        ctype = (answer.headers.get("Content-Type") or "").split(";")[0].strip()
        return answer.read(limit), ctype


# --------------------------------------------------------------- what a link is

def info(url: str) -> dict:
    """Title, channel and length, without downloading anything."""
    def work(x):
        with _ydl(x) as ydl:
            return ydl.extract_info(url, download=False)
    i = _yt(url, work)
    return {"title": i.get("title") or "", "uploader": i.get("uploader") or i.get("channel") or "",
            "duration": float(i.get("duration") or 0), "is_live": bool(i.get("is_live")),
            "thumbnail": i.get("thumbnail") or "", "kind": i.get("_type") or "video"}


def _json3_track(tracks):
    """The word-timed caption track from a list of caption formats."""
    return next((f for f in tracks or [] if f.get("ext") == "json3" and f.get("url")), None)


def youtube_words(url: str):
    """YouTube's own transcript of a video, word by word:
    ([{'w', 's', 'e'}, ...], language), or None if the video has none.
    Only the transcript in the language that was spoken is used, never a
    translation of it."""
    if not is_youtube(url):
        return None

    def work(x):
        with _ydl(x) as ydl:
            i = ydl.extract_info(url, download=False)
            auto = i.get("automatic_captions") or {}
            # The track in the language that was spoken: never YouTube's
            # translation of it into English.
            lang = str(i.get("language") or "").strip().lower()
            base = lang.split("-")[0] if lang else ""
            candidates = [f"{lang}-orig", lang, f"{base}-orig", base]
            key = next((c for c in candidates if c and c in auto), None)
            if not key:
                key = next((k for k in auto if k.endswith("-orig")), None)
            track = _json3_track(auto.get(key)) if key else None
            if not track:
                return None
            return ydl.urlopen(track["url"]).read(40_000_000), key
    got = _yt(url, work)
    if not got:
        return None
    raw, key = got
    return _caption_words(json.loads(raw)), key.replace("-orig", "")


def youtube_english_words(url: str):
    """YouTube's English captions of a video spoken in another language:
    ones a person wrote if there are any, otherwise YouTube's own
    translation of its transcript. Word list like youtube_words, or None."""
    if not is_youtube(url):
        return None

    def work(x):
        with _ydl(x) as ydl:
            i = ydl.extract_info(url, download=False)
            tracks = []
            # Human-written subtitles first, automatic ones after; within
            # each, plain English before a regional variant.
            for group in (i.get("subtitles") or {}, i.get("automatic_captions") or {}):
                for k in ("en", "en-US", "en-GB"):
                    tracks.append(_json3_track(group.get(k)))
            track = next((t for t in tracks if t), None)
            return ydl.urlopen(track["url"]).read(40_000_000) if track else None
    raw = _yt(url, work)
    if not raw:
        return None
    words = _caption_words(json.loads(raw))
    return words or None


def _caption_words(data: dict) -> list:
    """YouTube's timed caption events as a flat word list with start and
    end seconds. Sound labels ([Music], [Applause]) and words YouTube
    blanked out are dropped; a line with no word timings has its words
    spread evenly over the time the line was on screen."""
    out = []
    for event in data.get("events") or []:
        segs = [x for x in event.get("segs") or [] if (x.get("utf8") or "").strip()]
        if not segs:
            continue
        t0 = float(event.get("tStartMs") or 0)
        dur = float(event.get("dDurationMs") or 0)
        timed = len(segs) > 1 or "tOffsetMs" in segs[0]
        for seg in segs:
            parts = seg["utf8"].split()
            for n, word in enumerate(parts):
                if re.fullmatch(r"[\[(].*[\])]", word) or word in ("[", "]", "__"):
                    continue
                at = t0 + float(seg.get("tOffsetMs") or 0) if timed else t0 + dur * n / max(1, len(parts))
                out.append({"w": word, "s": round(at / 1000, 2)})
    out.sort(key=lambda w: w["s"])
    for n, word in enumerate(out):
        nxt = out[n + 1]["s"] if n + 1 < len(out) else word["s"] + 0.4
        word["e"] = round(max(word["s"] + 0.08, min(nxt, word["s"] + 0.6)), 2)
    return out


_PREVIEWS: dict = {}
_FRAMES: dict = {}


def _remember(cache, url, value, cap):
    """Cache an answer, keeping the cache bounded by dropping the oldest
    entry once it grows past ``cap``."""
    if len(cache) > cap:
        cache.pop(next(iter(cache)))
    cache[url] = value


def _oembed(url: str) -> dict:
    """YouTube's public oEmbed answer for a video: title, channel and
    picture, without asking its player. Empty if it has none (a channel, a
    private video...)."""
    try:
        query = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe="")
        raw, _ = _fetch(query, 200_000, timeout=8)
        data = json.loads(raw)
    except Exception:  # noqa: BLE001 - no oEmbed answer is a normal outcome
        return {}
    if not data.get("title"):
        return {}
    return {"title": data["title"], "uploader": data.get("author_name") or "", "duration": 0.0, "kind": "video",
            "is_live": "/live/" in urllib.parse.urlparse(url).path, "thumbnail": data.get("thumbnail_url") or ""}


def preview(url: str, deep: bool = True) -> dict:
    """What the user will get from a link, checked before any work starts.
    The thumbnail comes back inline (the page may only load images from
    this site). Cached, so retyping a link costs nothing. A YouTube link
    is looked up through oEmbed, never YouTube's player; with deep=False
    nothing else is ever asked."""
    url = url.strip()
    if url in _PREVIEWS:
        return _PREVIEWS[url]
    i = _oembed(url) if is_youtube(url) else {}
    if not i:
        if is_youtube(url) and not deep:
            raise ValueError("Couldn't open that video. Check the link is public and complete.")
        i = info(url)
    if i["kind"] != "video" or not i["title"]:
        raise ValueError("That link is a channel or playlist, not a single video.")
    thumb = ""
    address = i.get("thumbnail") or ""
    if address.startswith("https://"):
        try:
            data, ctype = _fetch(address, 600_000 + 1, timeout=6)
            if ctype in ("image/jpeg", "image/png", "image/webp") and len(data) <= 600_000:
                thumb = f"data:{ctype};base64," + base64.b64encode(data).decode()
        except Exception:  # noqa: BLE001 - a missing picture never blocks the video
            thumb = ""
    out = {"title": i["title"][:200], "uploader": i["uploader"][:120], "duration": i["duration"],
           "is_live": i["is_live"], "thumb": thumb}
    _remember(_PREVIEWS, url, out, 300)
    return out


def preview_frames(url: str, n: int = 12) -> dict:
    """A link's length and a few small pictures from along it, for picking
    the part to clip before it starts. The pictures come from the site's
    own seek-bar previews where it has them (nothing of the video is
    downloaded), and come back inline, since the page may only load images
    from this site. Cached."""
    url = url.strip()
    if url in _FRAMES:
        return _FRAMES[url]

    def work(x):
        with _ydl(x) as ydl:
            return ydl.extract_info(url, download=False, process=False)
    i = _yt(url, work)
    dur = float(i.get("duration") or 0)
    out = {"duration": dur, "frames": []}
    boards = sorted((f for f in i.get("formats") or []
                     if f.get("format_note") == "storyboard" and f.get("fragments")
                     and f.get("rows") and f.get("columns") and f.get("width") and f.get("height")),
                    key=lambda f: f["width"])
    # The smallest sheet whose pictures are still readable, else the biggest there is.
    board = next((f for f in boards if f["width"] >= 120), boards[-1] if boards else None)
    if board and dur > 0:
        out["frames"] = _storyboard_frames(board, dur, n)
    if dur:
        _remember(_FRAMES, url, out, 60)
    return out


def _storyboard_frames(board, dur, n) -> list:
    """Cut ``n`` evenly spread pictures out of a storyboard sheet set.
    Sheets are fetched in parallel; a sheet that fails costs its pictures,
    never the whole strip."""
    import tempfile
    from concurrent.futures import ThreadPoolExecutor
    per_sheet = board["rows"] * board["columns"]
    fragments = board["fragments"]
    w, h = int(board["width"]), int(board["height"])
    # Seconds one small picture stands for.
    step = float(fragments[0].get("duration") or dur / len(fragments)) / per_sheet
    wanted = []
    for k in range(n):
        at = int((k + 0.5) * dur / n / step)
        sheet = min(len(fragments) - 1, at // per_sheet)
        wanted.append((sheet, min(per_sheet - 1, at - sheet * per_sheet)))

    def fetch_sheet(sheet):
        address = str(fragments[sheet].get("url") or "")
        if not address.startswith("https://"):
            return sheet, b""
        try:
            data, _ = _fetch(address, 4_000_000, timeout=8)
            return sheet, data
        except Exception:  # noqa: BLE001
            return sheet, b""

    with ThreadPoolExecutor(6) as pool:
        sheets = dict(pool.map(fetch_sheet, sorted({sheet for sheet, _ in wanted})))
    frames = []
    with tempfile.TemporaryDirectory() as td:
        for k, (sheet, cell) in enumerate(wanted):
            if not sheets.get(sheet):
                continue
            src, dst = Path(td) / f"s{sheet}.img", Path(td) / f"f{k}.jpg"
            if not src.exists():
                src.write_bytes(sheets[sheet])
            x, y = cell % board["columns"] * w, cell // board["columns"] * h
            try:
                run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vf", f"crop={w}:{h}:{x}:{y}",
                     "-frames:v", "1", "-q:v", "6", str(dst)], timeout=20)
                frames.append("data:image/jpeg;base64," + base64.b64encode(dst.read_bytes()).decode())
            except Exception:  # noqa: BLE001 - one picture less on the strip
                pass
    return frames


def save_thumb(job_dir: Path, url: str = "", video: Path = None) -> bool:
    """A small picture for the video list: the link's own thumbnail, or a
    frame from an uploaded file. False when there is none to be had."""
    out = Path(job_dir) / "clips" / "thumb.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        if url:
            found = _PREVIEWS.get(url.strip()) or preview(url)
            if not found.get("thumb"):
                return False
            out.write_bytes(base64.b64decode(found["thumb"].split(",", 1)[1]))
            return True
        if video:
            dur = probe(video).get("duration") or 0
            run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{min(3.0, dur / 3):.2f}", "-i", str(video),
                 "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(out)])
            return out.is_file()
    except Exception:  # noqa: BLE001 - the list works without a picture
        return False
    return False


# --------------------------------------------------------------- downloading

def download_audio(url: str, job_dir: Path, on_progress=None) -> Path:
    """Audio only: a few seconds even for long videos, and all the AI needs
    to pick clips."""
    def hook(d):
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if on_progress and d.get("status") == "downloading" and total:
            on_progress(d.get("downloaded_bytes", 0) / total)

    def work(x):
        with _ydl({"format": "ba[ext=m4a]/ba/worst", "outtmpl": str(job_dir / "audio_src.%(ext)s"),
                   "progress_hooks": [hook], **x}) as ydl:
            ydl.download([url])
    _yt(url, work)
    return _biggest(job_dir, "audio_src")


def download(url: str, job_dir: Path, height=720) -> Path:
    """The whole video. Used for shorter videos, where this is quicker than
    fetching pieces."""
    def work(x):
        with _ydl({"format": _video_format(height), "merge_output_format": "mp4",
                   "outtmpl": str(job_dir / "source.%(ext)s"), **x}) as ydl:
            ydl.download([url])
    _yt(url, work)
    return _biggest(job_dir, "source")


def _hls_playlist(url: str, height: int) -> tuple:
    """The playlist address for this video and the headers it is meant to
    be asked for with, or ("", {}) when it is not an HLS stream. Twitch
    VODs are HLS: one init piece plus thousands of ten-second pieces.
    ffmpeg cannot be asked to seek into that from the outside; it starts
    somewhere else entirely and hands back a file with no picture in it."""
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 20}
    with _ydl(opts) as ydl:
        data = ydl.extract_info(url, download=False) or {}
        choose = ydl.build_format_selector(_video_format(height))
        try:
            picked = list(choose({"formats": data.get("formats") or []}, data))
        except TypeError:            # this call has changed shape between yt-dlp releases
            picked = list(choose(data))
    best = picked[0] if picked else None
    if not best or "m3u8" not in str(best.get("protocol") or ""):
        return "", {}
    # The headers this service wants its playlist asked with: the same ones
    # yt-dlp would have sent.
    headers = {str(k): str(v) for k, v in (best.get("http_headers") or {}).items()}
    return str(best.get("url") or ""), headers


def _http_only(address: str, base: str) -> str:
    """A piece's full address, or "" when ffmpeg must not be sent to it.
    The playlist comes from outside this machine, and ffmpeg opens a file:
    or data: address named in one as readily as a web address."""
    full = urllib.parse.urljoin(base, address)
    # http/https on a normal port, no userinfo, and never a literal
    # private/loopback address or a local name (resolve=False: a
    # lookup per piece is not practical; see safe.py's residual note).
    return full if safe.url_is_public(full, resolve=False) else ""


def _read_playlist(text: str):
    """Every piece in a playlist as (seconds into the video, length,
    address), plus the init piece if the playlist has one. None when this
    is not the kind of playlist the shortcut below understands."""
    if "#EXT-X-BYTERANGE" in text:
        return None                  # pieces addressed by byte ranges: leave this one to yt-dlp
    pieces, init, at = [], "", 0.0
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    n = 0
    while n < len(lines):
        line = lines[n]
        if line.startswith("#EXT-X-MAP:"):
            found = re.search(r'URI="([^"]+)"', line)
            if found:
                init = found.group(1)
        elif line.startswith("#EXTINF:"):
            try:
                length = float(line.split(":", 1)[1].split(",")[0])
            except ValueError:
                return None
            n += 1
            while n < len(lines) and lines[n].startswith("#"):
                n += 1
            if n < len(lines):
                pieces.append((at, length, lines[n]))
                at += length
        n += 1
    return (pieces, init) if pieces else None


def _small_playlist(m3u8: str, start: float, end: float, where: Path, pad: float = 20.0, headers: dict | None = None):
    """A playlist of only the pieces one clip needs, written to disk.
    Returns (file, where it really starts), or (None, 0) when the playlist
    is not one this shortcut understands. A little padding is kept either
    side so the cut and the sound-matching have room to work."""
    if not safe.url_is_public(m3u8):
        return None, 0.0             # not something ffmpeg is sent to
    try:
        asked = urllib.request.Request(m3u8, headers=headers or {})
        # A playlist is a small text file; anything past a few MB is
        # not one, and reading it whole would fill memory instead.
        # Redirect hops are re-checked the same way as the first hop.
        with safe.open_public(asked, timeout=30) as answer:
            raw = answer.read(4_000_001)
        if len(raw) > 4_000_000:
            return None, 0.0
        text = raw.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - no playlist read, no shortcut: yt-dlp takes over
        return None, 0.0
    read = _read_playlist(text)
    if not read:
        return None, 0.0
    pieces, init = read
    base = m3u8.split("?")[0].rsplit("/", 1)[0] + "/"
    low, high = max(0.0, start - pad), end + pad
    keep = [piece for piece in pieces if piece[0] + piece[1] > low and piece[0] < high]
    if not keep:
        return None, 0.0
    init_full = _http_only(init, base) if init else ""
    if init and not init_full:
        return None, 0.0             # an init piece ffmpeg must not open: leave this one to yt-dlp
    out = ["#EXTM3U", "#EXT-X-VERSION:6", f"#EXT-X-TARGETDURATION:{max(int(p[1]) for p in keep) + 1}",
           f"#EXT-X-MEDIA-SEQUENCE:{pieces.index(keep[0])}", "#EXT-X-PLAYLIST-TYPE:VOD"]
    if init_full:
        out.append(f'#EXT-X-MAP:URI="{init_full}"')
    for _, length, address in keep:
        full = _http_only(address, base)
        if not full:
            return None, 0.0         # a piece ffmpeg must not open: leave this one to yt-dlp
        out.append(f"#EXTINF:{length:.3f},")
        out.append(full)
    out.append("#EXT-X-ENDLIST")
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text("\n".join(out) + "\n", encoding="utf-8")
    return where, keep[0][0]


def _fetch_hls_part(m3u8: str, headers: dict, out_dir: Path, stem: str, start: float, end: float, exact: bool):
    """One stretch of an HLS video, by giving ffmpeg a playlist that holds
    only that stretch. The seek is made inside those few pieces, so the
    init piece is never lost."""
    small, began = _small_playlist(m3u8, start, end, out_dir / ("_pieces_" + stem + ".m3u8"), headers=headers)
    if not small:
        return None
    target = out_dir / (stem + ".mp4")
    seek, span = max(0.0, start - began), max(0.2, end - start)
    # data: is left out on purpose: every address in this playlist is http
    # or https, and a local playlist must never be able to point ffmpeg at
    # anything else.
    cmd = ["ffmpeg", "-y", "-v", "error", "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
           "-i", str(small), "-ss", f"{seek:.3f}", "-t", f"{span:.3f}"]
    if exact:
        # A cut at exactly the asked second: the picture has to be made again for that.
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac"]
    else:
        cmd += ["-c", "copy", "-avoid_negative_ts", "make_zero"]
    cmd += ["-f", "mp4", str(target)]
    try:
        run(cmd)
    finally:
        small.unlink(missing_ok=True)
    if not target.is_file() or target.stat().st_size < 4096:
        raise RuntimeError("The video service sent no picture for this part of the video. Try it again, or "
                           "upload the video file and clip that instead.")
    return target


def download_section(url: str, out_dir: Path, stem: str, start: float, end: float, height=720, exact=False) -> Path:
    """Just one stretch of the video. The cut lands on a keyframe, so
    find_offset() pins the true start; with exact=True the cut is made at
    exactly `start` instead (slower), for when there is nothing to match
    against."""
    out_dir.mkdir(parents=True, exist_ok=True)
    # An HLS video, as Twitch VODs are: fetch only the pieces this clip
    # needs. Asking ffmpeg to seek into the whole playlist is what used to
    # come back as a file with no streams in it ("This file has no video track").
    try:
        m3u8, headers = _hls_playlist(url, height)
    except Exception:  # noqa: BLE001 - not HLS, or the service would not say: the usual way may still work
        m3u8, headers = "", {}
    if m3u8:
        piece = _fetch_hls_part(m3u8, headers, out_dir, stem, start, end, exact)
        if piece is not None:
            return piece
    from yt_dlp.utils import download_range_func
    opts = {"format": _video_format(height), "merge_output_format": "mp4", "outtmpl": str(out_dir / (stem + ".%(ext)s")),
            "download_ranges": download_range_func(None, [(max(0.0, start), end)])}
    if exact:
        opts["force_keyframes_at_cuts"] = True

    def work(x):
        with _ydl({**opts, **x}) as ydl:
            ydl.download([url])
    _yt(url, work)
    return _biggest(out_dir, stem)


# --------------------------------------------------------------- sound and pictures from a file

def find_offset(full: np.ndarray, part: np.ndarray, expected: float, search=20.0) -> float:
    """Where in the full audio (seconds) a downloaded piece really begins,
    by matching the sound itself (cross-correlation around the expected
    start). Too short or too quiet to match: the requested time is trusted."""
    rate = 16000
    n = min(len(part), 30 * rate)
    a0 = max(0, int((expected - search) * rate))
    hay = full[a0: int((expected + search) * rate) + n].astype(np.float32)
    needle = part[:n].astype(np.float32)
    if n < rate or len(hay) < n or float(np.abs(needle).mean()) < 20:
        return expected
    size = 1 << (len(hay) + n).bit_length()
    corr = np.fft.irfft(np.fft.rfft(hay, size) * np.conj(np.fft.rfft(needle, size)), size)[: len(hay) - n + 1]
    return (a0 + int(np.argmax(corr))) / rate


def frames(video: Path, n: int = 12) -> list:
    """n small frames spread evenly over a video file, as JPEG bytes (only
    key frames are read, so this is quick)."""
    import tempfile
    dur = max(1.0, probe(video)["duration"])
    with tempfile.TemporaryDirectory() as td:
        run(["ffmpeg", "-y", "-loglevel", "error", "-skip_frame", "nokey", "-i", str(video), "-an",
             "-vf", f"fps={n / dur:.6f}:start_time={dur / n / 2:.3f},scale=-2:240", "-frames:v", str(n), "-q:v", "4",
             str(Path(td) / "f%02d.jpg")], timeout=90)
        return [f.read_bytes() for f in sorted(Path(td).glob("f*.jpg"))]


def probe(path: Path) -> dict:
    """A video file's size (as displayed, rotation applied) and length.
    Files with no picture, no sound, or an unreasonable resolution are
    refused here with a plain reason, before any work is spent on them."""
    out = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    data = json.loads(out)
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video:
        raise RuntimeError("This file has no video track.")
    if not any(s.get("codec_type") == "audio" for s in streams):
        raise RuntimeError("This file has no audio track, so there is nothing to transcribe.")
    w, h = int(video["width"]), int(video["height"])
    if w * h > 3840 * 2160 or w < 16 or h < 16:
        raise RuntimeError("This video's resolution isn't supported (4K is the largest).")
    rotation = str((video.get("side_data_list") or [{}])[0].get("rotation", "0"))
    if rotation.lstrip("-") in ("90", "270"):
        w, h = h, w
    return {"width": w, "height": h, "duration": float(data["format"]["duration"])}


def extract_audio(src: Path, wav: Path):
    """The soundtrack as 16 kHz mono WAV, the shape the speech model eats.
    first_pts=0 pads any gap before the audio starts, so second 0 of the
    wav is second 0 of the file; the length cap means never more audio
    than the longest video allowed, whatever the file claims."""
    cap = str(int(config.MAX_VIDEO_HOURS * 3600) + 60)
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-t", cap,
         "-af", "aresample=async=1:first_pts=0", "-c:a", "pcm_s16le", str(wav)])


def load_audio(wav: Path) -> np.ndarray:
    data, sr = sf.read(str(wav), dtype="int16")
    assert sr == 16000
    return data


LOUDNESS_PIECE = 600       # seconds of audio worked out at a time


def loudness_per_second(audio: np.ndarray) -> np.ndarray:
    """RMS level in dB for each second of audio.

    Worked out ten minutes at a time. All at once, a day-long video needs a
    table of several gigabytes (one float per sample), which most computers
    cannot find room for; this way it needs about 40 MB, whatever the length."""
    seconds = len(audio) // 16000
    if seconds == 0:
        return np.zeros(1, dtype=np.float32)
    out = np.empty(seconds, dtype=np.float32)
    for a in range(0, seconds, LOUDNESS_PIECE):
        b = min(seconds, a + LOUDNESS_PIECE)
        chunk = audio[a * 16000: b * 16000].reshape(b - a, 16000).astype(np.float32) / 32768.0
        out[a:b] = 20 * np.log10(np.sqrt((chunk ** 2).mean(axis=1) + 1e-10))
    return out


def mosaics(video: Path, out_dir: Path, duration: float) -> dict:
    """A storyboard of a video file for its timeline: 5 x 5 frames of
    160 x 90 a picture, one frame every few seconds (only key frames are
    read, so it is quick). Returns its layout."""
    out_dir.mkdir(parents=True, exist_ok=True)
    interval = max(2.0, duration / 400)
    run(["ffmpeg", "-y", "-loglevel", "error", "-skip_frame", "nokey", "-i", str(video), "-an",
         "-vf", f"fps={1 / interval:.6f},scale=160:90:force_original_aspect_ratio=decrease,"
                "pad=160:90:(ow-iw)/2:(oh-ih)/2,tile=5x5",
         "-q:v", "5", "-start_number", "0", str(out_dir / "%d.jpg")], timeout=900)
    return {"n": len(list(out_dir.glob("*.jpg"))), "rows": 5, "cols": 5, "fps": 1 / interval, "w": 160, "h": 90}
