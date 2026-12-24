"""Downloader errors shown to people must read like plain sentences.

Raw yt-dlp wording (report-this-on-GitHub tails, ERROR prefixes, local file
paths) is cleaned up before it can reach the interface. Everything here is
local; no network is involved.
"""

import os
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-errors-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

import yt_dlp  # noqa: E402

from studio import live, media, safe  # noqa: E402

# A realistic raw message, kept verbatim because cleaning it is the point.
RAW_NO_FORMATS = (
    "ERROR: [youtube] abcDEF12345: No video formats found!; please report this issue on  "
    "https://github.com/yt-dlp/yt-dlp/issues?q= , filling out the appropriate issue template. "
    "Confirm you are on the latest version using  yt-dlp -U"
)


class Verdicts:
    def __init__(self):
        self.missed = []

    def expect(self, label, condition, detail=""):
        print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
        if not condition:
            self.missed.append(label)


class RefusingDownloader:
    """Stand-in for yt_dlp.YoutubeDL that always raises the raw message."""

    def __init__(self, options):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def extract_info(self, url, download=False):
        raise yt_dlp.utils.DownloadError(RAW_NO_FORMATS)


def main():
    verdicts = Verdicts()

    cleaned = safe.friendly(RAW_NO_FORMATS)
    verdicts.expect("no formats becomes a plain sentence", cleaned == safe.NO_FORMATS, cleaned)
    verdicts.expect(
        "...without github or yt-dlp in it",
        "github" not in cleaned.lower() and "yt-dlp" not in cleaned.lower(),
        cleaned,
    )

    other = safe.friendly(
        "ERROR: [twitch:stream] somebody: The channel is not currently live; please report this "
        "issue on  https://github.com/yt-dlp/yt-dlp/issues?q= , filling out the template"
    )
    verdicts.expect(
        "other yt-dlp errors lose the 'please report' tail and the ERROR prefix",
        other == "The channel is not currently live",
        other,
    )
    verdicts.expect(
        "ordinary errors are left alone",
        safe.friendly(RuntimeError("Disk full")) == "Disk full",
    )
    verdicts.expect(
        "file paths are still hidden",
        "[file]" in safe.friendly("ffmpeg failed: /data/users/1/a.mp4 broken"),
    )

    # The same raw failure arriving through live-stream lookup.
    yt_dlp.YoutubeDL = RefusingDownloader
    try:
        live.resolve("https://www.youtube.com/@someone/live")
        verdicts.expect("a live stream with no formats is refused", False)
    except live.NotLive as refusal:
        verdicts.expect(
            "a live stream with no formats gives the plain sentence",
            str(refusal) == safe.NO_FORMATS,
            str(refusal),
        )
    verdicts.expect("...and does not pause YouTube for everyone", not media.youtube_paused())

    return 1 if verdicts.missed else 0


if __name__ == "__main__":
    sys.exit(main())
