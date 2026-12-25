"""Caption/heading/layout templates ("looks") for clips.

A look bundles every visual choice a clip is drawn with: caption style,
font, colours, size and vertical position, heading visibility/position,
and the video layout. Built-in looks are read-only (copy one to change
it). Each account additionally stores its own looks, plus which look is
its default, in ``users/<user>/templates.json``. Clips snapshot the look
they were made with, so later template edits never redraw old clips.
"""

import copy
import json
import re
import secrets
import subprocess
import threading
from pathlib import Path

from . import config, ctx

# Caption fonts: renderer name -> file under studio/fonts/.
FONTS = dict([
    ("Poppins ExtraBold", "Poppins-ExtraBold.ttf"),
    ("Poppins Black", "Poppins-Black.ttf"),
    ("Anton", "Anton-Regular.ttf"),
    ("Archivo Black", "ArchivoBlack-Regular.ttf"),
    ("Bebas Neue", "BebasNeue-Regular.ttf"),
    ("Bangers", "Bangers-Regular.ttf"),
    ("Luckiest Guy", "LuckiestGuy-Regular.ttf"),
    ("Lilita One", "LilitaOne-Regular.ttf"),
    ("Titan One", "TitanOne-Regular.ttf"),
    ("Permanent Marker", "PermanentMarker-Regular.ttf"),
    ("Righteous", "Righteous-Regular.ttf"),
])

# How the currently spoken word is emphasised.
ANIMS = {"pop": "Pop", "box": "Box", "fill": "Fill", "none": "Plain"}

# Heading entrance/exit animations, their speeds, and box alignment.
HOOK_IN = ("none", "fade", "pop", "zoom", "down", "up", "bounce", "words")
HOOK_OUT = ("none", "fade", "pop", "zoom", "up", "down")
HOOK_SPEEDS = ("quick", "normal", "slow")
ALIGNS = ("center", "left", "right")

LAYOUTS = ("blur", "zoom", "crop", "left", "right", "fit", "split", "gameplay", "podcast")
LAYOUT_NAMES = {
    "blur": "Full + blur",
    "zoom": "Zoomed in",
    "crop": "Fill the screen",
    "left": "Fill, keep the left side",
    "right": "Fill, keep the right side",
    "fit": "Full frame on black",
    "split": "Split screen (two people)",
    "gameplay": "Gameplay + facecam in the corner",
    "podcast": "Podcast split (follows the camera)",
}

MAX_OWN = 30
AUTO_ID = "auto"        # pseudo-template: the AI chooses a built-in per video
DEFAULT_ID = "b-bounce"
SAMPLE_SECONDS = 10

# Baseline caption and heading settings; every look starts from these.
_CAP = {
    "show": True, "anim": "pop", "font": "Poppins ExtraBold",
    "color": "FFFFFF", "hi": "FFF000", "key": "FFFFFF",
    "outline": 7, "shadow": False, "size": 132, "per": 3,
    "upper": True, "pop": 112, "y": None, "bg": False, "bgc": "000000",
}
_HOOK = {
    "show": True, "y": None, "font": "Poppins ExtraBold",
    "color": "0E1014", "bg": True, "bgc": "FFFFFF",
}


def _look(cap=None, layout="blur", hook=None, cam=None, fill=None):
    """Assemble a look from partial caption/heading overrides."""
    return {
        "cap": {**_CAP, **(cap or {})},
        "hook": {**_HOOK, **(hook or {})},
        "layout": layout,
        "cam": cam,
        "fill": fill,
        "cam_src": None,
        "game_src": None,
    }


# The three pre-template caption styles, preserved exactly as drawn.
LEGACY = {
    "bounce": {},
    "hype": {"font": "Anton", "size": 152, "hi": "FF3C3C", "key": "FFD700", "per": 2, "pop": 114},
    "clean": {"size": 100, "hi": "FFD76B", "outline": 5, "upper": False, "per": 4, "pop": 106},
}
LEGACY_NAMES = {"bounce": "Bounce", "hype": "Hype", "clean": "Clean"}


def _builtin(tid, name, cap=None, **kw):
    return {"id": tid, "name": name, "look": _look(cap, **kw)}


BUILTIN = [
    _builtin("b-bounce", "Bounce", LEGACY["bounce"]),
    _builtin("b-hype", "Hype", LEGACY["hype"]),
    _builtin("b-clean", "Clean", LEGACY["clean"]),
    _builtin("b-box", "Box",
             {"anim": "box", "font": "Poppins Black", "size": 118, "hi": "FF2E63",
              "outline": 0, "shadow": True, "per": 3}),
    _builtin("b-fill", "Fill",
             {"anim": "fill", "font": "Titan One", "size": 112, "hi": "4ADE80",
              "outline": 8, "upper": False, "per": 4}),
    _builtin("b-word", "One word",
             {"font": "Luckiest Guy", "size": 172, "hi": "FFE600", "outline": 9, "per": 1, "pop": 108}),
    _builtin("b-minimal", "Minimal",
             {"anim": "none", "size": 80, "outline": 0, "shadow": True,
              "upper": False, "per": 5, "y": 76},
             hook={"show": False}),
    _builtin("b-full", "Full screen", LEGACY["hype"], layout="crop"),
    _builtin("b-podcast", "Podcast split", LEGACY["bounce"], layout="podcast"),
    _builtin("b-cam", "Cam on top", LEGACY["bounce"], layout="crop",
             cam={"x": 0, "y": 0, "w": 100, "h": 40}),
    # Breaking-news: white words on a red bar, black tag above.
    _builtin("b-news", "Breaking",
             {"font": "Poppins ExtraBold", "size": 96, "hi": "FFE600", "outline": 0, "per": 3,
              "pop": 108, "bg": True, "bgc": "E11D48", "y": 72},
             hook={"y": 20, "bgc": "0E1014", "color": "FFFFFF", "upper": True,
                   "size": 100, "r": 4, "in": "down"},
             fill="FFFFFF"),
    # Yellow sticker heading at a tilt over big round letters.
    _builtin("b-sticker", "Sticker",
             {"font": "Luckiest Guy", "size": 128, "hi": "FFE600", "key": "FF8B33",
              "outline": 10, "per": 2, "pop": 114},
             hook={"bgc": "FFE600", "color": "0E1014", "font": "Poppins ExtraBold", "rot": -5,
                   "size": 106, "r": 10, "in": "pop", "y": 20}),
    # Gaming: comic letters, cyan spoken word, bouncing purple heading.
    _builtin("b-gamer", "Gamer",
             {"font": "Bangers", "size": 140, "hi": "22D3EE", "key": "A3E635", "outline": 11,
              "per": 2, "pop": 116, "shadow": True},
             hook={"bgc": "7C3AED", "color": "FFFFFF", "font": "Poppins ExtraBold", "size": 116,
                   "rot": 3, "r": 14, "in": "bounce", "y": 20}),
    # Cinematic: tall capitals low on a full screen; title fades away.
    _builtin("b-cinema", "Cinematic",
             {"anim": "none", "font": "Bebas Neue", "size": 104, "outline": 4, "shadow": True,
              "per": 4, "y": 80},
             layout="crop",
             hook={"bg": False, "color": "FFFFFF", "font": "Bebas Neue", "size": 146,
                   "outline": 4, "upper": True, "y": 17, "out": "fade", "after": 4, "speed": "slow"}),
    # Podcast talk: calm low lines filling sky-blue, clean name tag.
    _builtin("b-talk", "Talk show",
             {"anim": "fill", "font": "Poppins ExtraBold", "size": 92, "hi": "7DD3FC",
              "outline": 6, "shadow": True, "upper": False, "per": 4, "y": 68},
             hook={"y": 17, "size": 104, "r": 14, "in": "up", "bgc": "0F172A", "color": "7DD3FC"},
             layout="zoom"),
    # Hand-written marker letters, white note stuck on at an angle.
    _builtin("b-marker", "Marker",
             {"font": "Permanent Marker", "size": 116, "hi": "FF6B6B", "key": "FFE600",
              "outline": 8, "upper": False, "per": 3, "pop": 110},
             hook={"font": "Permanent Marker", "rot": 4, "size": 98, "r": 6, "in": "pop", "y": 20},
             fill="F4EBDD"),
    # Spoken word in a red box under a matching red heading.
    _builtin("b-redbox", "Red box",
             {"anim": "box", "font": "Poppins ExtraBold", "size": 104, "hi": "E11D48",
              "outline": 0, "shadow": True, "per": 2, "y": 70},
             hook={"y": 20, "bgc": "E11D48", "color": "FFFFFF", "size": 100, "r": 8, "in": "down"}),
    # Karaoke: chunky letters filling gold, dark pill heading.
    _builtin("b-karaoke", "Karaoke",
             {"anim": "fill", "font": "Lilita One", "size": 128, "hi": "FFC300",
              "outline": 10, "per": 3, "upper": False},
             hook={"bgc": "0E1014", "color": "FFFFFF", "font": "Poppins ExtraBold", "size": 106,
                   "r": 60, "in": "zoom", "y": 17},
             layout="zoom", fill="14213D"),
    # Documentary: plain subtitles on a black bar, big boxless title.
    _builtin("b-docu", "Documentary",
             {"anim": "none", "font": "Poppins ExtraBold", "size": 82, "outline": 0,
              "upper": False, "per": 5, "bg": True, "bgc": "0E1014", "y": 84},
             layout="zoom",
             hook={"bg": False, "color": "FFFFFF", "font": "Poppins ExtraBold", "size": 110,
                   "outline": 7, "y": 17, "in": "words"},
             fill="0E1014"),
    # Money: green spoken word on huge capitals, green sticker heading.
    _builtin("b-money", "Money",
             {"font": "Titan One", "size": 124, "hi": "22C55E", "key": "FFE600", "outline": 11,
              "per": 2, "pop": 116},
             hook={"bgc": "22C55E", "color": "0E1014", "font": "Poppins ExtraBold", "size": 104,
                   "rot": -4, "r": 18, "in": "bounce", "y": 17},
             layout="zoom"),
    # Neon: soft round letters, hot-pink spoken word, dark heading.
    _builtin("b-neon", "Neon",
             {"font": "Righteous", "size": 118, "hi": "FF4FD8", "key": "39FF88", "outline": 5,
              "shadow": True, "per": 3, "pop": 112},
             hook={"bgc": "111827", "color": "39FF88", "font": "Poppins ExtraBold", "size": 104,
                   "r": 20, "in": "fade", "y": 17},
             layout="zoom"),
    # Viral repost look: full-screen video, plain white sentence box on
    # top, one big comic word at a time low on screen.
    _builtin("b-viral", "Viral",
             {"font": "Bangers", "size": 168, "hi": "FFFFFF", "key": "FFFFFF", "outline": 12,
              "per": 1, "pop": 108, "y": 80},
             hook={"bgc": "FFFFFF", "color": "0E1014", "font": "Poppins ExtraBold", "size": 84,
                   "r": 4, "in": "none", "y": 13},
             layout="crop"),
]

# One-line descriptions used by the Auto picker to match a look to a video.
ABOUT = {
    "b-bounce": "classic bouncy captions, everyday clips",
    "b-hype": "loud hype, sports, gaming, motivation",
    "b-clean": "calm clean subtitles, education, serious talk",
    "b-box": "pink word box, punchy opinions",
    "b-fill": "playful green fill, music, fun",
    "b-word": "one huge word at a time, fast funny moments",
    "b-minimal": "small, quiet, no heading, cinematic or storytelling",
    "b-full": "full screen face, one person talking to the camera",
    "b-podcast": "two people talking, podcast or interview",
    "b-cam": "streamer cam on top",
    "b-news": "news, facts, serious talk",
    "b-sticker": "funny moments, memes",
    "b-gamer": "gaming, streams, reactions",
    "b-cinema": "cinematic, travel, storytelling",
    "b-talk": "podcast, interview, talking",
    "b-marker": "creative, vlogs, casual",
    "b-redbox": "bold opinions, debates",
    "b-karaoke": "music, singing, fun",
    "b-docu": "documentary, education, history",
    "b-money": "business, money, hustle",
    "b-neon": "tech, night, nightlife",
    "b-viral": "streamer moments, reposts, reactions",
}

_BY_ID = {t["id"]: t for t in BUILTIN}
_lock = threading.RLock()
_mem: dict = {}          # uid -> {"list": [...], "default": id}; file is the truth


# ------------------------------------------------------------------ cleaning

_HEX6 = re.compile(r"[0-9A-F]{6}")


def _hex(value, fallback):
    """Normalise a colour to bare RRGGBB, or return ``fallback``."""
    text = str(value or "").strip().lstrip("#").upper()
    return text if _HEX6.fullmatch(text) else fallback


def _num(value, lo, hi, fallback):
    """Round ``value`` to an int clamped into [lo, hi]."""
    try:
        return max(lo, min(hi, int(round(float(value)))))
    except (TypeError, ValueError, OverflowError):   # 1e999 arrives as infinity
        return fallback


def _pct(value):
    """Vertical position as % of frame height (5..95); None = layout default."""
    if value is None or value == "" or value == "auto":
        return None
    try:
        return max(5.0, min(95.0, round(float(value), 1)))
    except (TypeError, ValueError):
        return None


def _pick(value, allowed, fallback):
    return value if value in allowed else fallback


def _section(raw, key):
    value = raw.get(key)
    return value if isinstance(value, dict) else {}


def _clean_cap(c):
    return {
        "show": bool(c.get("show", True)),
        "anim": _pick(c.get("anim"), ANIMS, _CAP["anim"]),
        "font": _pick(c.get("font"), FONTS, _CAP["font"]),
        "color": _hex(c.get("color"), _CAP["color"]),
        "hi": _hex(c.get("hi"), _CAP["hi"]),
        # Keyword colour defaults to the caption colour when unusable.
        "key": _hex(c.get("key"), _hex(c.get("color"), _CAP["key"])),
        "outline": _num(c.get("outline"), 0, 14, _CAP["outline"]),
        "shadow": bool(c.get("shadow")),
        "size": _num(c.get("size"), 60, 200, _CAP["size"]),
        "per": _num(c.get("per"), 1, 5, _CAP["per"]),
        "upper": bool(c.get("upper", _CAP["upper"])),
        "pop": _num(c.get("pop"), 100, 120, _CAP["pop"]),
        "y": _pct(c.get("y")),
        "bg": bool(c.get("bg")),
        "bgc": _hex(c.get("bgc"), _CAP["bgc"]),
    }


def _clean_hook(h):
    has_box = bool(h.get("bg", True))
    return {
        "show": bool(h.get("show", True)),
        "y": _pct(h.get("y")),
        "font": _pick(h.get("font"), FONTS, _HOOK["font"]),
        "color": _hex(h.get("color"), _HOOK["color"]),
        "bg": has_box,
        "bgc": _hex(h.get("bgc"), _HOOK["bgc"]),
        # Letter outline: unnecessary over a box, needed without one.
        "outline": _num(h.get("outline"), 0, 14, 0 if has_box else 6),
        "size": _num(h.get("size"), 60, 160, 96),
        "upper": bool(h.get("upper")),
        "in": _pick(h.get("in"), HOOK_IN, "fade"),
        "out": _pick(h.get("out"), HOOK_OUT, "none"),   # none = stays all clip
        "after": _num(h.get("after"), 2, 15, 4),        # seconds before exit
        "speed": _pick(h.get("speed"), HOOK_SPEEDS, "quick"),
        "align": _pick(h.get("align"), ALIGNS, "center"),
        "rot": _num(h.get("rot"), -10, 10, 0),          # sticker tilt, degrees
        # Corner radius; None keeps the renderer's usual rounding.
        "r": None if h.get("r") in (None, "") else _num(h.get("r"), 0, 60, 26),
    }


def _cam(value):
    """Streamer-cam box {x,y,w,h} as % of the 9:16 frame, kept in-frame."""
    if not isinstance(value, dict):
        return None
    try:
        w = max(15.0, min(100.0, float(value["w"])))
        h = max(8.0, min(100.0, float(value["h"])))
        x = max(0.0, min(100.0 - w, float(value["x"])))
        y = max(0.0, min(100.0 - h, float(value["y"])))
    except (KeyError, TypeError, ValueError):
        return None
    return {"x": round(x, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1)}


def clean_look(raw) -> dict:
    """Return a fully-valid look; anything missing/broken uses Bounce values."""
    from . import facecam

    raw = raw if isinstance(raw, dict) else {}
    layout = _pick(raw.get("layout"), LAYOUTS, "blur")

    style = _section(raw, "cam_style")
    cam_style = {
        "r": _num(style.get("r"), 0, 50, 0),      # corner radius, % of short side
        "bw": _num(style.get("bw"), 0, 24, 0),    # border width
        "bc": _hex(style.get("bc"), "FFFFFF"),    # border colour
    }

    # A flat backdrop colour only applies to layouts that show a backdrop.
    fill = None
    if raw.get("fill") and layout in ("blur", "zoom"):
        fill = _hex(raw.get("fill"), "") or None

    return {
        "cap": _clean_cap(_section(raw, "cap")),
        "hook": _clean_hook(_section(raw, "hook")),
        # Podcast split positions people itself; no manual cam box.
        "cam": None if layout == "podcast" else _cam(raw.get("cam")),
        "cam_style": cam_style,
        "fill": fill,
        # Hand-drawn source regions (None = detect automatically / full frame).
        "cam_src": facecam.clean(raw.get("cam_src")),
        "game_src": facecam.clean(raw.get("game_src")),
        "layout": layout,
    }


def hook_moves(look) -> bool:
    """True when the heading animates beyond a plain fade-in."""
    hook = (look or {}).get("hook") or {}
    return hook.get("in", "fade") not in ("fade", "none") or hook.get("out", "none") != "none"


def legacy(style="bounce", layout="blur") -> dict:
    """Look equivalent to a pre-template caption style + layout."""
    return _look(LEGACY.get(style, LEGACY["bounce"]),
                 layout if layout in LAYOUTS else "blur")


def _name(value):
    cleaned = re.sub(r"[\x00-\x1f\x7f<>{}]+", " ", str(value or ""))
    return re.sub(r"\s+", " ", cleaned).strip()[:40]


# ------------------------------------------------------------------ storage

def _file():
    return config.user_dir(ctx.uid()) / "templates.json"


_OWN_ID = re.compile(r"t-[0-9a-f]{8}")


def _read() -> dict:
    uid = ctx.uid()
    cached = _mem.get(uid)
    if cached is None:
        try:
            raw = json.loads(_file().read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - unreadable file means no own templates
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        own = [
            {"id": t["id"], "name": _name(t.get("name")) or "My style",
             "look": clean_look(t.get("look"))}
            for t in (raw.get("list") or [])
            if isinstance(t, dict) and _OWN_ID.fullmatch(str(t.get("id", "")))
        ]
        cached = {"list": own[:MAX_OWN], "default": str(raw.get("default") or "")}
        _mem[uid] = cached
    return copy.deepcopy(cached)


def _write(data: dict):
    with _lock:
        path = _file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(path)
        _mem[ctx.uid()] = copy.deepcopy(data)
    ctx.bump()


# ------------------------------------------------------------------ queries

def default_id(data=None) -> str:
    data = data or _read()
    known = {t["id"] for t in data["list"]} | set(_BY_ID)
    return data["default"] if data["default"] in known else DEFAULT_ID


def get(tid):
    """Template by id (built-in or own), or None."""
    if tid in _BY_ID:
        return copy.deepcopy(_BY_ID[tid])
    if not tid or ctx.uid_or_none() is None:
        return None
    return next((t for t in _read()["list"] if t["id"] == tid), None)


def label(tid) -> str:
    found = get(tid)
    return found["name"] if found else ""


def pick(tid=None, creator=None):
    """(id, look) for new clips: explicit, else streamer's, else default."""
    for candidate in (tid, (creator or {}).get("template")):
        found = get(candidate) if candidate else None
        if found:
            return found["id"], clean_look(found["look"])
    if ctx.uid_or_none() is None:
        return DEFAULT_ID, clean_look(_BY_ID[DEFAULT_ID]["look"])
    chosen = default_id()
    return chosen, clean_look(get(chosen)["look"])


def all_templates() -> dict:
    """Payload for the Templates page and every template picker."""
    from . import render  # deferred: render imports this module

    data = _read()

    def with_hq(template):
        return dict(template, hq=render.needed_height(template["look"]) > 1080)

    return {
        "builtin": [with_hq(dict(t, builtin=True)) for t in copy.deepcopy(BUILTIN)],
        "own": [with_hq(t) for t in data["list"]],
        "default": default_id(data),
        "fonts": dict(FONTS),
        "anims": ANIMS,
        "layouts": LAYOUT_NAMES,
        # Per-font metrics so the browser preview matches rendered clips.
        "em": {n: round(render._Font.get(n).em(1), 4) for n in FONTS},
        "hk": {n: round(render.hook_scale(n), 4) for n in FONTS},
        "sample_cam": _sample_cam_quiet(),
        "sample_v": sample_v(),
    }


# ------------------------------------------------------------------ editing

def add(data: dict) -> dict:
    stored = _read()
    if len(stored["list"]) >= MAX_OWN:
        raise ValueError(f"You can keep up to {MAX_OWN} styles. Delete one to make room.")
    template = {
        "id": "t-" + secrets.token_hex(4),
        "name": _name(data.get("name")) or "My style",
        "look": clean_look(data.get("look")),
    }
    stored["list"].append(template)
    if data.get("default"):
        stored["default"] = template["id"]
    _write(stored)
    return template


def _own_index(stored, tid):
    return next((i for i, t in enumerate(stored["list"]) if t["id"] == tid), None)


def edit(tid: str, data: dict) -> dict:
    stored = _read()
    index = _own_index(stored, tid)
    if index is None:
        raise KeyError("No such template")
    template = stored["list"][index]
    if "name" in data:
        template["name"] = _name(data["name"]) or template["name"]
    if "look" in data:
        template["look"] = clean_look(data["look"])
    _write(stored)
    return template


def drop(tid: str):
    stored = _read()
    if _own_index(stored, tid) is None:
        raise KeyError("No such template")
    stored["list"] = [t for t in stored["list"] if t["id"] != tid]
    if stored["default"] == tid:
        stored["default"] = ""
    _write(stored)


def set_default(tid: str):
    if not get(tid):
        raise KeyError("No such template")
    stored = _read()
    stored["default"] = tid
    _write(stored)


def for_legacy(style, layout) -> str:
    """Template id reproducing an old style/layout pair.

    Reuses a built-in when one matches; otherwise creates (once) an own
    template with that exact look and reuses it thereafter.
    """
    style = style if style in LEGACY else "bounce"
    layout = layout if layout in LAYOUTS else "blur"
    if layout == "blur":
        return "b-" + style
    if (style, layout) == ("hype", "crop"):
        return "b-full"

    look = clean_look(legacy(style, layout))
    stored = _read()
    existing = next((t for t in stored["list"] if t["look"] == look), None)
    if existing:
        return existing["id"]
    if len(stored["list"]) >= MAX_OWN:
        return "b-" + style
    return add({"name": f"{LEGACY_NAMES[style]} · {LAYOUT_NAMES[layout]}",
                "look": look})["id"]


# ------------------------------------------------------- style preview media

def _job_sources(job) -> list:
    """Files preview footage can be cut from, best first.

    Whole source, then finished clips' footage (newest first), then the
    largest recording segments. A recording still in progress contributes
    only finished clips: segments being written decode as broken video.
    """
    candidates = [job.get("source_path")]
    candidates += [c.get("src") for c in reversed(job.get("clips") or [])
                   if c.get("status") == "done"]
    if job.get("dir") and job.get("status") != "live":
        buffer_dir = Path(job["dir"]) / "buffer"
        if buffer_dir.is_dir():
            segments = sorted(buffer_dir.glob("*.ts"),
                              key=lambda p: -p.stat().st_size)[:4]
            candidates += [str(p) for p in segments]
    return [x for x in candidates if x and Path(x).is_file()]


def _picked() -> str:
    marker = config.user_dir(ctx.uid()) / "style-sample-pick.txt"
    return marker.read_text(encoding="utf-8").strip() if marker.is_file() else ""


def sample_videos() -> list:
    """Account videos/recordings usable for previews, newest first (max 40)."""
    from . import creators, jobs

    picked = _picked()
    listing = []
    for job in jobs.list_jobs():
        if not _job_sources(job):
            continue
        creator = creators.get(job["creator"]) if job.get("creator") else None
        if job.get("thumbUrl"):
            thumb = job["thumbUrl"]
        elif job.get("thumb"):
            thumb = f"/media/{job['id']}/thumb.jpg"
        else:
            thumb = f"/api/templates/videos/{job['id']}/thumb.jpg"
        listing.append({
            "id": job["id"],
            "title": job.get("title") or (job.get("source") or {}).get("name") or "Video",
            "kind": job.get("kind"),
            "streamer": creator["name"] if creator else "",
            "created": job.get("created"),
            "picked": job["id"] == picked,
            "live": job.get("status") == "live",
            "thumb": thumb,
        })
        if len(listing) >= 40:
            break
    return listing


def _run_ffmpeg(args, timeout=60, check=False):
    from . import media
    return subprocess.run(["ffmpeg", "-y", "-v", "error", *args],
                          capture_output=True, timeout=timeout,
                          creationflags=media.NO_WINDOW, check=check)


def video_thumb(job_id: str):
    """Thumbnail for a preview-list video, generated once; or None."""
    from . import jobs

    job = next((j for j in jobs.list_jobs() if j["id"] == job_id), None)
    if not job:
        return None
    out = Path(job["dir"]) / "style-thumb.jpg"
    if out.is_file():
        return out
    for src in _job_sources(job)[:3]:
        _run_ffmpeg(["-ss", "1", "-i", src, "-frames:v", "1",
                     "-vf", "scale=480:-2", "-q:v", "5", str(out)])
        if out.is_file() and out.stat().st_size > 1000:
            return out
    return None


def pick_sample(job_id: str):
    """Use this video for style previews from now on; rebuild immediately."""
    from . import jobs

    job = next((j for j in jobs.list_jobs() if j["id"] == job_id), None)
    if not job or not _job_sources(job):
        raise KeyError("That video can't be used for previews.")
    user_dir = config.user_dir(ctx.uid())
    (user_dir / "style-sample-pick.txt").write_text(job_id, encoding="utf-8")
    for name in ("style-sample.txt", "style-sample-cam.json"):
        (user_dir / name).unlink(missing_ok=True)
    sample()
    return sample_cam()


def sample_v() -> int:
    """Preview version stamp; changes whenever the preview video does."""
    video = config.user_dir(ctx.uid()) / "style-sample.mp4"
    return int(video.stat().st_mtime) if video.is_file() else 0


def _probe_duration(path):
    from . import media
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=30,
            creationflags=media.NO_WINDOW)
        return float(result.stdout.strip() or 0)
    except (ValueError, subprocess.SubprocessError, OSError):
        return None


def _sample_candidates(jobs):
    picked = _picked()
    candidates = []
    for job in jobs.list_jobs():
        if job["id"] == picked:
            candidates = _job_sources(job) + candidates
        else:
            candidates += _job_sources(job)[:2]
        if len(candidates) >= 12 and not picked:
            break
    return list(dict.fromkeys(candidates))[:12]


def sample() -> tuple:
    """(video, poster) the style previews play.

    Ten silent seconds from the picked (else newest) account video, so
    styles are previewed on real footage; animated colours when the
    account has no video yet. Cached on disk with a blurred poster
    (style-sample-blur.jpg) used as the backdrop fill. Regenerated only
    when its source disappears, or real footage replaces the colours.
    """
    from . import jobs

    user_dir = config.user_dir(ctx.uid())
    user_dir.mkdir(parents=True, exist_ok=True)
    mp4 = user_dir / "style-sample.mp4"
    jpg = user_dir / "style-sample.jpg"
    marker = user_dir / "style-sample.txt"
    blur = user_dir / "style-sample-blur.jpg"

    candidates = _sample_candidates(jobs)

    if (mp4.is_file() and mp4.stat().st_size > 20000
            and jpg.is_file() and blur.is_file() and marker.is_file()):
        was = marker.read_text(encoding="utf-8")
        still_valid = ((was == "colours" and not candidates)
                       or (was != "colours" and Path(was).is_file()))
        if still_valid:
            return mp4, jpg

    tmp = user_dir / "style-sample.tmp.mp4"

    def encode(input_args):
        _run_ffmpeg([*input_args, "-an",
                     "-vf", "scale=640:360:force_original_aspect_ratio=increase,crop=640:360,fps=24",
                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                     "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp)],
                    timeout=120)
        return tmp.is_file() and tmp.stat().st_size > 20000

    source_key = None
    for src in candidates:
        duration = _probe_duration(src)
        if duration is None or duration < 3:
            continue
        if duration > SAMPLE_SECONDS + 2:
            start = max(0.0, min(duration * 0.3, duration - SAMPLE_SECONDS - 1))
        else:
            start = 0.0
        if encode(["-ss", f"{start:.1f}", "-t", str(SAMPLE_SECONDS), "-i", src]):
            source_key = src
            break

    if source_key is None:
        gradient = ("gradients=s=640x360:c0=0x5B3B2C:c1=0xC26A3A:"
                    f"c2=0x3A5A6B:c3=0xFF8B33:speed=0.03:d={SAMPLE_SECONDS}")
        if not encode(["-f", "lavfi", "-i", gradient]):
            raise RuntimeError("Couldn't make the style preview video")
        source_key = "colours"

    tmp.replace(mp4)
    _run_ffmpeg(["-ss", "0", "-i", str(mp4), "-frames:v", "1",
                 "-q:v", "4", str(jpg)], check=True)
    _run_ffmpeg(["-i", str(jpg),
                 "-vf", "scale=96:54,boxblur=6:2,eq=brightness=-0.14:saturation=1.15,scale=320:180",
                 "-q:v", "5", str(blur)], check=True)
    marker.write_text(source_key, encoding="utf-8")
    (user_dir / "style-sample-cam.json").unlink(missing_ok=True)
    return mp4, jpg


def _sample_cam_quiet():
    """Cached preview cam position only; never triggers detection."""
    cache = config.user_dir(ctx.uid()) / "style-sample-cam.json"
    try:
        if cache.is_file():
            return json.loads(cache.read_text(encoding="utf-8")).get("cam")
    except Exception:  # noqa: BLE001
        pass
    return None


def sample_cam():
    """Streamer-cam position in the preview video, or None (cached)."""
    from . import facecam

    user_dir = config.user_dir(ctx.uid())
    cache = user_dir / "style-sample-cam.json"
    mp4 = user_dir / "style-sample.mp4"
    if cache.is_file():
        try:
            return json.loads(cache.read_text(encoding="utf-8")).get("cam")
        except Exception:  # noqa: BLE001
            pass
    if not mp4.is_file():
        return None
    marker = user_dir / "style-sample.txt"
    source = marker.read_text(encoding="utf-8") if marker.is_file() else ""
    # Detect on the full-resolution original; the preview is too small.
    probe = source if source != "colours" and Path(source).is_file() else mp4
    try:
        cam = facecam.find([probe], 12)
    except Exception:  # noqa: BLE001
        cam = None
    cache.write_text(json.dumps({"cam": cam}), encoding="utf-8")
    return cam
