"""Small helpers for what is safe to show a user."""
import re

_PATH = re.compile(r"(?:[A-Za-z]:)?[\\/][^\s'\"]*[\\/][^\s'\"]+")
# yt-dlp's own wording, meant for its developers rather than for ClipVault Studio's users
_NO_FORMATS = re.compile(r"no video formats found", re.I)
_REPORT = re.compile(r"[;.]?\s*please report this issue on.*", re.I | re.S)
_PREFIX = re.compile(r"^\s*ERROR:\s*(?:\[[^\]]*\]\s*(?:[\w-]+:\s*)?)?")
NO_FORMATS = ("The site didn't hand over this video's picture and sound. If it's a live stream that has only just "
              "started or ended, try again in a few minutes.")
_COLOURS = re.compile(r"\x1b\[[0-9;]*m")
_UPLOAD = " If it keeps happening, download the video yourself and upload the file here."
# What a failed download really means, said so that anyone understands it. The number stays in, for bug reports.
DOWNLOAD = {
    "401": "The website wants you to be signed in to watch this video, so it wouldn't let ClipVault Studio download it (error 401). Download the video yourself and upload the file here.",
    "403": "The website (like YouTube) blocked the download for now (error 403: access denied). Your video and your setup are fine. Wait a few minutes and press Try again." + _UPLOAD,
    "404": "The website says this video isn't there (error 404: not found). It may have been deleted or made private. Open the link in your browser to check.",
    "429": "The website says there have been too many downloads from your internet connection (error 429). Wait 15 to 30 minutes, then press Try again." + _UPLOAD,
    "4XX": "The website refused to send this video (error 4xx). Wait a few minutes and press Try again." + _UPLOAD,
    "5XX": "The website is having problems of its own right now (error 5xx: server error). Nothing is wrong on your side. Wait a few minutes and press Try again.",
}
_FF_EXIT = re.compile(r"ffmpeg exited with code (-?\d+)", re.I)
_HTTP = re.compile(r"HTTP Error (401|403|404|429|5\d\d)|Server returned (401|403|404|429|4XX|5XX|5\d\d)", re.I)


def download_reason(s: str):
    """The plain-words reason a download failed, or None when this isn't one we know."""
    code = None
    m = _HTTP.search(s)
    if m:
        code = (m.group(1) or m.group(2)).upper()
    else:
        m = _FF_EXIT.search(s)
        if m:           # ffmpeg exits with minus a four-byte tag: 0xF8 and then the HTTP status, as letters
            tag = ((-int(m.group(1))) & 0xFFFFFFFF).to_bytes(4, "little")
            if tag[:1] == b"\xf8":
                code = tag[1:].decode("ascii", "replace")
    if code and code.startswith("5"):
        code = "5XX"
    return DOWNLOAD.get(code)


def friendly(e, limit=600) -> str:
    """An error message for the user: trimmed, with any server file paths and yt-dlp's developer notes removed. A
    missing ffmpeg, which Windows reports only as "the system cannot find the file specified", is said in plain words
    with what to do."""
    from . import tools
    told = tools.explain(e)
    if told:
        return told
    s = _COLOURS.sub("", str(e))
    why = download_reason(s)
    if why:
        return why
    if _NO_FORMATS.search(s):
        return NO_FORMATS[-limit:]
    s = _PREFIX.sub("", _REPORT.sub("", s)).strip() or s
    return _PATH.sub("[file]", s[-limit:])
