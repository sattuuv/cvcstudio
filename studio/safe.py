"""Small helpers for what is safe to show a user.

Errors arrive here as developer wording: yt-dlp and ffmpeg messages, file
paths from the server's disk, terminal colour codes. None of that belongs
on screen. What leaves here says what happened in plain words and, where
there is one, what to do next; the error number stays in, because that is
the part a bug report needs.
"""
import ipaddress
import re
import socket
import time
import urllib.parse
import urllib.request

__all__ = ["NO_FORMATS", "DOWNLOAD", "download_reason", "friendly",
           "host_matches", "url_is_public", "open_public", "read_capped"]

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


# --------------------------------------------------------------------------
# Fetching addresses other people chose (SSRF guard)
#
# A link a user pastes, a thumbnail address a site hands back, and a
# redirect either of them answers with must never make this server ask
# its own network: loopback, the LAN, or a cloud metadata address. The
# rules below are checked for the first address AND for every redirect
# hop before that hop is requested:
#
# * http/https only, no userinfo, no non-default port (an allowed host
#   on port 2379 is not the allowed service);
# * when ``hosts`` is given, the host must be one of those domains or a
#   subdomain of one -- exact suffix match, never a substring, so
#   youtube.evil.example and notyoutube.example both fail;
# * otherwise the host must resolve, and every address it resolves to
#   must be a public one. Literal private/loopback/link-local/reserved
#   addresses (including IPv4-mapped IPv6) fail without a lookup, and
#   so do localhost/*.local/*.internal names.
#
# Known limit: the check resolves the name and the connection resolves
# it again, so a hostile DNS answer that changes between the two (DNS
# rebinding) is narrowed -- answers are cached briefly, below -- but
# not eliminated. Where the destination is known, prefer ``hosts``:
# an allowlisted domain's own DNS is not attacker-controlled.
# --------------------------------------------------------------------------

_DNS_CACHE: dict = {}   # host -> (when, public?) -- short-lived, see above
_DNS_KEEP = 60


def host_matches(host: str, hosts) -> bool:
    """True when ``host`` is one of ``hosts`` or a subdomain of one."""
    host = (host or "").lower().rstrip(".")
    return bool(host) and any(host == h or host.endswith("." + h)
                              for h in (str(x).lower().lstrip(".") for x in hosts or ()))


def _ip_is_public(text: str):
    """True/False for an IP literal, None when ``text`` is not one."""
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global


def _host_is_public(host: str, resolve: bool = True) -> bool:
    host = (host or "").lower().rstrip(".")
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    literal = _ip_is_public(host)
    if literal is not None:
        return literal
    # Odd spellings of an address (2130706433, 0x7f000001, 0177.0.0.1)
    # are not IP literals to ipaddress, but resolvers accept them.
    if re.fullmatch(r"[0-9a-fx.]+", host) and any(c.isdigit() for c in host):
        return False
    if not resolve:
        # Shape only (for addresses handed to ffmpeg piece by piece,
        # where a lookup per piece is not practical): literal and
        # local names are refused; a public name that rebinds to a
        # private address is the documented residual above.
        return True
    now = time.time()
    cached = _DNS_CACHE.get(host)
    if cached and now - cached[0] < _DNS_KEEP:
        return cached[1]
    try:
        answers = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return False
    public = bool(answers) and all(_ip_is_public(str(a[4][0])) for a in answers)
    if len(_DNS_CACHE) > 512:
        _DNS_CACHE.clear()
    _DNS_CACHE[host] = (now, public)
    return public


def url_is_public(url: str, hosts=None, schemes=("http", "https"), resolve: bool = True) -> bool:
    """May this server fetch ``url``? See the rules above. With
    ``hosts`` the allowlist decides and DNS is not consulted (the
    domain is trusted); without it the host must resolve publicly."""
    try:
        parsed = urllib.parse.urlsplit((url or "").strip())
        port = parsed.port
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    if scheme not in schemes or parsed.username or parsed.password:
        return False
    if port is not None and port != (443 if scheme == "https" else 80):
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if hosts is not None:
        return host_matches(host, hosts)
    return _host_is_public(host, resolve)


class _GuardedRedirects(urllib.request.HTTPRedirectHandler):
    """Redirects are re-checked before they are followed, so an allowed
    address cannot bounce the server onto its own network."""

    def __init__(self, hosts, schemes):
        self._hosts, self._schemes = hosts, schemes

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not url_is_public(newurl, self._hosts, self._schemes):
            raise ValueError("That link redirects somewhere this server will not fetch.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_public(url, timeout, hosts=None, schemes=("http", "https"), headers=None):
    """``urllib.request.urlopen`` for addresses other people chose:
    the first address and every redirect hop pass url_is_public first.
    Raises ValueError when an address is refused."""
    address = url.full_url if isinstance(url, urllib.request.Request) else str(url)
    if not url_is_public(address, hosts, schemes):
        raise ValueError("That link points somewhere this server will not fetch.")
    request = url if isinstance(url, urllib.request.Request) else \
        urllib.request.Request(address, headers=headers or {})
    opener = urllib.request.build_opener(_GuardedRedirects(hosts, schemes))
    return opener.open(request, timeout=timeout)


def read_capped(response, limit: int, deadline: float | None = None) -> bytes:
    """At most ``limit`` bytes from a response, read in pieces so a
    slow drip cannot hold the caller past ``deadline`` (monotonic).
    Raises ValueError when the answer is bigger than ``limit``."""
    pieces, got = [], 0
    stream = response.iter_bytes(65536) if hasattr(response, "iter_bytes") else None
    while True:
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("That download took too long and was stopped.")
        chunk = next(stream, b"") if stream is not None else \
            response.read(min(65536, limit + 1 - got))
        if not chunk:
            return b"".join(pieces)
        pieces.append(chunk)
        got += len(chunk)
        if got > limit:
            raise ValueError("That download is unexpectedly large.")
