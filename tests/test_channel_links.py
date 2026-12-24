"""Saving channel links, and backing off when a recording cannot start.

A saved creator link should point at the channel itself, not at a page
under it such as its videos list, while a link to one actual video stays
untouched. When auto-record fails to start, each retry waits longer than
the last, up to a ceiling, and one person's failures affect nobody else.
"""
import os
import sys

sys.path.insert(0, os.getcwd())
from studio import creators, live  # noqa: E402

failures = []


def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"   {detail}" if detail else ""))
    if not condition:
        failures.append(label)


# Pages belonging to a channel collapse back to the channel address.
channel_pages = [
    ("https://kick.com/gamerfleet/videos", "https://kick.com/gamerfleet"),
    ("kick.com/neyoo_gaming/about", "https://kick.com/neyoo_gaming"),
    ("https://www.twitch.tv/kaicenat/videos?filter=all", "https://www.twitch.tv/kaicenat"),
    ("https://www.youtube.com/@mrbeast/streams", "https://www.youtube.com/@mrbeast"),
    ("https://youtube.com/channel/UC123/videos", "https://www.youtube.com/channel/UC123"),
]
for saved_link, expected in channel_pages:
    cleaned = creators.channel_link(saved_link)
    verify(f"{saved_link} is kept as the channel", cleaned == expected, cleaned)

# Links to a single video are not channel links, so they pass through.
single_videos = (
    "https://kick.com/n3on/videos/01a1d7b7-7940-7ddb-b7d5-7777afcd7b1b",
    "https://www.twitch.tv/videos/12345678",
    "https://www.youtube.com/watch?v=abc",
)
for video_link in single_videos:
    verify(
        f"{video_link} (a video, not a channel) is left alone",
        creators.channel_link(video_link) == video_link,
    )

verify(
    "a page of a YouTube channel still records its live stream",
    live.normalize("https://www.youtube.com/@mrbeast/streams")
    == "https://www.youtube.com/@mrbeast/live",
)

# Back-off: no wait at first, then roughly ten minutes, then twenty.
verify("a channel that never failed may be tried", live._start_wait("u1", "k") == 0)
live._start_failed("u1", "k")
first_wait = live._start_wait("u1", "k")
live._start_failed("u1", "k")
second_wait = live._start_wait("u1", "k")
verify("after a failed start, auto-record waits about 10 minutes", 590 < first_wait <= 600, str(first_wait))
verify("and longer after each failure in a row", 1190 < second_wait <= 1200, str(second_wait))
verify("one person's failures don't hold back another", live._start_wait("u2", "k") == 0)

for _attempt in range(20):
    live._start_failed("u1", "k")
verify("the wait never goes past 6 hours", live._start_wait("u1", "k") <= 6 * 3600)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
