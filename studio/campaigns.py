"""Clipping campaigns people can earn from, shown on the Campaigns page.

The list is read from Content Rewards' public "discover" page -- no
account, nothing paid: the campaigns travel inside that page's own data.
It is fetched at most every half hour for everyone together (through
discover's shared cache), an older list is shown while a new one is on
its way, and if their page changes shape or cannot be reached the page
here says so plainly and nothing else breaks. Joining a campaign happens
on their site; here, a campaign can be set on a creator so clips come
out ready for it.

A campaign's own page adds its full description and how much brief sits
behind joining (how many rules, requirements and reference files). The
rules and files themselves are only shown to people who joined, so they
are not read here; the creator's Campaign tab has room to paste them.

Everything read from their page is untrusted input: ids must look like
ids, numbers are bounded, text is stripped of control characters and
capped, platforms must be ones we know, and pictures only ever come
through this server's own picture address (discover.pic).
"""
import json
import math
import re
import time
from urllib.parse import parse_qs, urlparse

from . import creators, discover, profiles, safe

SOURCE = "Content Rewards"
URL = "https://contentrewards.com/c/discover/clipping"
PAGE = "https://contentrewards.com/c/campaigns/"
KEEP_FOR = 1800        # seconds a fetched list (or one campaign) is reused
PLATFORMS = {"tiktok": "TikTok", "instagram": "Instagram", "youtube": "YouTube",
             "x": "X", "facebook": "Facebook", "snapchat": "Snapchat"}

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")
# The page ships its data as quoted chunks pushed one after another;
# joined back together, the lists inside are plain JSON.
_PUSHED = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)')


def _payload(page_html: str) -> str:
    """The page's embedded data, reassembled from its pushed chunks.
    A chunk that does not decode is skipped, never fatal."""
    pieces = []
    for chunk in _PUSHED.findall(page_html):
        try:
            pieces.append(json.loads('"' + chunk + '"'))
        except ValueError:
            continue
    return "".join(pieces)


def _money(value) -> float:
    """A dollar amount from their data: a finite, sane, non-negative
    number rounded to cents, or 0. Booleans are not amounts."""
    if isinstance(value, bool):
        return 0.0
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(amount) or not 0 <= amount < 1e9:
        return 0.0
    return round(amount, 2)


def _when(value) -> float:
    """When a campaign started, in epoch seconds (their page gives
    milliseconds), or 0 when it does not say."""
    if isinstance(value, bool):
        return 0.0
    try:
        seconds = float(value) / 1000
    except (TypeError, ValueError):
        return 0.0
    return seconds if math.isfinite(seconds) and 0 < seconds < 1e11 else 0.0


def _text(value, limit) -> str:
    """One line of their text: control characters become spaces, the
    doubled dollar signs their data carries are singled, then capped."""
    return _CTRL.sub(" ", str(value or "")).replace("$$", "$").strip()[:limit]


def _long(value, limit) -> str:
    """Several lines of their text, kept as lines: blank runs collapse to
    one empty line, each line is trimmed, the whole thing is capped."""
    text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]+", " ",
                  str(value or "").replace("\r\n", "\n").replace("\r", "\n"))
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(line.strip() for line in text.split("\n")))
    if text.startswith("$$"):
        text = text[1:]
    return text.strip()[:limit]


def _platforms(values) -> list:
    """Known platforms only, in their order, each once, at most six."""
    seen, out = set(), []
    for value in values if isinstance(values, (list, tuple)) else []:
        if isinstance(value, str) and value in PLATFORMS and value not in seen:
            seen.add(value)
            out.append(PLATFORMS[value])
    return out[:6]


def _row(campaign: dict):
    """One discover-page campaign as the app shows it, or None when it
    has no usable id or title. `pool` marks a shared prize pool rather
    than pay per view; `rate` is dollars per 1,000 views."""
    cid = str(campaign.get("id") or "")
    title = _text(campaign.get("title"), 120)
    if not _UUID.fullmatch(cid) or not title:
        return None
    return {
        "id": cid,
        "title": title,
        "brand": _text(campaign.get("brand"), 60),
        "category": _text(campaign.get("category"), 40),
        "about": _text(campaign.get("description"), 500),
        "rate": _money(campaign.get("payoutSortRaw")),
        "pool": campaign.get("type") != "cpm",
        "budget": _money(campaign.get("budgetTotalRaw")),
        "spent": _money(campaign.get("budgetSpentRaw")),
        "left": _money(campaign.get("availableBudgetRaw")),
        "creators": int(_money(campaign.get("creatorCountRaw"))),
        "platforms": _platforms(campaign.get("platforms")),
        "verified": bool(campaign.get("isVerified")),
        "apply": bool(campaign.get("requiresApplication")),
        "launched": _when(campaign.get("launchedAtMs")),
        "thumb": discover.pic(str(campaign.get("thumbnail") or ""), 640),
        "logo": discover.pic(str(campaign.get("avatar") or ""), 160),
        "url": PAGE + cid,
    }


def _arrays(text: str, key: str):
    """Every JSON array stored under `key` in the page data, decoded.
    Their page repeats blocks; callers de-duplicate what they take."""
    decoder = json.JSONDecoder()
    for match in re.finditer(r'"' + key + r'":\[', text):
        try:
            array, _end = decoder.raw_decode(text, match.end() - 1)
        except ValueError:
            continue
        if isinstance(array, list):
            yield array


def parse(page_html: str) -> list:
    """Every campaign in the discover page, once each, in the page's own
    order (most popular first). A page with none gives an empty list."""
    seen, rows = set(), []
    for array in _arrays(_payload(page_html), "campaigns"):
        for entry in array:
            row = _row(entry) if isinstance(entry, dict) else None
            if row and row["id"] not in seen:
                seen.add(row["id"])
                rows.append(row)
    return rows


def _queries(text: str):
    """(query key, answer) for each question the page asked their server."""
    for array in _arrays(text, "queries"):
        for query in array:
            if isinstance(query, dict) and isinstance(query.get("state"), dict):
                yield query.get("queryKey"), query["state"].get("data")


def _count(value) -> int:
    """A small whole count (rules, requirements, files), else 0."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 1000 else 0


def _payouts(data: dict, conf: dict) -> list:
    """Pay per platform, in dollars. Their figures arrive in cents; each
    platform appears once, unknown platforms are dropped."""
    seen, pays = set(), []
    for entry in conf.get("payoutModel") or data.get("payouts") or []:
        if not isinstance(entry, dict):
            continue
        platform = entry.get("platform")
        if not isinstance(platform, str) or platform not in PLATFORMS or platform in seen:
            continue
        seen.add(platform)
        pays.append({
            "platform": PLATFORMS[platform],
            "rate": _money(entry.get("rate", entry.get("rateCents"))) / 100,
            "min": _money(entry.get("minPayout", entry.get("minPayoutCents"))) / 100,
            "max": _money(entry.get("maxPayout", entry.get("maxPayoutCents"))) / 100,
        })
    return pays[:6]


def parse_detail(page_html: str, cid: str) -> dict:
    """One campaign from its own page: the whole description, pay on each
    platform, and how much brief waits behind joining. {} when the page
    is not about this campaign.

    The page answers several questions about the campaign (a card, the
    detail view, ...); the detail answer wins field by field, whichever
    order they arrive in.
    """
    data = {}
    for key, answer in _queries(_payload(page_html)):
        if not (isinstance(key, list) and len(key) == 3
                and key[0] == "campaigns" and key[2] == cid and isinstance(answer, dict)):
            continue
        data = {**data, **answer} if key[1] == "detail" else {**answer, **data}
    title = _text(data.get("name") or data.get("title"), 120)
    if not title:
        return {}
    conf = data.get("configuration") if isinstance(data.get("configuration"), dict) else {}
    counts = data.get("briefCounts") if isinstance(data.get("briefCounts"), dict) else {}
    need = conf.get("requirement") if isinstance(conf.get("requirement"), dict) else {}
    return {
        "id": cid,
        "title": title,
        "brief": _long(data.get("description"), 4000),
        "payouts": _payouts(data, conf),
        "rules": _count(counts.get("contentRules")),
        "requirements": _count(counts.get("creatorRequirements")),
        "files": _count(counts.get("references")),
        "approval": bool(need.get("preApproval")) or bool(data.get("requiresApplication")),
        "url": PAGE + cid,
        "source": SOURCE,
    }


def _fetch_page(address: str):
    """(status, text) for a Content Rewards page. Redirects are
    followed by hand and must stay on contentrewards.com -- following
    them blindly let that site (or anything impersonating a hop) bounce
    this server onto its own network. Capped and deadline-bound: the
    page is a few MB of HTML, not an unbounded stream."""
    import httpx
    from urllib.parse import urljoin
    deadline = time.monotonic() + 25
    for _hop in range(5):
        if not safe.url_is_public(address, hosts=("contentrewards.com",),
                                  schemes=("https",)):
            raise ValueError("campaign page redirected somewhere unexpected")
        with httpx.stream("GET", address, headers={**profiles.UA, "Accept": "text/html"},
                          timeout=max(0.1, deadline - time.monotonic())) as reply:
            if reply.status_code in (301, 302, 303, 307, 308):
                address = urljoin(address, reply.headers.get("location") or "")
                continue
            if reply.status_code >= 400:
                # Keep the old contract: callers see an HTTP error, with
                # 404 on a detail page meaning "no such campaign".
                return reply.status_code, ""
            return reply.status_code, safe.read_capped(
                reply, 8_000_000, deadline).decode("utf-8", "replace")
    raise ValueError("too many redirects")


def _get_page(address: str) -> str:
    status, text = _fetch_page(address)
    if status >= 400:
        raise ValueError(f"campaign list answered HTTP {status}")
    return text


def _fetch_detail(cid: str) -> dict:
    status, text = _fetch_page(PAGE + cid)
    if status == 404:
        return {}
    if status >= 400:
        raise ValueError(f"campaign page answered HTTP {status}")
    return parse_detail(text, cid)


def detail(cid: str) -> dict:
    """One campaign's detail, shared-cached like the list.
    LookupError when there is no such campaign (or the id is not one)."""
    if not _UUID.fullmatch(cid or ""):
        raise LookupError(cid)
    found = discover._shared("campaign:" + cid, KEEP_FOR, lambda: _fetch_detail(cid), stale_ok=True)
    if not found:
        raise LookupError(cid)
    return found


def read_brief(text: str) -> dict:
    """The hashtags and @names a brief asks for, in the order it gives
    them. Names inside links or email addresses are not asks."""
    text = str(text or "")
    names, seen = [], set()
    for handle in re.findall(r"(?<![\w/.@])@([A-Za-z0-9_][A-Za-z0-9_.]{1,29})", text):
        handle = handle.rstrip(".")
        if len(handle) > 1 and handle.lower() not in seen:
            seen.add(handle.lower())
            names.append(handle)
    return {"tags": creators.brief_tags(text)[:12], "names": names[:5]}


def for_creator(cid: str) -> dict:
    """This listed campaign as it is put on a creator
    (creators.add_campaign): name, link, pay, brief and cover.

    The list and the campaign's own page back each other up: whichever
    answers supplies what it can, and only both failing (or neither
    knowing the campaign) is an error.
    """
    if not _UUID.fullmatch(cid or ""):
        raise LookupError(cid)
    try:
        row = next((r for r in listing() if r["id"] == cid), None)
    except Exception:  # noqa: BLE001 - the list is down: its own page may still answer
        row = None
    try:
        found = detail(cid)
    except LookupError:
        found = {}
    except Exception:  # noqa: BLE001
        if not row:
            raise
        found = {}
    if not row and not found:
        raise LookupError(cid)
    if row and not row["pool"]:
        rate = row["rate"]
    else:
        rate = max([p["rate"] for p in found.get("payouts", [])] or [0])
    return {
        "id": cid,
        "name": (found or row)["title"],
        "url": PAGE + cid,
        "rate": rate,
        "brief": found.get("brief") or (row or {}).get("about", ""),
        "thumb": (row or {}).get("thumb", ""),
    }


def brand_logo(cid: str):
    """(bytes, type) of the picture the campaign's brand shows on their
    page, or None. The address is recovered from our own picture proxy
    link, so only pictures that passed discover.pic can be fetched."""
    row = next((r for r in listing() if r["id"] == cid), None)
    src = (parse_qs(urlparse((row or {}).get("logo", "")).query).get("u") or [""])[0]
    return discover.image(src, 640) if src else None


def _fetch() -> list:
    rows = parse(_get_page(URL))
    if not rows:
        raise ValueError("no campaigns found in the page")
    # Warm the picture cache for the first screenful, so the page does
    # not open with a wall of placeholders.
    discover._warm([row["thumb"] for row in rows[:24]] + [row["logo"] for row in rows[:24]])
    return rows


def listing() -> list:
    """The campaign list, fetched at most every KEEP_FOR seconds for
    everyone together; a stale list is served while a fresh one loads."""
    return discover._shared("campaigns", KEEP_FOR, lambda: _fetch(), stale_ok=True)
