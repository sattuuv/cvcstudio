"""The clip Studio: post-editing a finished clip on the server.

Supported work: background music (uploaded or from the bundled library),
timed sound effects, picture effects (zoom punch-ins, shake, flash),
speed changes, cuts, moved pieces, text layers, pictures, a colour
look, own-volume and framing. Settings live on the clip under
``"studio"``; the untouched clip is kept beside it as ``<id>.base.mp4``
so Studio work can be revised, removed, or re-applied after re-render.

Two clocks matter:

* the *source clock* — cuts, speed changes and gaps, measured on the
  plain clip;
* the *output clock* — text, sounds, zooms/shakes/flashes and music,
  measured on the finished clip as the Studio timeline displays it.

``range`` selects the slice of the output timeline that is exported.
With ``over`` set, captions/heading/pictures/logo are drawn by the
Studio itself, on the output clock, over the caption-free picture
layer (``<id>-raw.mp4``); moving source pieces then never moves them.
"""

import json
import re
import secrets
import shutil
import subprocess
from pathlib import Path

from . import media

MUSIC_MAX_MB = 40
MUSIC_TYPES = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus", ".flac", ".webm"}
IMG_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
IMG_MAX_MB = 15

LIB = Path(__file__).resolve().parent / "library"
FX = ("zoom", "shake", "flash", "slow", "fast")
SPEED = {"slow": 0.5, "fast": 1.5}
TMAX = 900.0                       # furthest point on the output clock

# Colour looks: ffmpeg filter chains (the web preview mirrors these).
LOOKS = {
    "none": "",
    "warm": "colorbalance=rs=.08:gs=.02:bs=-.08:rm=.06:bm=-.06,eq=saturation=1.12",
    "cool": "colorbalance=rs=-.06:bs=.08:rm=-.04:bm=.06,eq=saturation=1.05",
    "bw": "hue=s=0,eq=contrast=1.08",
    "vivid": "eq=saturation=1.45:contrast=1.06",
    "vintage": "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131,eq=saturation=.85:contrast=.95",
    "punchy": "eq=contrast=1.18:saturation=1.2:brightness=-.02",
}

# Setting keys that ``shift`` re-times when a clip is re-trimmed.
SETTINGS = ("music", "sounds", "effects", "look", "cuts", "frame", "own",
            "texts", "gaps", "range", "over", "words", "hook", "images")


def _num(value, lo, hi, fallback):
    """Clamp ``value`` into [lo, hi] as a float; NaN/junk -> fallback."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return max(lo, min(hi, number)) if number == number else fallback


def _rounded(value, lo, hi, fallback, places=2):
    return round(_num(value, lo, hi, fallback), places)


def _rows(raw, key, limit):
    value = raw.get(key)
    return value[:limit] if isinstance(value, list) else []


def _squash(value, limit):
    return " ".join(str(value).split())[:limit]


# ------------------------------------------------------------------- library

def library() -> dict:
    """Bundled CC0 music/sound catalogue (studio/library/library.json)."""
    try:
        return json.loads((LIB / "library.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"music": [], "sounds": []}


def lib_item(kind, iid):
    return next((x for x in library().get(kind, []) if x["id"] == iid), None)


def lib_file(kind, iid):
    item = lib_item(kind, iid)
    path = LIB / item["file"] if item else None
    return path if path and path.is_file() else None


# ------------------------------------------------------------------ cleaning

def _clean_music(raw, clip):
    music = raw.get("music")
    stored = clip.get("studio") or {}
    # Settings only count while a track is actually attached to the clip.
    if not isinstance(music, dict):
        return None
    if not (stored.get("music_file") or stored.get("music_lib")):
        return None
    return {
        "vol": round(_num(music.get("vol"), 0, 100, 35)),
        "duck": round(_num(music.get("duck"), 0, 100, 100)),
        "at": _rounded(music.get("at"), 0, 1800, 0, 1),
        "fade_in": _rounded(music.get("fade_in"), 0, 5, 0.5, 1),
        "fade_out": _rounded(music.get("fade_out"), 0, 5, 1.5, 1),
    }


def _clean_sounds(raw):
    sounds = [
        {"id": str(s["id"]),
         "at": _rounded(s.get("at"), 0, TMAX, 0),
         "vol": round(_num(s.get("vol"), 0, 150, 100))}
        for s in _rows(raw, "sounds", 30)
        if isinstance(s, dict) and lib_item("sounds", str(s.get("id", "")))
    ]
    return sorted(sounds, key=lambda s: s["at"])


def _clean_effects(raw, dur):
    effects = []
    for entry in _rows(raw, "effects", 20):
        if not isinstance(entry, dict) or entry.get("kind") not in FX:
            continue
        # Speed changes live on the source clock; the rest on output time.
        limit = dur if entry["kind"] in SPEED else TMAX
        at = _rounded(entry.get("at"), 0, limit - 0.2, 0)
        span_cap = min(10.0 if entry["kind"] in SPEED else 120.0, limit - at)
        item = {"kind": entry["kind"], "at": at,
                "dur": _rounded(entry.get("dur"), 0.2, span_cap, 1.0)}
        if entry["kind"] == "zoom":
            item["amt"] = round(_num(entry.get("amt"), 5, 60, 20))
        effects.append(item)

    # Speed changes may not overlap: each starts no earlier than the
    # previous one ends, and is trimmed to the clip.
    effects.sort(key=lambda e: e["at"])
    speed_end = 0.0
    for effect in effects:
        if effect["kind"] not in SPEED:
            continue
        if effect["at"] < speed_end:
            effect["at"] = round(speed_end, 2)
        effect["dur"] = round(max(0.2, min(effect["dur"], dur - effect["at"])), 2)
        speed_end = effect["at"] + effect["dur"]
    return [e for e in effects
            if e["kind"] not in SPEED or e["at"] < dur - 0.1]


def _clean_cuts(raw, dur):
    spans = []
    for cut in _rows(raw, "cuts", 40):
        if isinstance(cut, (list, tuple)) and len(cut) == 2:
            start, end = sorted((_num(cut[0], 0, dur, 0),
                                 _num(cut[1], 0, dur, 0)))
            if end - start >= 0.05:
                spans.append([round(start, 2), round(end, 2)])
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    # Never cut away (nearly) the whole clip.
    if merged and sum(b - a for a, b in merged) < dur - 1:
        return merged
    return []


def _clean_texts(raw):
    from . import templates

    texts = []
    for entry in _rows(raw, "texts", 12):
        if not isinstance(entry, dict) or not str(entry.get("text", "")).strip():
            continue
        at = _rounded(entry.get("at"), 0, TMAX - 0.3, 0)
        style = templates.clean_look({"hook": entry})["hook"]
        texts.append({
            "text": _squash(entry["text"], 80),
            "at": at,
            "dur": _rounded(entry.get("dur"), 0.3, TMAX - at, 3),
            "y": _rounded(entry.get("y"), 5, 95, 50, 1),
            "x": _rounded(entry.get("x"), 5, 95, 50, 1),
            **{k: style[k] for k in ("font", "color", "bg", "bgc", "outline",
                                     "size", "upper", "in", "out", "speed")},
        })
    return texts


def _clean_gaps(raw, dur):
    """Pieces moved later: [source-clock start, gap seconds before it]."""
    gaps = []
    for gap in _rows(raw, "gaps", 40):
        if isinstance(gap, (list, tuple)) and len(gap) == 2:
            at = _rounded(gap[0], 0, dur, 0)
            size = _rounded(gap[1], 0, 600, 0)
            if size >= 0.05 and all(abs(at - seen) > 0.02 for seen, _ in gaps):
                gaps.append([at, size])
    return sorted(gaps)


def _clean_range(raw):
    value = raw.get("range")
    if isinstance(value, (list, tuple)) and len(value) == 2:
        start, end = sorted((_num(value[0], 0, TMAX, 0),
                             _num(value[1], 0, TMAX, 0)))
        if end - start >= 0.5:
            return [round(start, 2), round(end, 2)]
    return None


def _clean_over(raw):
    """Studio-drawn captions/heading payload, or None when not in over mode."""
    if not raw.get("over") or not isinstance(raw.get("words"), list):
        return None
    words = []
    for word in raw["words"][:3000]:
        if isinstance(word, dict) and str(word.get("w", "")).strip():
            start = _rounded(word.get("s"), 0, TMAX, 0, 3)
            words.append({
                "w": _squash(word["w"], 40),
                "s": start,
                "e": _rounded(word.get("e"), start + 0.02, TMAX, start + 0.3, 3),
            })
    hook = raw.get("hook") if isinstance(raw.get("hook"), dict) else {}
    return {
        "over": True,
        "words": sorted(words, key=lambda w: w["s"]),
        "hook": {
            "text": _squash(hook.get("text", ""), 60),
            "at": _rounded(hook.get("at"), 0, TMAX, 0),
            "after": _rounded(hook.get("after"), 0.5, 120, 4, 1),
        },
    }


def _clean_images(raw, clip):
    # Only this clip's own uploads, plus the campaign-logo placeholder.
    own_upload = re.compile(
        re.escape(str(clip.get("id", "")))
        + r"\.img-[a-z0-9]{6,16}\.(png|jpe?g|webp|gif)")
    images = []
    for entry in _rows(raw, "images", 12):
        name = str(entry.get("file", "")) if isinstance(entry, dict) else ""
        if name != "campaign" and not own_upload.fullmatch(name):
            continue
        at = _rounded(entry.get("at"), 0, TMAX - 0.2, 0)
        images.append({
            "file": name,
            "at": at,
            "dur": _rounded(entry.get("dur"), 0.2, TMAX - at, 3),
            "x": _rounded(entry.get("x"), -50, 150, 50),
            "y": _rounded(entry.get("y"), -50, 150, 50),
            "w": _rounded(entry.get("w"), 2, 300, 30),
        })
    return images


def clean(raw, clip, dur=None) -> dict:
    """Validate Studio settings: defaults filled, times kept in-clip.

    Empty/default sections are omitted entirely, so ``{}`` means the
    plain clip. Key order matches the historical stored format.
    """
    raw = raw if isinstance(raw, dict) else {}
    if not dur:
        dur = max(0.5, float(clip.get("end", 0)) - float(clip.get("start", 0)))

    out = {}
    if (music := _clean_music(raw, clip)) is not None:
        out["music"] = music
    if sounds := _clean_sounds(raw):
        out["sounds"] = sounds
    if effects := _clean_effects(raw, dur):
        out["effects"] = effects
    if raw.get("look") in LOOKS and raw.get("look") != "none":
        out["look"] = raw["look"]
    if cuts := _clean_cuts(raw, dur):
        out["cuts"] = cuts
    if texts := _clean_texts(raw):
        out["texts"] = texts
    if gaps := _clean_gaps(raw, dur):
        out["gaps"] = gaps
    if (export_range := _clean_range(raw)) is not None:
        out["range"] = export_range
    if (over := _clean_over(raw)) is not None:
        out.update(over)
    if images := _clean_images(raw, clip):
        out["images"] = images

    own = raw.get("own") if isinstance(raw.get("own"), dict) else None
    if own and round(_num(own.get("vol"), 0, 150, 100)) != 100:
        out["own"] = {"vol": round(_num(own.get("vol"), 0, 150, 100))}

    frame = raw.get("frame") if isinstance(raw.get("frame"), dict) else None
    if frame:
        reframed = {
            "s": _rounded(frame.get("s"), 1, 3, 1, 3),
            "x": _rounded(frame.get("x"), -1, 1, 0, 3),
            "y": _rounded(frame.get("y"), -1, 1, 0, 3),
        }
        if reframed["s"] > 1.001:
            out["frame"] = reframed
    return out


def shift(clip, d, dur) -> dict:
    """Re-time Studio work after the clip window moves by ``d`` seconds.

    A start ``d`` seconds later moves everything ``d`` earlier; work
    falling before the new start is dropped/truncated, and nothing is
    allowed past the new end (enforced by re-cleaning against ``dur``).
    """
    stored = dict(clip.get("studio") or {})
    raw = {k: json.loads(json.dumps(stored[k])) for k in SETTINGS if k in stored}

    def moved(item):
        start = item["at"] - d
        item["dur"] = item.get("dur", 0) + min(0.0, start)
        item["at"] = max(0.0, start)
        return item

    for key in ("texts", "images", "effects"):
        raw[key] = [moved(x) for x in raw.get(key) or []
                    if x["at"] + x.get("dur", 0) - d > 0.3]
    raw["sounds"] = [dict(x, at=x["at"] - d) for x in raw.get("sounds") or []
                     if x["at"] - d >= 0]
    raw["words"] = [dict(w, s=max(0.0, w["s"] - d), e=w["e"] - d)
                    for w in raw.get("words") or [] if w["e"] - d > 0.05]
    if raw.get("hook"):
        raw["hook"] = dict(raw["hook"],
                           at=max(0.0, raw["hook"].get("at", 0) - d))
    raw["cuts"] = [[max(0.0, a - d), b - d]
                   for a, b in raw.get("cuts") or [] if b - d > 0]
    raw["gaps"] = [[a - d, g] for a, g in raw.get("gaps") or [] if a - d >= 0]
    if raw.get("range"):
        start, end = raw["range"][0] - d, raw["range"][1] - d
        raw["range"] = [max(0.0, start), end] if end - max(0.0, start) >= 1 else None

    for key in SETTINGS:
        stored.pop(key, None)
    stored.update(clean(raw, clip, dur))
    return stored


# --------------------------------------------------------------------- files

def _dir(job) -> Path:
    return Path(job["dir"]) / "clips"


def base(job, clip) -> Path:
    return _dir(job) / f"{clip['id']}.base.mp4"


def music_file(job, clip):
    stored = clip.get("studio") or {}
    if stored.get("music_lib"):
        return lib_file("music", stored["music_lib"])
    name = stored.get("music_file")
    path = _dir(job) / name if name else None
    return path if path and path.is_file() else None


def _probe(path, args):
    try:
        result = subprocess.run(["ffprobe", "-v", "error", *args, str(path)],
                                capture_output=True, text=True, timeout=30,
                                creationflags=media.NO_WINDOW)
        return result.stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return ""


def probe_audio(path: Path) -> float:
    """Duration of a readable audio file, else 0."""
    text = _probe(path, ["-select_streams", "a:0",
                         "-show_entries", "format=duration", "-of", "csv=p=0"])
    try:
        return float(text or 0)
    except ValueError:
        return 0.0


def _dur(path: Path, fallback):
    text = _probe(path, ["-show_entries", "format=duration", "-of", "csv=p=0"])
    try:
        return float(text)
    except ValueError:
        return fallback


def _drop_upload(job, clip):
    stored = clip.get("studio") or {}
    if stored.get("music_file"):
        (_dir(job) / stored["music_file"]).unlink(missing_ok=True)


def put_music(job, clip, tmp: Path, name: str) -> dict:
    """Attach an uploaded song, replacing (and deleting) any previous one."""
    duration = probe_audio(tmp)
    if duration < 1:
        raise ValueError("That file has no sound ClipVault Studio can read. Try an MP3 or M4A.")
    ext = Path(name or "").suffix.lower()
    if ext not in MUSIC_TYPES:
        ext = ".mp3"
    dst = _dir(job) / f"{clip['id']}.music{ext}"
    _drop_upload(job, clip)
    shutil.move(str(tmp), dst)

    stored = dict(clip.get("studio") or {})
    stored.pop("music_lib", None)
    stored.update(music_file=dst.name,
                  music_name=(Path(name or "song").stem or "song")[:60],
                  music_dur=round(duration, 2))
    clip["studio"] = stored
    return stored


def use_library_music(job, clip, iid) -> dict:
    """Attach a library track, deleting any uploaded song it replaces."""
    item = lib_item("music", iid)
    path = lib_file("music", iid)
    if not item or not path:
        raise ValueError("That track isn't in the library.")
    _drop_upload(job, clip)
    stored = dict(clip.get("studio") or {})
    stored.pop("music_file", None)
    stored.update(music_lib=iid, music_name=item["name"],
                  music_dur=item.get("dur") or probe_audio(path))
    clip["studio"] = stored
    return stored


def drop_music(job, clip):
    _drop_upload(job, clip)
    stored = dict(clip.get("studio") or {})
    for key in ("music_file", "music_lib", "music_name", "music_dur", "music"):
        stored.pop(key, None)
    clip["studio"] = stored


def has_work(clip) -> bool:
    stored = clip.get("studio") or {}
    return any(stored.get(key) for key in
               ("music", "sounds", "effects", "look", "cuts", "frame",
                "own", "texts", "gaps", "range", "over", "images"))


def files_of(clip) -> list:
    """Studio-owned files belonging to a clip (deleted with it)."""
    stored = clip.get("studio") or {}
    names = [f"{clip['id']}.base.mp4"]
    if stored.get("music_file"):
        names.append(stored["music_file"])
    names += [im["file"] for im in stored.get("images") or []
              if im.get("file") != "campaign"]
    return names


def put_image(job, clip, tmp: Path, name: str) -> str:
    """Store an uploaded Studio picture beside the clip; return its name."""
    ext = Path(name or "").suffix.lower()
    if ext not in IMG_TYPES:
        raise ValueError("That isn't a picture ClipVault Studio can use. Try a PNG, JPG, WebP or GIF.")
    try:
        from PIL import Image
        with Image.open(tmp) as image:
            image.verify()
    except Exception:  # noqa: BLE001
        raise ValueError("That picture can't be read. Try another one.")
    suffix = ".jpg" if ext == ".jpeg" else ext
    dst = _dir(job) / f"{clip['id']}.img-{secrets.token_hex(5)}{suffix}"
    shutil.move(str(tmp), dst)
    return dst.name


# ------------------------------------------------------------------ timeline

def timeline(effects, dur, cuts=(), gaps=()):
    """Ordered output segments.

    Each segment is ``(from, to, speed)`` on the source clock with cut
    stretches omitted; a gap before a moved piece is ``(None, seconds,
    0)``. Always returns at least the whole clip.
    """
    gap_at = {round(a, 2): s for a, s in gaps or []}

    # Kept stretches: [0, dur] minus the cuts.
    kept_spans, cursor = [], 0.0
    for start, end in sorted(cuts or []):
        if start > cursor + 0.01:
            kept_spans.append((cursor, min(start, dur)))
        cursor = max(cursor, end)
    if dur > cursor + 0.01:
        kept_spans.append((cursor, dur))

    # A moved piece must start its own segment so its gap can precede it.
    pieces = []
    for start, end in kept_spans:
        for split_at in sorted(a for a in gap_at if start + 0.03 < a < end - 0.03):
            pieces.append((start, split_at))
            start = split_at
        pieces.append((start, end))

    speeds = sorted((e for e in effects or [] if e["kind"] in SPEED),
                    key=lambda e: e["at"])
    segments = []
    for start, end in pieces:
        gap = next((s for a, s in gap_at.items() if abs(a - start) <= 0.03), 0)
        if gap >= 0.05:
            segments.append((None, gap, 0))
        cursor = start
        for effect in speeds:
            seg_from = max(cursor, effect["at"])
            seg_to = min(end, effect["at"] + effect["dur"])
            if seg_to - seg_from < 0.1:
                continue
            if seg_from > cursor + 0.01:
                segments.append((cursor, seg_from, 1.0))
            segments.append((seg_from, seg_to, SPEED[effect["kind"]]))
            cursor = seg_to
        if end > cursor + 0.01:
            segments.append((cursor, end, 1.0))
    return segments or [(0.0, dur, 1.0)]


def length(segs) -> float:
    return sum(b if a is None else (b - a) / k for a, b, k in segs)


def out_time(segs, x):
    """Map a source-clock moment to the output clock.

    A moment inside a cut stretch lands where playback resumes.
    """
    elapsed = 0.0
    for start, end, speed in segs:
        if start is None:
            elapsed += end
            continue
        if x < start:
            return elapsed
        if x <= end:
            return elapsed + (x - start) / speed
        elapsed += (end - start) / speed
    return elapsed


def kept(segs, x) -> bool:
    return any(a is not None and a - 0.01 <= x <= b + 0.01
               for a, b, _speed in segs)


# --------------------------------------------------------------- filter graph

def _segment_parts(segs, dur, size, bg):
    """Filter parts assembling the timeline; returns (parts, v_label, a_label)."""
    plain = (len(segs) == 1 and segs[0][0] is not None
             and segs[0][2] == 1.0 and segs[0][0] <= 0.01
             and segs[0][1] >= dur - 0.01)
    if plain:
        return [], "[0:v]", "[0:a]"

    width, height = size
    real = [i for i, seg in enumerate(segs) if seg[0] is not None]
    parts = []
    if real:
        parts.append(f"[0:v]split={len(real)}" + "".join(f"[vs{i}]" for i in real))
        parts.append(f"[0:a]asplit={len(real)}" + "".join(f"[as{i}]" for i in real))
    for i, (start, end, speed) in enumerate(segs):
        if start is None:      # gap: flat background colour, silence
            parts.append(f"color=c=0x{bg}:s={width}x{height}:r=30:d={end:.3f},format=yuv420p,setsar=1[v{i}]")
            parts.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={end:.3f},aformat=sample_rates=48000:channel_layouts=stereo[a{i}]")
            continue
        parts.append(f"[vs{i}]trim=start={start:.3f}:end={end:.3f},setpts=(PTS-STARTPTS)/{speed},fps=30,format=yuv420p,setsar=1[v{i}]")
        parts.append(f"[as{i}]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS,atempo={speed},aformat=sample_rates=48000:channel_layouts=stereo[a{i}]")
    count = len(segs)
    parts.append("".join(f"[v{i}][a{i}]" for i in range(count))
                 + f"concat=n={count}:v=1:a=1[vc][ac]")
    return parts, "[vc]", "[ac]"


def _picture_chain(st, total, size):
    """Video filter list (frame, zoom/shake, flash, look) + over-frame part."""
    width, height = size
    effects = []
    for entry in st.get("effects") or []:
        if entry["kind"] in SPEED:
            continue
        span = dict(entry, a=entry["at"], b=min(total, entry["at"] + entry["dur"]))
        if span["b"] - span["a"] >= 0.05:
            effects.append(span)
    zooms = [e for e in effects if e["kind"] == "zoom"]
    shakes = [e for e in effects if e["kind"] == "shake"]
    flashes = [e for e in effects if e["kind"] == "flash"]

    # Zoom factor over time: 1 plus each punch-in's eased contribution;
    # shaking borrows a little extra zoom so edges never show.
    zoom_terms = ["1"]
    zoom_terms += [f"{e.get('amt', 20) / 100:.3f}*clip((t-{e['a']:.3f})/0.12,0,1)*clip(({e['b']:.3f}-t)/0.18,0,1)"
                   for e in zooms]
    zoom_terms += [f"0.07*between(t,{e['a']:.3f},{e['b']:.3f})" for e in shakes]

    filters = ["fps=30,format=yuv420p"]
    frame = st.get("frame")
    if frame and frame.get("s", 1) > 1.001:
        filters.append(
            f"scale=w={2 * round(width * frame['s'] / 2)}:h={2 * round(height * frame['s'] / 2)},"
            f"crop={width}:{height}:x='(iw-{width})/2*(1+{frame['x']})':y='(ih-{height})/2*(1+{frame['y']})'")
    if len(zoom_terms) > 1:
        # zoompan evaluates per frame; its clock is `it`, not `t`.
        expr = "(" + "+".join(zoom_terms).replace("(t-", "(it-") \
            .replace("-t)", "-it)").replace("(t,", "(it,") + ")"
        shake_x = "+".join(f"22*between(it,{e['a']:.3f},{e['b']:.3f})*sin(it*71)"
                           for e in shakes) or "0"
        shake_y = "+".join(f"22*between(it,{e['a']:.3f},{e['b']:.3f})*cos(it*53)"
                           for e in shakes) or "0"
        filters.append(
            f"zoompan=z='{expr}':x='iw/2-(iw/zoom/2)+({shake_x})/zoom'"
            f":y='ih/2-(ih/zoom/2)+({shake_y})/zoom':d=1:s={width}x{height}:fps=30")
    if flashes:
        brightness = "+".join(
            f"0.55*clip(1-(t-{e['a']:.3f})/0.28,0,1)*gte(t,{e['a']:.3f})"
            for e in flashes)
        filters.append(f"eq=brightness='{brightness}':eval=frame")
    if st.get("look") and LOOKS.get(st["look"]):
        filters.append(LOOKS[st["look"]])
    return filters


def _over_frame_part(over, size):
    """(over) Place the picture at its framed size/position on its backdrop."""
    frame = over.get("frame")
    if not frame:
        return None
    width, height = size
    scaled_w = 2 * round(width * frame["s"] / 2)
    scaled_h = 2 * round(height * frame["s"] / 2)
    offset_x = round((width - scaled_w) / 2 + frame["x"] * width)
    offset_y = round((height - scaled_h) / 2 + frame["y"] * height)
    return (f"fps=30,format=yuv420p,split[fra][frc];"
            f"[fra]drawbox=x=0:y=0:w=iw:h=ih:color=0x{frame['bg']}:t=fill[frb];"
            f"[frc]scale={scaled_w}:{scaled_h},setsar=1[frf];"
            f"[frb][frf]overlay=x={offset_x}:y={offset_y}:eof_action=pass,setsar=1[vfr]")


def graph(st, dur, segs, n_in, size=(1080, 1920), texts_ass=None, bg="000000", over=None):
    """Build the ffmpeg filter graph; returns (graph, output duration).

    Input order: 0 = plain clip, then music (if any), then each sound
    effect, then (over mode) each picture/emoji. ``n_in`` flags which
    optional inputs exist (currently just ``{"music": bool}``).
    """
    over = over or {}
    total = length(segs)
    width, height = size

    parts, video, audio = _segment_parts(segs, dur, size, bg)

    over_frame = _over_frame_part(over, size)
    if over_frame:
        parts.append(video + over_frame)
        video = "[vfr]"

    filters = _picture_chain(st, total, size)
    parts.append(f"{video}{','.join(filters)}[vb]")
    last = "vb"

    # Overlays sit above picture effects: they are not zoomed or shaken.
    for i, (index, x, y, w, start, end) in enumerate(over.get("images") or []):
        parts.append(
            f"[{index}:v]scale={2 * round(width * w / 200)}:-2,format=rgba[im{i}];"
            f"[{last}][im{i}]overlay=x={round(width * x / 100)}-overlay_w/2"
            f":y={round(height * y / 100)}-overlay_h/2"
            f":enable='between(t,{start:.3f},{end:.3f})':shortest=1[vi{i}]")
        last = f"vi{i}"
    if over.get("caps"):
        parts.append(f"[{last}]ass={over['caps'][0]}:fontsdir={over['caps'][1]}[vcap]")
        last = "vcap"
    for i, (index, x, y, fade) in enumerate(over.get("emoji") or []):
        parts.append(f"[{index}:v]format=rgba,{fade}[em{i}];"
                     f"[{last}][em{i}]overlay={x}:{y}:shortest=1[ve{i}]")
        last = f"ve{i}"
    if texts_ass:
        parts.append(f"[{last}]ass={texts_ass[0]}:fontsdir={texts_ass[1]}[vtx]")
        last = "vtx"
    parts.append(f"[{last}]setsar=1[vout]")

    # Audio: own sound (ducked under music unless explicitly set), music,
    # then each effect delayed to its moment.
    music = st.get("music")
    own_vol = (st.get("own") or {}).get("vol") if st.get("own") else None
    duck = (own_vol if own_vol is not None else (music or {}).get("duck", 100)) / 100
    parts.append(f"{audio}aformat=sample_rates=48000:channel_layouts=stereo,volume={duck:.3f}[o]")
    mix = ["[o]"]
    next_input = 1

    if music and n_in.get("music"):
        fade_out = min(music["fade_out"], total / 2)
        chain = (f"[{next_input}:a]atrim=start={music['at']},asetpts=PTS-STARTPTS,"
                 f"aformat=sample_rates=48000:channel_layouts=stereo,"
                 f"volume={music['vol'] / 100:.3f}")
        if music["fade_in"]:
            chain += f",afade=t=in:d={music['fade_in']}"
        if fade_out:
            chain += f",afade=t=out:st={max(0.0, total - fade_out):.2f}:d={fade_out}"
        parts.append(chain + "[m]")
        mix.append("[m]")
        next_input += 1

    for i, sound in enumerate(st.get("sounds") or []):
        if sound["at"] >= total - 0.05:      # past the end: consume, silent
            parts.append(f"[{next_input}:a]anullsink")
        else:
            delay_ms = int(round(sound["at"] * 1000))
            parts.append(f"[{next_input}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                         f"volume={sound['vol'] / 100:.3f},adelay={delay_ms}|{delay_ms}[s{i}]")
            mix.append(f"[s{i}]")
        next_input += 1

    if len(mix) > 1:
        parts.append("".join(mix)
                     + f"amix=inputs={len(mix)}:duration=first:normalize=0,alimiter=limit=0.95[aout]")
    else:
        parts.append("[o]anull[aout]")
    return ";".join(parts), total


# -------------------------------------------------------------------- render

def _fonts_dir_arg(directory):
    import os
    from . import config
    try:
        return os.path.relpath(config.FONTS_DIR, directory).replace("\\", "/")
    except ValueError:
        # Different drive (Windows): absolute path, colon escaped for ffmpeg.
        return "'" + str(config.FONTS_DIR).replace("\\", "/").replace(":", "\\:") + "'"


def _video_size(path):
    text = _probe(path, ["-select_streams", "v:0",
                         "-show_entries", "stream=width,height", "-of", "csv=p=0"])
    try:
        width, height = text.split(",")
        return int(width), int(height)
    except ValueError:
        return 1080, 1920


def apply(job, clip, fresh=False):
    """Render the clip with its Studio work applied.

    ``fresh`` means the clip was just re-rendered, so its current file
    becomes the new plain base.
    """
    directory = _dir(job)
    out_path, base_path = directory / clip["file"], base(job, clip)
    if fresh or not base_path.is_file():
        if not out_path.is_file():
            raise RuntimeError("The clip isn't there to edit. Make it again first.")
        shutil.copyfile(out_path, base_path)

    stored = clip.get("studio") or {}
    song = music_file(job, clip) if stored.get("music") else None
    if not has_work(clip):
        shutil.copyfile(base_path, out_path)
        return

    layer_file = (clip.get("layers") or {}).get("file")
    over_on = bool(stored.get("over")) and bool(layer_file) \
        and (directory / layer_file).is_file()
    if stored.get("over") and not over_on:
        raise RuntimeError("The clip's picture for the Studio isn't ready yet. Try again in a moment.")
    source = directory / layer_file if over_on else base_path

    dur = _dur(source, clip["end"] - clip["start"])
    segs = timeline(stored.get("effects"), dur,
                    stored.get("cuts"), stored.get("gaps"))
    export_range = stored.get("range")
    if export_range and export_range[1] > length(segs) + 0.05:
        # Export runs past the last piece: pad with background.
        segs = segs + [(None, round(export_range[1] - length(segs), 3), 0)]
    bg = ((clip.get("look") or {}).get("frame") or {}).get("bg") or "000000"

    inputs = ["-i", str(source)]
    if song:
        inputs += ["-stream_loop", "-1", "-i", str(song)]
    for sound in stored.get("sounds") or []:
        inputs += ["-i", str(lib_file("sounds", sound["id"]))]

    size = _video_size(source)

    texts_ass = None
    if stored.get("texts"):
        from . import render
        ass_path = directory / f"{clip['id']}.texts.ass"
        ass_path.write_text(render.text_layers_ass(stored["texts"], lambda x: x),
                            encoding="utf-8")
        texts_ass = (ass_path.name, _fonts_dir_arg(directory))

    over, made = {}, []
    if over_on:
        over, made = _over(job, clip, stored, segs, size, directory, inputs)

    filter_graph, total = graph(stored, dur, segs, {"music": bool(song)},
                                size, texts_ass, bg, over)
    start, end = ((export_range[0], min(export_range[1], total))
                  if export_range else (0.0, total))
    if end - start < 0.3:
        start, end = 0.0, total

    tmp = out_path.with_name(out_path.stem + ".studio.mp4")
    result = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", *inputs,
         "-filter_complex", filter_graph, "-map", "[vout]", "-map", "[aout]",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
         "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
         "-movflags", "+faststart", str(tmp)],
        capture_output=True, text=True, timeout=1200,
        creationflags=media.NO_WINDOW, cwd=str(directory))

    if texts_ass:
        (directory / texts_ass[0]).unlink(missing_ok=True)
    for path in made:
        path.unlink(missing_ok=True)
    if result.returncode != 0 or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise RuntimeError("Putting the Studio's changes on the clip didn't work. Try again, or take the last change off.")
    tmp.replace(out_path)

    if clip.get("cover"):
        try:
            seek = min(1.2, end - start - 0.1, max(0.0, (end - start) / 2))
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-ss", f"{seek:.2f}",
                 "-i", str(out_path), "-frames:v", "1", "-q:v", "3",
                 str(directory / clip["cover"])],
                capture_output=True, timeout=60,
                creationflags=media.NO_WINDOW)
        except (subprocess.SubprocessError, OSError):
            pass


def _over(job, clip, st, segs, size, d, inputs):
    """Prepare over-mode layers drawn above the plain picture.

    Appends picture/emoji inputs to ``inputs`` and returns
    (graph extras, temporary files created).
    """
    from . import jobs, render, templates

    _width, height = size
    if isinstance(clip.get("look"), dict):
        look = templates.clean_look(clip["look"])
    else:
        look = templates.legacy(clip.get("style", "bounce"),
                                clip.get("layout", "blur"))
    total = length(segs)
    next_input = sum(1 for x in inputs if x == "-i")
    extras, made = {"frame": look.get("frame")}, []

    images = []
    for entry in st.get("images") or []:
        if entry["file"] == "campaign":
            logo = jobs.campaign_extras(job).get("logo") or {}
            path = Path(logo.get("path", "")) if logo else None
        else:
            path = d / entry["file"]
        if not path or not path.is_file() or entry["at"] >= total:
            continue
        ext = path.suffix.lower()
        if ext == ".gif":
            loop_args = ["-ignore_loop", "0"]
        elif ext in (".mp4", ".mov", ".webm"):
            loop_args = ["-stream_loop", "-1"]
        else:
            loop_args = ["-loop", "1"]
        inputs += loop_args + ["-i", str(path)]
        images.append((next_input, entry["x"], entry["y"], entry["w"],
                       entry["at"], min(total, entry["at"] + entry["dur"])))
        next_input += 1
    extras["images"] = images

    layers = clip.get("layers") or {}
    hook_y = int(layers.get("hook_y") or 300)
    cap_y = int(layers.get("cap_y") or 1380)
    if look["cap"]["y"] is not None:
        cap_y = int(height * look["cap"]["y"] / 100)
    if look["hook"]["y"] is not None:
        hook_y = int(height * look["hook"]["y"] / 100)

    hook = st.get("hook") or {}
    info = {"emoji": []}
    ass = render.build_ass(
        st.get("words") if look["cap"]["show"] else [],
        0.0, total, hook.get("text", ""), look["cap"],
        clip.get("highlight_words", []), hook_y, cap_y,
        note="", info=info,
        show_hook=look["hook"]["show"] and bool(hook.get("text")),
        hook_look={**look["hook"],
                   "after": hook.get("after", look["hook"].get("after", 4))},
        script=layers.get("script") or "",
        places=None,
        hook_at=float(hook.get("at") or 0))
    ass_path = d / f"{clip['id']}.over.ass"
    ass_path.write_text(ass, encoding="utf-8")
    made.append(ass_path)
    extras["caps"] = (ass_path.name, _fonts_dir_arg(d))

    emoji = []
    hook_at = float(hook.get("at") or 0)
    for i, entry in enumerate(info["emoji"]):
        png = d / f"{clip['id']}.over.e{i}.png"
        if not render.emoji_png(entry["ch"], png, entry["size"]):
            continue
        made.append(png)
        inputs += ["-loop", "1", "-i", png.name]
        fade_in = info.get("hook_in") or (0.0, 0.16)
        fade_out = info.get("hook_out")
        emoji.append((next_input, entry["x"], entry["y"],
                      render._emoji_fade(
                          hook_at + fade_in[0], fade_in[1],
                          (hook_at + fade_out[0], fade_out[1]) if fade_out else None,
                          0)))
        next_input += 1
    extras["emoji"] = emoji
    return extras, made
