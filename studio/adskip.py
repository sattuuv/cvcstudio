"""Twitch ad breaks, left out of recordings.

Twitch stitches its ads into the stream itself and labels them in the
HLS playlist it hands out: an ad piece's title says "Amazon", or an
#EXT-X-DATERANGE of class "twitch-stitched-ad" covers the piece's
#EXT-X-PROGRAM-DATE-TIME. ffmpeg therefore reads Twitch through this
small relay on 127.0.0.1, which fetches the playlist, drops the ad
pieces, and renumbers what is left as if the ads were never there. The
first piece after a break opens a new stretch (#EXT-X-DISCONTINUITY,
plus its fMP4 setup piece when it has one), so the recording simply
waits through the break and carries on: no ad in the buffer, the
transcript or a clip. This is segment filtering, the same approach
streamlink's Twitch plugin uses -- it never asks Twitch for a different
stream, needs no account, and costs nothing.

The relay runs next to whichever ffmpeg records (the app here, the
recorder service on a server): call ensure() before starting one, or
pass the command through prepare(). Only Twitch's own video hosts are
relayed; anything else is read directly, untouched. If the relay cannot
run, prepare() hands ffmpeg the original Twitch address -- ads and all,
exactly as before this module existed.
"""
import collections
import datetime as dt
import os

from . import envcompat as _envcompat  # noqa: F401  (mirrors old PEAKCUT_* names; must run before PORT is read)
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import safe

PORT = int(os.environ.get("CLIPVAULT_STUDIO_ADSKIP_PORT") or 8791)
HOSTS = (".ttvnw.net", ".live-video.net", ".twitch.tv")
KEEP = 24                     # pieces kept per stream (Twitch lists about 6 at a time)
WAIT_FIRST = 150              # seconds a first request waits for the stream after an opening ad (most are 30-90 s)
_SEEN_MAX = 400               # piece addresses remembered per stream, so repeats keep their number
_FORGET_AFTER = 900           # seconds before a stream nobody reads is dropped from memory

_lock = threading.Lock()
_streams: dict = {}           # upstream playlist address -> what has been seen of it
_server = None
skipped = collections.Counter()      # upstream address -> seconds of ads left out (for the logs)


def is_twitch(u: str) -> bool:
    """True only for an https playlist on one of Twitch's video hosts --
    the relay must never become a general-purpose proxy."""
    parsed = urllib.parse.urlsplit(u)
    host = (parsed.hostname or "").lower()
    return (parsed.scheme == "https" and ".m3u8" in parsed.path
            and any(host.endswith(h) for h in HOSTS)
            and safe.url_is_public(u, hosts=[h.lstrip(".") for h in HOSTS],
                                   schemes=("https",)))


def url(u: str) -> str:
    """The address ffmpeg should read: through the relay for a Twitch
    stream, exactly as given for anything else."""
    if not is_twitch(u):
        return u
    return f"http://127.0.0.1:{PORT}/hls.m3u8?u={urllib.parse.quote(u, safe='')}"


def _attrs(line: str) -> dict:
    """An HLS tag's attribute list as a dict, quotes removed. Values may
    themselves contain commas and colons when quoted (dates do)."""
    body = line.split(":", 1)[1] if ":" in line else ""
    return {key: value.strip('"')
            for key, value in re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', body)}


def _when(text):
    """An ISO-8601 timestamp as epoch seconds, or None when unreadable."""
    try:
        return dt.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def _ad_range(attrs: dict):
    """(start, end) epoch seconds for a stitched-ad date range, else None.

    A range may state its length (DURATION, or PLANNED-DURATION while it
    is still running) or its end (END-DATE); either is honoured. A range
    with neither still covers half a second, enough to catch the piece
    that starts inside it.
    """
    if attrs.get("CLASS") != "twitch-stitched-ad" and not attrs.get("ID", "").startswith("stitched-ad"):
        return None
    start = _when(attrs.get("START-DATE"))
    if start is None:
        return None
    end = _when(attrs.get("END-DATE"))
    if end is None or end <= start:
        try:
            length = float(attrs.get("DURATION") or attrs.get("PLANNED-DURATION") or 0)
        except ValueError:
            length = 0.0
        end = start + max(length, 0.5)
    return start, end


def _piece_ok(address: str) -> bool:
    """A playlist piece ffmpeg may open: https on a Twitch video host,
    normal port, no userinfo. Anything else in a playlist -- file:,
    loopback, another site -- is dropped, never handed on."""
    return safe.url_is_public(address, hosts=[h.lstrip(".") for h in HOSTS],
                              schemes=("https",))


def _map_line(line: str, base: str) -> str:
    """An #EXT-X-MAP setup piece, made absolute. BYTERANGE is kept: it
    says which slice of the file is the setup piece, and dropping it
    would hand ffmpeg the wrong bytes."""
    attrs = _attrs(line)
    if not attrs.get("URI"):
        return ""
    address = urllib.parse.urljoin(base, attrs["URI"])
    if not _piece_ok(address):
        return ""
    out = f'#EXT-X-MAP:URI="{address}"'
    if attrs.get("BYTERANGE"):
        out += f',BYTERANGE="{attrs["BYTERANGE"]}"'
    return out


def parse(text: str, base: str = "") -> tuple:
    """(target duration, ended, [segments]) from a media playlist.

    Each segment is {uri, dur, title, pdt, init, lines, ad}: its absolute
    address, length in seconds, the title Twitch gave it, when it plays
    (epoch seconds or None), the fMP4 setup line in force for it, the
    tag lines that belong to it (discontinuities removed -- relay()
    re-decides those), and whether it is an ad piece.
    """
    ad_ranges, segments, pending = [], [], []
    target, ended, init = 2, False, ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-DATERANGE"):
            span = _ad_range(_attrs(line))
            if span:
                ad_ranges.append(span)
        elif line.startswith("#EXT-X-TARGETDURATION:"):
            try:
                target = int(float(line.split(":", 1)[1]))
            except ValueError:
                pass
        elif line.startswith("#EXT-X-ENDLIST"):
            ended = True
        elif line.startswith("#EXT-X-MAP"):
            init = _map_line(line, base)
        elif line.startswith(("#EXTINF", "#EXT-X-PROGRAM-DATE-TIME", "#EXT-X-DISCONTINUITY")):
            pending.append(line)
        elif not line.startswith("#"):
            info = next((x for x in pending if x.startswith("#EXTINF")), "#EXTINF:2.0,")
            try:
                dur = float(info.split(":", 1)[1].split(",")[0])
            except (ValueError, IndexError):
                dur = 2.0
            segments.append({
                "uri": urllib.parse.urljoin(base, line),
                "dur": dur,
                "title": info.split(",", 1)[1] if "," in info else "",
                "pdt": next((_when(x.split(":", 1)[1]) for x in pending
                             if x.startswith("#EXT-X-PROGRAM-DATE-TIME")), None),
                "init": init,
                "lines": [x for x in pending if not x.startswith("#EXT-X-DISCONTINUITY")],
            })
            pending = []
    for seg in segments:
        seg["ad"] = ("amazon" in seg["title"].lower()
                     or (seg["pdt"] is not None
                         and any(begin <= seg["pdt"] < finish for begin, finish in ad_ranges)))
    return target, ended, segments


def relay(upstream: str, text: str) -> str:
    """The playlist with its ad pieces removed.

    Kept pieces are numbered in a row of their own and remembered across
    polls, so ffmpeg never sees a gap or a renumbering; a piece already
    handed on keeps its number. The first piece after an ad break starts
    a new stretch. Only the last KEEP pieces are offered, which is far
    more than one playlist ever lists.
    """
    target, ended, segments = parse(text, upstream)
    now = time.time()
    with _lock:
        stream = _streams.setdefault(upstream, {
            "next": 0,
            "kept": collections.deque(maxlen=KEEP),
            "seen": collections.OrderedDict(),
            "gap": False,
            "t": 0.0,
        })
        stream["t"] = now
        for seg in segments:
            if not _piece_ok(seg["uri"]):
                continue            # never hand ffmpeg a non-Twitch piece
            if seg["uri"] in stream["seen"]:
                continue
            stream["seen"][seg["uri"]] = True
            while len(stream["seen"]) > _SEEN_MAX:
                stream["seen"].popitem(last=False)
            if seg["ad"]:
                stream["gap"] = True
                skipped[upstream] += seg["dur"]
                continue
            stream["kept"].append((stream["next"], seg, stream["gap"]))
            stream["next"] += 1
            stream["gap"] = False
        kept = list(stream["kept"])
        for stale in [key for key, value in _streams.items() if now - value["t"] > _FORGET_AFTER]:
            _streams.pop(stale, None)

    lines = ["#EXTM3U", "#EXT-X-VERSION:6", f"#EXT-X-TARGETDURATION:{max(target, 1)}",
             f"#EXT-X-MEDIA-SEQUENCE:{kept[0][0] if kept else 0}"]
    shown_init = None
    for _number, seg, gap in kept:
        if gap:
            lines.append("#EXT-X-DISCONTINUITY")
        # Each stretch says how to read its pieces (fMP4); the ad's own
        # setup piece never reaches here because ad pieces are not kept.
        if seg.get("init") and (gap or seg["init"] != shown_init):
            lines.append(seg["init"])
            shown_init = seg["init"]
        lines.extend(seg["lines"])
        lines.append(seg["uri"])
    if ended:
        lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


def _fetch(u: str) -> str:
    """One upstream playlist. Redirects are followed by hand and each
    hop must still be a Twitch playlist address -- following them
    blindly would let an allowed host bounce this relay (which listens
    on loopback for ffmpeg) onto the local network. The answer is
    capped and deadline-bound: a playlist is small text."""
    import httpx
    deadline = time.monotonic() + 10
    address = u
    for _hop in range(4):
        if not is_twitch(address):
            raise ValueError("upstream is not a Twitch playlist")
        with httpx.stream("GET", address, timeout=max(0.1, deadline - time.monotonic()),
                          headers={"User-Agent": "Mozilla/5.0"}) as reply:
            if reply.status_code in (301, 302, 303, 307, 308):
                address = urllib.parse.urljoin(address, reply.headers.get("location") or "")
                continue
            reply.raise_for_status()
            return safe.read_capped(reply, 1_000_000, deadline).decode("utf-8", "replace")
    raise ValueError("too many redirects")


class _Handler(BaseHTTPRequestHandler):
    """Two routes only: /ping (is this relay ours?) and /hls.m3u8?u=...
    for a Twitch playlist. Everything else is a 404."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/ping"):
            return self._send(200, "clipvault-studio-adskip")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        upstream = (query.get("u") or [""])[0]
        if not self.path.startswith("/hls.m3u8") or not is_twitch(upstream):
            return self._send(404, "")
        deadline = time.time() + WAIT_FIRST
        while True:
            try:
                body = relay(upstream, _fetch(upstream))
            except Exception:  # noqa: BLE001 - ffmpeg asks again on its own schedule
                return self._send(502, "")
            # A stream that opens with an ad has nothing to hand on yet:
            # wait for the stream itself rather than give ffmpeg an empty
            # list, which it would take as the end of the recording.
            if "#EXTINF" in body or "#EXT-X-ENDLIST" in body or time.time() > deadline:
                return self._send(200, body, "application/vnd.apple.mpegurl")
            time.sleep(1)

    def _send(self, code, body, ctype="text/plain"):
        data = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass      # ffmpeg hung up mid-answer; the next poll starts fresh


def prepare(cmd: list) -> list:
    """An ffmpeg command, ready to run here.

    If it reads through the relay, the relay is started first; if the
    relay cannot run, the command is rewritten to read Twitch directly
    again (ads and all) rather than fail the recording. Commands that
    never touch Twitch are returned unchanged.
    """
    mark = f"http://127.0.0.1:{PORT}/hls.m3u8?u="
    if not any(str(part).startswith(mark) for part in cmd) or ensure():
        return cmd
    return [urllib.parse.unquote(str(part)[len(mark):]) if str(part).startswith(mark) else part
            for part in cmd]


def ensure() -> bool:
    """Start the relay in this process unless it is already running here
    or beside us (the recorder service). True when it is there to read."""
    global _server
    if _server:
        return True
    with _lock:
        if _server:
            return True
        try:
            server = ThreadingHTTPServer(("127.0.0.1", PORT), _Handler)
        except OSError:
            # The port is taken: fine only if it is another copy of this relay.
            try:
                import httpx
                return httpx.get(f"http://127.0.0.1:{PORT}/ping", timeout=3).text == "clipvault-studio-adskip"
            except Exception:  # noqa: BLE001
                return False
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True, name="adskip").start()
        _server = server
    return True
