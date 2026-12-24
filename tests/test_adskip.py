"""Keeping Twitch ads out of recordings: segments marked as ads, whether by their title or by an ad
date range, never reach ffmpeg; the surviving segments are renumbered without gaps and a fresh
stretch is flagged after an ad. Other sites pass through untouched, and if the relay cannot run the
recording reads Twitch directly instead."""
import sys

sys.path.insert(0, ".")
from studio import adskip  # noqa: E402

problems = []


def verify(label, condition, extra=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {extra}" if extra and not condition else ""))
    if not condition:
        problems.append(label)


UPSTREAM = "https://video-weaver.fra05.hls.ttvnw.net/v1/playlist/abc.m3u8"


def playlist(sequence, segments, header_extra=""):
    """Build a small HLS playlist from (name, title, second-of-minute) segment tuples."""
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:6",
             f"#EXT-X-MEDIA-SEQUENCE:{sequence}", header_extra]
    for name, title, second in segments:
        lines.append(f"#EXT-X-PROGRAM-DATE-TIME:2026-11-23T20:00:{second:02d}.000Z")
        lines.append(f"#EXTINF:2.000,{title}")
        lines.append(f"https://x.hls.ttvnw.net/v1/segment/{name}.ts")
    return "\n".join(line for line in lines if line) + "\n"


verify("only Twitch streams go through the relay",
       adskip.url(UPSTREAM).startswith("http://127.0.0.1:")
       and adskip.url("https://kick.com/x.m3u8") == "https://kick.com/x.m3u8")

# Ads recognised by segment title.
filtered = adskip.relay(UPSTREAM, playlist(100, [("a", "live", 0), ("b", "live", 2),
                                                 ("ad1", "Amazon|123", 4), ("ad2", "Amazon|124", 6)]))
verify("ad pieces (by title) are left out",
       "ad1" not in filtered and "ad2" not in filtered and "/a.ts" in filtered and "/b.ts" in filtered,
       filtered)

filtered = adskip.relay(UPSTREAM, playlist(102, [("ad1", "Amazon|123", 4), ("ad2", "Amazon|124", 6),
                                                 ("c", "live", 8), ("d", "live", 10)]))
segment_urls = [line for line in filtered.splitlines() if line.startswith("https://")]
verify("pieces are numbered with no gap",
       "#EXT-X-MEDIA-SEQUENCE:0" in filtered
       and segment_urls[-2:] == ["https://x.hls.ttvnw.net/v1/segment/c.ts",
                                 "https://x.hls.ttvnw.net/v1/segment/d.ts"],
       filtered)
lines = filtered.splitlines()
verify("a new stretch starts after an ad",
       lines[lines.index("https://x.hls.ttvnw.net/v1/segment/c.ts") - 3] == "#EXT-X-DISCONTINUITY",
       filtered)
verify("the seconds of ads skipped are counted", adskip.skipped[UPSTREAM] == 4.0,
       str(adskip.skipped[UPSTREAM]))

again = adskip.relay(UPSTREAM, playlist(104, [("c", "live", 8), ("d", "live", 10), ("e", "live", 12)]))
verify("a piece already handed on keeps its number", again.count("/c.ts") == 1 and "/e.ts" in again)

# Ads recognised by a stitched-ad date range instead.
second_stream = UPSTREAM.replace("abc", "def")
ad_range = ('#EXT-X-DATERANGE:ID="stitched-ad-1",CLASS="twitch-stitched-ad",'
            'START-DATE="2026-11-23T20:00:04.000Z",DURATION=4.0')
filtered = adskip.relay(second_stream,
                        playlist(1, [("p", "live", 2), ("q", "live", 4),
                                     ("r", "live", 6), ("s", "live", 8)], ad_range))
verify("ad pieces (by date range) are left out",
       "/q.ts" not in filtered and "/r.ts" not in filtered
       and "/p.ts" in filtered and "/s.ts" in filtered,
       filtered)

# With the relay unavailable, ffmpeg is pointed straight at Twitch.
recording_command = ["ffmpeg", "-i", adskip.url(UPSTREAM), "-c", "copy", "x.ts"]
adskip.ensure = lambda: False
verify("without the relay, ffmpeg reads Twitch directly", adskip.prepare(recording_command)[2] == UPSTREAM)
verify("a command without Twitch is left as it is",
       adskip.prepare(["ffmpeg", "-i", "a.mp4"]) == ["ffmpeg", "-i", "a.mp4"])

# Newer fMP4 streams carry an initialisation segment per stretch (#EXT-X-MAP). Dropping the opening
# ad must keep the stream's own initialisation segment, or ffmpeg cannot decode anything at all.
fmp4_playlist = """#EXTM3U
#EXT-X-VERSION:6
#EXT-X-TARGETDURATION:5
#EXT-X-DATERANGE:ID="stitched-ad-1",CLASS="twitch-stitched-ad",START-DATE="2026-11-24T20:41:42.000Z",DURATION=4.0
#EXT-X-MAP:URI="https://cdn/ad-init.mp4"
#EXT-X-PROGRAM-DATE-TIME:2026-11-24T20:41:42.000Z
#EXTINF:2.000,Amazon|1
https://cdn/ad1.mp4
#EXT-X-PROGRAM-DATE-TIME:2026-11-24T20:41:44.000Z
#EXTINF:2.000,Amazon|1
https://cdn/ad2.mp4
#EXT-X-DISCONTINUITY
#EXT-X-MAP:URI="https://cdn/live-init.mp4"
#EXT-X-PROGRAM-DATE-TIME:2026-11-24T20:41:46.000Z
#EXTINF:2.000,live
https://cdn/live1.mp4
#EXT-X-PROGRAM-DATE-TIME:2026-11-24T20:41:48.000Z
#EXTINF:2.000,live
https://cdn/live2.mp4
"""
filtered = adskip.relay("https://usher/fmp4.m3u8", fmp4_playlist)
verify("fMP4: the ad and its setup piece are left out",
       "ad1" not in filtered and "ad-init" not in filtered, filtered)
verify("...the stream's own setup piece comes before its first piece",
       filtered.index("live-init.mp4") < filtered.index("live1.mp4"), filtered)
verify("...once per stretch, not before every piece", filtered.count("live-init.mp4") == 1, filtered)
verify("...and the list says a version that allows it", "#EXT-X-VERSION:6" in filtered, filtered)

print("\nALL PASS" if not problems else f"\n{len(problems)} FAILED: {problems}")
sys.exit(1 if problems else 0)
