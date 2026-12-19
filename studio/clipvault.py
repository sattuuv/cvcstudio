"""ClipVault campaigns, read from clipvaultclippings.com.

Studio shows the live ClipVault campaigns at the top of its Campaigns page so a
clipper can pick one, make the clip here, and submit it on ClipVault. The list
comes from ClipVault's public campaigns endpoint (no login needed there); set
CLIPVAULT_API_URL to point at another deployment. Kept for five minutes, and a
failed fetch returns an empty list with an error flag instead of breaking the
page.
"""

import json
import os
import time
import urllib.request

DEFAULT_URL = "https://www.clipvaultclippings.com/api/public/campaigns"
SITE = "https://www.clipvaultclippings.com"
_CACHE = {"at": 0.0, "data": None}
_TTL = 300  # seconds


def api_url() -> str:
    return os.environ.get("CLIPVAULT_API_URL", "").strip() or DEFAULT_URL


def _normalise(c: dict) -> dict:
    cid = str(c.get("id") or "")
    return {
        "id": cid,
        "name": c.get("name") or c.get("campaign_name") or cid,
        "creator": c.get("creator") or c.get("creator_name") or "",
        "platforms": c.get("platforms") or [],
        "rpm": float(c.get("rpm") or 0),
        "budget": float(c.get("budget") or 0),
        "budget_left": (float(c["budget_left"]) if c.get("budget_left") is not None
                        else float(c["budget_remaining"]) if c.get("budget_remaining") is not None
                        else None),
        "min_views": int(c.get("min_views") or c.get("minViews") or 0),
        "is_active": bool(c.get("is_active", c.get("isActive", True))),
        "logo_url": c.get("logo_url") or c.get("logoUrl"),
        "thumbnail_url": c.get("thumbnail_url") or c.get("thumbnailUrl"),
        "url": c.get("url") or f"{SITE}/dashboard/campaigns/{cid}",
    }


def campaigns(force: bool = False) -> dict:
    """{"campaigns": [...], "source": "ClipVault", "error": str | None} — never raises."""
    now = time.time()
    if not force and _CACHE["data"] is not None and now - _CACHE["at"] < _TTL:
        return _CACHE["data"]
    try:
        req = urllib.request.Request(api_url(), headers={
            "Accept": "application/json",
            "User-Agent": "ClipVault-Studio",
        })
        with urllib.request.urlopen(req, timeout=10) as r:
            payload = json.loads(r.read().decode("utf-8"))
        rows = payload.get("campaigns") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise ValueError("unexpected response shape")
        data = {"campaigns": [_normalise(c) for c in rows if isinstance(c, dict)],
                "source": "ClipVault", "error": None}
    except Exception as e:  # noqa: BLE001 - the page shows an empty state, not a crash
        if _CACHE["data"] is not None:
            return _CACHE["data"]
        data = {"campaigns": [], "source": "ClipVault",
                "error": f"Couldn't reach ClipVault just now ({type(e).__name__})."}
    _CACHE.update(at=now, data=data)
    return data
