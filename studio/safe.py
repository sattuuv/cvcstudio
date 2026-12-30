"""Small helpers for what is safe to show a user.

Errors arrive here as developer wording: yt-dlp and ffmpeg messages, file
paths from the server's disk, terminal colour codes. None of that belongs
on screen. What leaves here says what happened in plain words and, where
there is one, what to do next; the error number stays in, because that is
the part a bug report needs.
"""
import re

__all__ = ["NO_FORMATS", "DOWNLOAD", "download_reason", "friendly"]

# A path on the server's disk: never the user's business, and it can carry
# other people's folder names with it. Folder names may hold spaces
# ("alice smith/clip.mp4"), so a path ending in a file extension is
# matched whole, spaces and all; the plainer form covers the rest.
_PATH = re.compile(
    r"(?:[A-Za-z]:)?[\\/][^'\"\n]*?\.[A-Za-z0-9]{1,8}(?=$|[\s'\".,;:)\]])"
    r"|(?:[A-Za-z]:)?[\\/][^\s'\"]*[\\/][^\s'\"]+")
# Terminal colour/escape sequences that rode along in a tool's output.
_COLOURS = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# yt-dlp's own wording, meant for its developers rather than for users.
_NO_FORMATS = re.compile(r"no video formats found", re.I)
_REPORT = re.compile(r"[;.]?\s*please report this issue on.*", re.I | re.S)
_PREFIX = re.compile(r"^\s*ERROR:\s*(?:\[[^\]]*\]\s*(?:[\w-]+:\s*)?)?")

NO_FORMATS = ("The site didn't hand over this video's picture and sound. If it's a live stream that has only just "
              "started or ended, try again in a few minutes.")
_UPLOAD = " If it keeps happening, download the video yourself and upload the file here."
# What a failed download really means, said so that anyone understands it.
# The number stays in, for bug reports.
DOWNLOAD = {
    "401": "The website wants you to be signed in to watch this video, so it wouldn't let ClipVault Studio download it (error 401). Download the video yourself and upload the file here.",
    "403": "The website (like YouTube) blocked the download for now (error 403: access denied). Your video and your setup are fine. Wait a few minutes and press Try again." + _UPLOAD,
    "404": "The website says this video isn't there (error 404: not found). It may have been deleted or made private. Open the link in your browser to check.",
    "429": "The website says there have been too many downloads from your internet connection (error 429). Wait 15 to 30 minutes, then press Try again." + _UPLOAD,
    "4XX": "The website refused to send this video (error 4xx). Wait a few minutes and press Try again." + _UPLOAD,
    "5XX": "The website is having problems of its own right now (error 5xx: server error). Nothing is wrong on your side. Wait a few minutes and press Try again.",
}
# Shown when an error arrives with no words of its own: a blank message
# leaves the user with nothing to act on, so say what to do instead.
_NOTHING = ("Something went wrong, but the program didn't say what. "
            "Wait a moment and press Try again." + _UPLOAD)

_FF_EXIT = re.compile(r"ffmpeg exited with code (-?\d+)", re.I)
_HTTP = re.compile(
    r"HTTP Error (\d{3})|Server returned (\d{3}|4XX|5XX)", re.I)


def _reason_for(code):
    """The plain-words sentence for an HTTP status, or None if not a failure."""
    if not code:
        return None
    code = str(code).upper()
    if code in DOWNLOAD:
        return DOWNLOAD[code]
    if code.startswith("4"):
        return DOWNLOAD["4XX"]
    if code.startswith("5"):
        return DOWNLOAD["5XX"]
    return None


def download_reason(s: str):
    """The plain-words reason a download failed, or None when this isn't one we know."""
    text = str(s or "")
    match = _HTTP.search(text)
    if match:
        return _reason_for(match.group(1) or match.group(2))
    match = _FF_EXIT.search(text)
    if match:
        # ffmpeg exits with minus a four-byte tag: 0xF8 and then the HTTP
        # status, as letters (for example -1214997589 spells 403).
        tag = ((-int(match.group(1))) & 0xFFFFFFFF).to_bytes(4, "little")
        if tag[:1] == b"\xf8":
            return _reason_for(tag[1:].decode("ascii", "replace"))
    return None


def _tail(text: str, limit) -> str:
    """At most the last `limit` characters (the end is where the reason is)."""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 600
    if limit <= 0:
        return ""
    return text[-limit:]


def friendly(e, limit=600) -> str:
    """An error message for the user, at most about `limit` characters.

    Trimmed, with any server file paths, colour codes and yt-dlp's
    developer notes removed. A missing ffmpeg, which Windows reports only
    as "the system cannot find the file specified", is said in plain words
    with what to do. A known download failure gets its full plain-words
    sentence regardless of `limit`, because cutting it short would remove
    the part that says what to do next.
    """
    from . import tools   # here, not at the top: tools must stay importable alone
    told = tools.explain(e)
    if told:
        return told
    text = _COLOURS.sub("", str(e if e is not None else ""))
    why = download_reason(text)
    if why:
        return why
    if _NO_FORMATS.search(text):
        return _tail(NO_FORMATS, limit)
    cleaned = _PREFIX.sub("", _REPORT.sub("", text)).strip()
    if not cleaned:
        return _NOTHING
    return _PATH.sub("[file]", _tail(cleaned, limit))
