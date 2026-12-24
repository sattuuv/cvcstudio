"""Fallback routes when YouTube turns this server away.

The request is retried posing as a different YouTube app, then via the
configured alternate addresses. A link is only rejected once every route
has been refused, and that pause lasts just a few minutes."""
import os
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-ytroutes-")
os.environ.update(DATABASE_URL="")
sys.path.insert(0, ".")
from studio import config, media  # noqa: E402

failures = []


def verify(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


LINK = "https://www.youtube.com/watch?v=abc"
BOT_WALL = RuntimeError("ERROR: [youtube] abc: Sign in to confirm you're not a bot")
ALT_ADDRESS = "http://10.0.0.4:8888"


def fresh_state(proxies=()):
    config.YT_PROXIES = list(proxies)
    media._ROUTE_REFUSED.clear()
    media._ROUTE_LAST = ""
    media._yt_refused_until = 0.0


def fake_youtube(refused_routes):
    """Stand-in endpoint: named routes raise the bot-wall error.

    Returns the callable plus a log of (route name, proxy) attempts.
    """
    attempts = []

    def attempt(options):
        route = ("via" if options.get("proxy") else "") + (
            "apps" if options.get("extractor_args") else "plain"
        )
        attempts.append((route, options.get("proxy")))
        if route in refused_routes:
            raise BOT_WALL
        return route

    return attempt, attempts


fresh_state()
attempt, attempts = fake_youtube(set())
verify(
    "YouTube answering: asked straight away, nothing else",
    (media._yt(LINK, attempt), attempts),
    ("plain", [("plain", None)]),
)

fresh_state()
attempt, attempts = fake_youtube({"plain"})
verify(
    "refused straight: asked again as another YouTube app, which works",
    media._yt(LINK, attempt),
    "apps",
)
attempt, attempts = fake_youtube({"plain"})
verify(
    "the way that worked is tried first next time (the refused one is skipped for a while)",
    (media._yt(LINK, attempt), [route for route, _proxy in attempts]),
    ("apps", ["apps"]),
)

fresh_state([ALT_ADDRESS])
attempt, attempts = fake_youtube({"plain", "apps"})
verify(
    "both refused here: through our other address",
    (media._yt(LINK, attempt), attempts[-1]),
    ("viaplain", ("viaplain", ALT_ADDRESS)),
)


def video_data_refused(options):
    # Seen 21 Nov: page loads, but the video bytes are refused locally.
    if options.get("proxy"):
        return "via"
    raise RuntimeError("ERROR: unable to download video data: HTTP Error 403: Forbidden")


fresh_state([ALT_ADDRESS])
verify(
    "the video itself refused (403) here: through our other address",
    media._yt(LINK, video_data_refused),
    "via",
)


def section_fetch_refused(options):
    # Same refusal surfaced through ffmpeg when fetching one stretch.
    if options.get("proxy"):
        return "via"
    raise RuntimeError("ERROR: ffmpeg exited with code 8")


fresh_state([ALT_ADDRESS])
verify("...also when only a stretch of the video is fetched", media._yt(LINK, section_fetch_refused), "via")
verify(
    "...and that counts as YouTube refusing, for the one-click download offer",
    media.note_refusal(LINK, "unable to download video data: HTTP Error 403: Forbidden"),
)


def everything_down(options):
    if options.get("proxy"):
        raise RuntimeError("Unable to connect to proxy")
    raise BOT_WALL


fresh_state([ALT_ADDRESS])
try:
    media._yt(LINK, everything_down)
    outcome = "answered"
except media.YouTubeBlocked as exc:
    outcome = str(exc)
verify(
    "every way refused (or the other address down): a clear message, not a raw error",
    outcome,
    media.YT_BLOCKED,
)
verify("then YouTube links are turned away at once for a few minutes", media.youtube_paused())
attempt, attempts = fake_youtube(set())
try:
    media._yt(LINK, attempt)
except media.YouTubeBlocked:
    pass
verify("...without asking YouTube again meanwhile", attempts, [])


def private_video(_options):
    raise RuntimeError("ERROR: [youtube] abc: Video unavailable. This video is private")


fresh_state()
try:
    media._yt(LINK, private_video)
    outcome = ""
except Exception as exc:  # noqa: BLE001
    outcome = (type(exc).__name__, "private" in str(exc))
verify("a real problem with the video is reported as it is, not retried", outcome, ("RuntimeError", True))

fresh_state()
verify("other sites are asked once, plainly", media._yt("https://kick.com/x", lambda opts: opts), {})

# The public helpers route the same way, not just the internal caller.
fresh_state()
extractor_calls = []


class StubDownloader:
    """Minimal yt-dlp stand-in that only answers via the app route."""

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def extract_info(self, url, download=False):
        extractor_calls.append(self.opts.get("extractor_args"))
        if not self.opts.get("extractor_args"):
            raise BOT_WALL
        return {"title": "T", "uploader": "U", "duration": 61, "is_live": False}


original_factory = media._ydl
media._ydl = lambda opts: StubDownloader(opts)
try:
    details = media.info(LINK)
finally:
    media._ydl = original_factory
verify(
    "a link's details come through another way when the plain one is refused",
    (details["title"], details["duration"], len(extractor_calls)),
    ("T", 61.0, 2),
)

print()
print("ALL PASSED" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
