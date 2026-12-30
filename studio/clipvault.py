"""ClipVault campaigns, read from clipvaultclippings.com.

Studio shows the live ClipVault campaigns at the top of its Campaigns page
so a clipper can pick one, make the clip here, and submit it on ClipVault.
The list comes from ClipVault's public campaigns endpoint (no login needed
there); set CLIPVAULT_API_URL to point at another deployment.

The page must never break because that list could not be fetched, so this
module follows three rules: keep the last good list for five minutes,
serve that stale list rather than an error when a refresh fails, and when
there is nothing good to serve, return an empty list with a plain-words
error flag instead of raising.
"""
import copy
import json
import math
import os
import threading
import time
import urllib.request

__all__ = ["DEFAULT_URL", "SITE", "api_url", "campaigns"]

DEFAULT_URL = "https://www.clipvaultclippings.com/api/public/campaigns"
SITE = "https://www.clipvaultclippings.com"

_TTL = 300            # seconds a good list is reused before refreshing
_RETRY_AFTER = 30     # seconds before retrying after a failed fetch
_TIMEOUT = 10         # seconds to wait for ClipVault to answer
_MAX_BYTES = 2_000_000   # a campaign list is small; anything huge is wrong

_CACHE = {"at": 0.0, "data": None}
# One fetch at a time: a burst of page loads shares a single request to
# ClipVault instead of each making its own.
_lock = threading.Lock()


def api_url() -> str:
    """Where the campaign list is fetched from (CLIPVAULT_API_URL overrides)."""
    return os.environ.get("CLIPVAULT_API_URL", "").strip() or DEFAULT_URL


def _text(*values) -> str:
    """The first value that is actually some text, as a string."""
    for value in values:
        if value is not None and str(value).strip():
            return str(value)
    return ""


def _number(value, default=None):
    """A float from whatever the API sent, or `default` when it is not one.

    Accepts numbers and numeric text ("12", "1,000", "$5.50"); rejects
    blanks, words, booleans and non-finite values, so one malformed field
    can never take the whole list down with it.
    """
    if value is None or isinstance(value, bool):
        return default
    try:
        number = float(str(value).strip().strip("$").replace(",", ""))
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _platforms(value) -> list:
    if isinstance(value, (list, tuple)):
        return [str(p) for p in value if str(p).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _is_active(c: dict) -> bool:
    value = c.get("is_active", c.get("isActive", True))
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(value)


def _safe_url(value) -> str:
    """An https address from the API, or "". Anything else -- a
    ``javascript:`` link above all -- never reaches the page, where it
    would run in the Studio's own origin when clicked."""
    from urllib.parse import urlparse
    text = _text(value)
    try:
        parsed = urlparse(text)
    except ValueError:
        return ""
    return text if parsed.scheme == "https" and parsed.hostname else ""


def _pic(value, width: int):
    """A campaign picture through this server's own picture address (the
    page's policy only shows pictures from its own address, so a hotlinked
    one is simply blocked), or None when the host is not one we fetch from."""
    url = _safe_url(value)
    if not url:
        return None
    from . import discover
    return discover.pic(url, width) or None


def _normalise(c: dict) -> dict:
    """One campaign, in the exact shape the Campaigns page expects.

    Field names have drifted over time (camelCase beside snake_case), so
    both spellings are read; every value is coerced to the type the page
    relies on, with a safe stand-in when the API sends something odd.
    """
    cid = _text(c.get("id"))
    budget_left = _number(c.get("budget_left"))
    if budget_left is None:
        budget_left = _number(c.get("budget_remaining"))
    min_views = _number(c.get("min_views"))
    if min_views is None:
        min_views = _number(c.get("minViews"), 0)
    from urllib.parse import quote
    return {
        "id": cid,
        "name": _text(c.get("name"), c.get("campaign_name")) or cid,
        "creator": _text(c.get("creator"), c.get("creator_name")),
        "platforms": _platforms(c.get("platforms")),
        "rpm": max(0.0, _number(c.get("rpm"), 0.0)),
        "budget": max(0.0, _number(c.get("budget"), 0.0)),
        "budget_left": budget_left,
        "min_views": max(0, int(min_views)),
        "is_active": _is_active(c),
        # Each spelling is tried in turn: a broken first address must
        # not hide a working second one.
        "logo_url": _pic(c.get("logo_url"), 160) or _pic(c.get("logoUrl"), 160),
        "thumbnail_url": _pic(c.get("thumbnail_url"), 640) or _pic(c.get("thumbnailUrl"), 640),
        # The id is quoted into the address: one carrying "/" or ".."
        # must stay a single path piece, never climb to another page.
        "url": _safe_url(c.get("url")) or f"{SITE}/dashboard/campaigns/{quote(cid, safe='')}",
    }


def _fetch() -> dict:
    request = urllib.request.Request(api_url(), headers={
        "Accept": "application/json",
        "User-Agent": "ClipVault-Studio",
    })
    with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
        raw = response.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError("campaign list is unexpectedly large")
    payload = json.loads(raw.decode("utf-8"))
    rows = payload.get("campaigns") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError("unexpected response shape")
    return {
        "campaigns": [_normalise(row) for row in rows if isinstance(row, dict)],
        "source": "ClipVault",
        "error": None,
    }


def _fresh(now: float) -> bool:
    return _CACHE["data"] is not None and now - _CACHE["at"] < _TTL


def campaigns(force: bool = False) -> dict:
    """{"campaigns": [...], "source": "ClipVault", "error": str | None}.

    Never raises. `force` skips the five-minute cache. A failed refresh
    serves the last good list when there is one, and either way the next
    attempt waits a little, so a ClipVault outage is not met with a fresh
    ten-second wait on every page load.
    """
    if not force and _fresh(time.time()):
        return copy.deepcopy(_CACHE["data"])
    with _lock:
        # Another thread may have refreshed while this one waited.
        if not force and _fresh(time.time()):
            return copy.deepcopy(_CACHE["data"])
        try:
            data = _fetch()
        except Exception as e:  # noqa: BLE001 - an empty state, not a crash
            # Back-date the cache stamp so the next try is _RETRY_AFTER
            # seconds away, whether we are serving stale data or an error.
            _CACHE["at"] = time.time() - _TTL + _RETRY_AFTER
            if _CACHE["data"] is not None and not _CACHE["data"]["error"]:
                return copy.deepcopy(_CACHE["data"])
            data = {
                "campaigns": [],
                "source": "ClipVault",
                "error": ("Couldn't reach ClipVault just now "
                          f"({type(e).__name__}). Try again in a moment."),
            }
            _CACHE["data"] = data
            return copy.deepcopy(data)
        _CACHE.update(at=time.time(), data=data)
        return copy.deepcopy(data)
