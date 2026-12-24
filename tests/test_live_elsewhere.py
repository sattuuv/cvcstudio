"""Fallback recording: if one platform refuses a live stream, another platform
where the same streamer is live should be picked up instead."""

import os
import sys
import tempfile

# Point the app at scratch storage before importing any of it.
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-else-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import creators, live  # noqa: E402


class Verdicts:
    """Collects outcomes while echoing one PASS/FAIL line per case."""

    def __init__(self):
        self.missed = []

    def expect(self, label, condition):
        print(("PASS " if condition else "FAIL ") + label)
        if not condition:
            self.missed.append(label)


def stub_resolver(url, height=720):
    """YouTube refuses, Twitch answers, everything else is offline."""
    if "youtube" in url:
        raise live.NotLive("refused")
    if "twitch" in url:
        return {"urls": ["x"], "title": "t", "id": "1", "uploader": "s"}
    raise live.NotLive("offline")


def bare_session(job):
    """A Session object with only the job attached; no recording machinery."""
    session = live.Session.__new__(live.Session)
    session.job = job
    return session


def main():
    verdicts = Verdicts()
    live.resolve = stub_resolver
    creators.get = lambda creator_id: {
        "channels": {
            "youtube": "https://www.youtube.com/@s",
            "kick": "https://kick.com/s",
            "twitch": "https://www.twitch.tv/s",
        }
    }

    youtube_live = "https://www.youtube.com/@s/live"
    session = bare_session(
        {"creator": "c", "user": "u", "source": {"url": youtube_live}}
    )
    fallback = session._elsewhere(session.job["source"]["url"], 720)
    verdicts.expect(
        "YouTube refused: the streamer's live Twitch stream is used (Kick is offline)",
        bool(fallback) and fallback[0] == "https://www.twitch.tv/s",
    )
    verdicts.expect(
        "a Twitch stream that fails is never swapped",
        session._elsewhere("https://www.twitch.tv/s", 720) is None,
    )

    # Without a creator attached there is no other channel to try.
    session.job = {"user": "u", "source": {"url": youtube_live}}
    verdicts.expect(
        "a recording without a streamer has nowhere else to go",
        session._elsewhere(youtube_live, 720) is None,
    )

    print(f"\n{len(verdicts.missed)} FAILED" if verdicts.missed else "\nALL PASS")
    return 1 if verdicts.missed else 0


if __name__ == "__main__":
    sys.exit(main())
