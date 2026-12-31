"""Cutting one clip out of a long HLS playlist without handing ffmpeg the whole thing.

A Twitch-style playlist is faked locally: an init segment followed by thirty
ten-second segments. The checks cover reading that playlist, building the
small playlist a clip actually needs, refusing segment addresses that point
at local files, and falling back to the plain yt-dlp range download whenever
the shortcut cannot be used. Nothing here touches the network.
"""
import os
import sys
import tempfile
from pathlib import Path
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-hls-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import media
problems = []

def verify(label, condition, detail=""):
    status = "PASS " if condition else "FAIL "
    suffix = f"  {detail}" if detail and not condition else ""
    print(status + label + suffix)
    if not condition:
        problems.append(label)


SEGMENT_COUNT = 30
PLAYLIST_TEXT = '\n'.join(["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-TARGETDURATION:10",
    "#EXT-X-PLAYLIST-TYPE:EVENT", "#EXT-X-MEDIA-SEQUENCE:0",
    '#EXT-X-MAP:URI="init-0.mp4"'] + [playlist_line for index in range(
    SEGMENT_COUNT) for playlist_line in ("#EXTINF:10.000,",
    f'{index}.mp4')] + ["#EXT-X-ENDLIST"]) + '\n'
MANIFEST_URL = "https://cdn.example/abcdef_720p60/index-muted-ABC123.m3u8"
REQUEST_HEADERS = {"User-Agent": "TwitchClient/1.0", "Referer": "https://www.twitch.tv/"}
parsed = media._read_playlist(PLAYLIST_TEXT)

# Reading a Twitch-shaped playlist: segments, init segment, start times.
verify("every piece is read", parsed is not None and len(parsed[0]) == SEGMENT_COUNT, str(parsed and
    len(parsed[0])))
verify("the init piece is found", parsed is not None and parsed[1] == "init-0.mp4", str(parsed and
    parsed[1]))
verify("pieces know where they start", parsed is not None and parsed[0][0][0] == 0.0 and
    (parsed[0][7][0] == 70.0), str(parsed and parsed[0][7][0]))
verify("a playlist of byte ranges is left alone",
    media._read_playlist('#EXTM3U\n#EXT-X-BYTERANGE:100@0\n0.ts\n') is None)
verify("a playlist with nothing in it is left alone",
    media._read_playlist('#EXTM3U\n#EXT-X-ENDLIST\n') is None)

class StubYdlInfo:

    def __init__(self, opts=None):
        self.opts = opts or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        verify("the lookup downloads nothing", download is False)
        return {"formats": [{"protocol": "m3u8_native", "url": MANIFEST_URL,
            "http_headers": dict(REQUEST_HEADERS)}]}

    def build_format_selector(self, spec):
        return lambda formats, data=None: formats["formats"] if isinstance(formats,
            dict) else formats


saved_ydl = media._yt
media._ydl = StubYdlInfo
try:
    playlist_url, headers = media._hls_playlist("https://www.twitch.tv/videos/1", 720)
finally:
    media._ydl = saved_ydl

# The yt-dlp lookup that finds the playlist address and its headers.
verify("the lookup finds the playlist", playlist_url == MANIFEST_URL, playlist_url)
verify("and keeps the headers the service wants", headers == REQUEST_HEADERS, str(headers))

class StubAnswer:

    def __init__(self, text):
        self._bytes = text.encode("utf-8")

    def read(self, amount=-1):
        return self._bytes if amount is None or amount < 0 else self._bytes[:amount]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


requests_seen = []
saved_urlopen = media.safe.open_public

def stub_urlopen(request, timeout=None, **_kw):
    requests_seen.append((getattr(request, "full_url", str(request)), dict(request.header_items())))
    return StubAnswer(PLAYLIST_TEXT)


# Playlists are fetched through the SSRF guard now; stub that seam.
media.safe.open_public = stub_urlopen
try:
    small_path = Path(tempfile.mkdtemp(prefix="pc-hls-small-")) / "_pieces_clip01.m3u8"
    small_playlist, window_start = media._small_playlist(MANIFEST_URL, 131.0, 151.0, small_path,
        headers=headers)
    # Building the small playlist: only the segments around the clip, with
    # absolute addresses and the original segment numbering.
    verify("the playlist is asked for once", [a[0] for a in requests_seen] == [MANIFEST_URL],
        str(requests_seen))
    verify("and asked for with the headers the service wants", requests_seen and
        requests_seen[0][1].get("User-agent") == REQUEST_HEADERS["User-Agent"],
        str(requests_seen[:1]))
    verify("a playlist is written", small_playlist is not None and Path(small_playlist).is_file())
    text = Path(small_playlist).read_text(encoding="utf-8") if small_playlist else ""
    verify("only the pieces the clip needs", text.count("#EXTINF:") == 7,
        str(text.count("#EXTINF:")))
    verify("it begins where the app is told it begins", window_start == 110.0, str(window_start))
    verify("the init piece is kept and made a full address",
        '#EXT-X-MAP:URI="https://cdn.example/abcdef_720p60/init-0.mp4"' in text, text[:400])
    verify("piece addresses are made full", "https://cdn.example/abcdef_720p60/11.mp4" in text,
        text[:600])
    verify("the piece numbers carry on from the original", "#EXT-X-MEDIA-SEQUENCE:11" in text,
        text[:400])
    verify("it ends, so ffmpeg stops asking", text.rstrip().endswith("#EXT-X-ENDLIST"))
    tail_playlist, tail_start = media._small_playlist(MANIFEST_URL, 295.0, 320.0, small_path)
    tail_text = Path(tail_playlist).read_text(encoding="utf-8") if tail_playlist else ""
    verify("a clip at the end stops at the end", tail_playlist is not None and
        "30.mp4" not in tail_text, tail_text[-300:])
    media.safe.open_public = lambda request, timeout=None, **_kw: StubAnswer(
        '#EXTM3U\n#EXTINF:10.000,\nfile:///etc/passwd\n#EXT-X-ENDLIST\n')
    # Playlist contents come from outside, so segment addresses that are
    # not plain web addresses must be refused before ffmpeg sees them.
    verify("a piece pointing at a local file is refused", media._small_playlist(MANIFEST_URL, 0.0,
        5.0, small_path) == (None, 0.0))
    media.safe.open_public = lambda request, timeout=None, **_kw: StubAnswer(
        '#EXTM3U\n#EXT-X-MAP:URI="file:///etc/passwd"\n#EXTINF:10.000,\n0.mp4\n#EXT-X-ENDLIST\n')
    verify("an init piece pointing at a local file is refused", media._small_playlist(MANIFEST_URL,
        0.0, 5.0, small_path) == (None, 0.0))
    media.safe.open_public = lambda request, timeout=None, **_kw: StubAnswer(
        '#EXTM3U\n#EXTINF:10.000,\ndata:text/plain,hello\n#EXT-X-ENDLIST\n')
    verify("a piece that is not a web address is refused", media._small_playlist(MANIFEST_URL, 0.0,
        5.0, small_path) == (None, 0.0))
    verify("a playlist that is not a web address is refused",
        media._small_playlist("file:///tmp/x.m3u8", 0.0, 5.0, small_path) == (None, 0.0))
finally:
    media.safe.open_public = saved_urlopen
saved_hls_lookup, saved_part_fetch = (media._hls_playlist, media._fetch_hls_part)
ydl_calls = []

class StubYdl:

    def __init__(self, opts=None):
        ydl_calls.append(opts or {})

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def download(self, urls):
        ydl_calls.append({"downloaded": list(urls)})


output_dir = Path(tempfile.mkdtemp(prefix="pc-hls-out-"))
try:
    ydl_calls.clear()
    media._hls_playlist = lambda url, height: (MANIFEST_URL, REQUEST_HEADERS)
    media._fetch_hls_part = lambda m3u8, headers, d, stem, a, b, exact: output_dir / "clip01.mp4"
    (output_dir / "clip01.mp4").write_bytes(b'x' * 8192)
    media._ydl = StubYdl
    result_path = media.download_section("https://www.twitch.tv/videos/1", output_dir, "clip01",
        10.0, 20.0)
    # Choosing the path: shortcut for HLS, plain range download otherwise,
    # and a service that will not describe itself must not break anything.
    verify("an HLS video uses the shortcut", Path(result_path).name == "clip01.mp4")
    verify("yt-dlp is not asked for a range download", ydl_calls == [], str(ydl_calls))
    ydl_calls.clear()
    media._fetch_hls_part = lambda *a, **k: None
    try:
        media.download_section("https://www.twitch.tv/videos/1", output_dir, "clip02", 10.0, 20.0)
        verify("an unusual playlist falls back to yt-dlp", False, "no error raised")
    except RuntimeError:
        verify("an unusual playlist falls back to yt-dlp",
            any(("download_ranges" in call_record for call_record in ydl_calls if isinstance(
            call_record, dict))))
    ydl_calls.clear()
    media._hls_playlist = lambda url, height: ("", {})
    try:
        media.download_section("https://www.youtube.com/watch?v=x", output_dir, "clip03", 10.0,
            20.0)
    except RuntimeError:
        pass
    verify("a video that is not HLS is left to yt-dlp",
        any(("download_ranges" in call_record for call_record in ydl_calls if isinstance(
        call_record, dict))))
    ydl_calls.clear()

    def refuse_lookup(url, height):
        raise ValueError("not today")
    media._hls_playlist = refuse_lookup
    try:
        media.download_section("https://www.twitch.tv/videos/1", output_dir, "clip04", 10.0, 20.0)
    except RuntimeError:
        pass
    verify("a service that will not say is handled",
        any(("download_ranges" in call_record for call_record in ydl_calls if isinstance(
        call_record, dict))))
finally:
    media._hls_playlist, media._fetch_hls_part, media._ydl = (saved_hls_lookup, saved_part_fetch,
        saved_ydl)
print("ALL PASSED" if not problems else f'{len(problems)} failed')
sys.exit(1 if problems else 0)
