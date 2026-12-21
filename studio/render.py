"""Cutting a time range into a finished vertical clip.

One module, four jobs, in the order a clip flows through them:

1. Measuring text (``_Font``) and turning headings/captions into an ASS
   subtitle file (``_hook_events``, ``build_ass``, ``text_layers_ass``).
   libass draws that file over the picture, so every word is placed by
   hand here: a highlighted word can grow without pushing its neighbours,
   and a heading box fits its text exactly.
2. Deciding the layout (``geometry``, ``cam_plan``, ``needed_height``)
   and spelling it as an ffmpeg filter graph (``_filter``, ``cam_filter``).
3. Drawing the clip (``render_clip`` -> ``_render_in``): one ffmpeg run,
   or several pieces at once when processors are idle (``_pieces``),
   hardware encoding when the machine has it, software otherwise.
4. Re-trimming an already-drawn clip without drawing it again
   (``cut_clip``).

Clips are made in a short temporary folder and moved into place: ffmpeg's
caption step cannot open paths longer than 260 characters on Windows,
which a data folder deep inside other folders easily reaches.
"""
import itertools
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import traceback
from pathlib import Path

from . import config, roman, split, templates
from .media import NO_WINDOW, run

W, H = config.OUT_W, config.OUT_H

# --------------------------------------------------------------------- styles
# ASS colours are &HBBGGRR. `size` is the ASS font size (line height);
# _Font turns it into real pixels.
STYLES = {
    "bounce": {"label": "Bounce", "font": "Poppins ExtraBold", "size": 132, "base": "FFFFFF", "active": "00F0FF",
               "strong": "FFFFFF", "outline": 7, "pop": 112, "upper": True, "per": 3},
    "hype": {"label": "Hype", "font": "Anton", "size": 152, "base": "FFFFFF", "active": "3C3CFF",
             "strong": "00D7FF", "outline": 7, "pop": 114, "upper": True, "per": 2},
    "clean": {"label": "Clean", "font": "Poppins ExtraBold", "size": 100, "base": "FFFFFF", "active": "6BD7FF",
              "strong": "FFFFFF", "outline": 5, "pop": 106, "upper": False, "per": 4},
}
HOOK = {"font": "Poppins ExtraBold", "size": 96, "ink": "14100E", "box": "FFFFFF", "pad_x": 36, "pad_y": 22,
        "radius": 26, "max_w": 900}
# Urdu and Hindi in their own script: drawn with these whatever the style's font (its letters are Latin only), a
# whole line at a time so the caption engine joins the letters and runs Urdu right to left
# (heavy, rounded faces made for screens: the calligraphic Nastaliq and the thin Devanagari read badly on a video)
SCRIPT_FONTS = {"ur": ("Noto Sans Arabic ExtraBold", "NotoSansArabic-ExtraBold.ttf", 1.0),
                "hi": ("Poppins ExtraBold", "Poppins-ExtraBold.ttf", 1.0)}
SIDE_MARGIN = 72   # a heading kept to a side: this far from the edge
FONT_FILES = {**templates.FONTS, **{name: file for name, file, _grow in SCRIPT_FONTS.values()}}
CAP_MAX_W = 960    # captions never run wider than this, whatever is said
CAPTION_LEAD = 0.0  # measured: word stamps are within 0.15 s of the voice, so no shift is needed


class _Font:
    """Measures text exactly as the renderer will draw it.

    The metrics come from the font file itself: ASS sizes a font by its
    ascent+descent, not by its em, so ``em`` converts an ASS size to the
    pixel size libass will really use. Widths are then measured with
    Pillow at a fixed large size and scaled down. The same word at the
    same size is measured over and over while a caption file is built
    (and clips are drawn in parallel), so widths are remembered.
    """

    _cache: dict = {}
    _cache_lock = threading.Lock()

    def __init__(self, name):
        path = Path(__file__).resolve().parent / "fonts" / FONT_FILES.get(name, FONT_FILES["Poppins ExtraBold"])
        data = path.read_bytes()
        tables = {}
        for i in range(struct.unpack_from(">H", data, 4)[0]):
            tag, _checksum, offset, _length = struct.unpack_from(">4sIII", data, 12 + 16 * i)
            tables[tag] = offset
        self.upm = struct.unpack_from(">H", data, tables[b"head"] + 18)[0]
        os2 = tables[b"OS/2"]
        self.asc, self.desc = struct.unpack_from(">HH", data, os2 + 74)  # what the renderer sizes the font by
        self.cap = struct.unpack_from(">h", data, os2 + 88)[0] or int(self.upm * 0.7)
        self.path = str(path)
        self._pil = None        # the Pillow font, loaded on first measure
        self._widths = {}       # (text, size) -> pixels, so repeats are free
        self._lock = threading.Lock()

    @classmethod
    def get(cls, name):
        font = cls._cache.get(name)
        if font is None:
            with cls._cache_lock:
                font = cls._cache.setdefault(name, cls(name))
        return font

    def em(self, size):
        return size * self.upm / (self.asc + self.desc)

    def width(self, text, size):
        """Pixels wide at this ASS size."""
        with self._lock:
            remembered = self._widths.get((text, size))
            if remembered is not None:
                return remembered
            try:
                from PIL import ImageFont
                if self._pil is None:
                    self._pil = ImageFont.truetype(self.path, 200)
                measured = self._pil.getlength(text) * self.em(size) / 200
            except Exception:  # noqa: BLE001 - no measuring library: a fair estimate keeps clips rendering
                measured = len(text) * self.em(size) * 0.62
            if len(self._widths) >= 8192:   # a long-running server should not remember every word ever said
                self._widths.clear()
            self._widths[(text, size)] = measured
            return measured

    def cap_shift(self, size):
        """How far below the anchor the middle of a capital letter sits when text is centred on a point."""
        return ((self.asc - self.desc) / 2 - self.cap / 2) * size / (self.asc + self.desc)


def install_fonts():
    """Copy the bundled caption fonts next to the data, so captions look the same on every machine and server."""
    config.FONTS_DIR.mkdir(parents=True, exist_ok=True)
    for bundled in (Path(__file__).resolve().parent / "fonts").glob("*.ttf"):
        if not (config.FONTS_DIR / bundled.name).exists():
            shutil.copyfile(bundled, config.FONTS_DIR / bundled.name)


# --------------------------------------------------------------------- emoji
# A heading may end with an emoji ("bro gave up on his own race 😭"). The caption renderer cannot draw colour
# emoji, so each one is drawn as a small picture and laid over the video where the text ends.
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF]")
_EMOJI_EXTRA = re.compile("[\uFE0F\u200D\U0001F3FB-\U0001F3FF]")   # variation selectors, joiners, skin tones
EMOJI_FONTS = ("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf", r"C:\Windows\Fonts\seguiemj.ttf")


def _emoji_file(ch: str):
    """This emoji's own picture from the emoji folder, named by its code points, like 1f62d.png."""
    if not config.EMOJI_DIR:
        return None
    name = "-".join(f"{ord(c):x}" for c in ch if c not in "\ufe0f\u200d") + ".png"
    picture = Path(config.EMOJI_DIR) / name
    return picture if picture.is_file() else None


def emoji_font():
    """Something to draw emoji with: an emoji font on this machine, or the emoji folder."""
    font = next((f for f in EMOJI_FONTS if Path(f).is_file()), None)
    return font or (str(config.EMOJI_DIR) if _emoji_file("😭") else None)


def split_hook(hook: str):
    """(the heading's words, its emoji: at most two, shown after the last word)"""
    text = _EMOJI_EXTRA.sub("", hook or "")
    return re.sub(r"\s{2,}", " ", EMOJI.sub("", text)).strip(), EMOJI.findall(text)[:2]


def _save_square(image, path: Path, px: int, blank_ok=False) -> bool:
    """An emoji picture trimmed, centred on a square, and shrunk to px wide. False when it is blank
    (unless blank_ok: a picture from the folder is used as it is, blank or not)."""
    from PIL import Image
    box = image.getbbox()
    if not box and not blank_ok:
        return False
    trimmed = image.crop(box) if box else image
    side = max(trimmed.size)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.paste(trimmed, ((side - trimmed.width) // 2, (side - trimmed.height) // 2))
    square.resize((px, px), Image.LANCZOS).save(path)
    return True


def emoji_png(ch: str, path: Path, px: int) -> bool:
    """One emoji as a see-through picture, px wide: from the emoji folder when it has this one, else drawn from the
    emoji font. False when there is neither (the emoji is then left out)."""
    own = _emoji_file(ch)
    if own:
        try:
            from PIL import Image
            if _save_square(Image.open(own).convert("RGBA"), path, px, blank_ok=True):
                return True
        except Exception:  # noqa: BLE001 - a broken picture: the font draws it instead
            pass
    font = next((f for f in EMOJI_FONTS if Path(f).is_file()), None)
    if not font:
        return False
    try:
        from PIL import Image, ImageDraw, ImageFont
        canvas = Image.new("RGBA", (280, 280), (0, 0, 0, 0))
        ImageDraw.Draw(canvas).text((70, 60), ch, font=ImageFont.truetype(font, 109), embedded_color=True)
        return _save_square(canvas, path, px)
    except Exception:  # noqa: BLE001 - a clip without its emoji is better than no clip
        return False


# --------------------------------------------------------------------- small helpers
def _split_lines(words, n, widest):
    """The words on n lines, split where the widest line comes out narrowest (the first such split wins ties)."""
    best_width, best_lines = None, None
    for cuts in itertools.combinations(range(1, len(words)), n - 1) if n >= 1 else ():
        bounds = (0, *cuts, len(words))
        lines = [" ".join(words[a:b]) for a, b in zip(bounds, bounds[1:])]
        width = widest(lines)
        if best_width is None or width < best_width:
            best_width, best_lines = width, lines
    if best_lines is None and n == 1:   # no words at all: one empty line
        return [""]
    return best_lines


def _ts(t):
    """Seconds as an ASS timestamp."""
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _clean(text):
    """Text safe to put in a subtitle file: no braces, backslashes or control characters."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"[{}\\]", "", str(text))).strip()


def _key(word):
    return re.sub(r"[^a-z0-9']", "", word.lower())


def _bgr(rgb):
    """A RRGGBB colour in the BBGGRR order ASS wants."""
    return rgb[4:6] + rgb[2:4] + rgb[0:2]


def _round_box(x0, y0, x1, y1, r):
    """A rounded rectangle as an ASS drawing path."""
    n = lambda v: f"{v:.0f}"  # noqa: E731
    return (f"m {n(x0 + r)} {n(y0)} l {n(x1 - r)} {n(y0)} b {n(x1)} {n(y0)} {n(x1)} {n(y0)} {n(x1)} {n(y0 + r)} "
            f"l {n(x1)} {n(y1 - r)} b {n(x1)} {n(y1)} {n(x1)} {n(y1)} {n(x1 - r)} {n(y1)} "
            f"l {n(x0 + r)} {n(y1)} b {n(x0)} {n(y1)} {n(x0)} {n(y1)} {n(x0)} {n(y1 - r)} "
            f"l {n(x0)} {n(y0 + r)} b {n(x0)} {n(y0)} {n(x0)} {n(y0)} {n(x0 + r)} {n(y0)}")


def _even(v):
    return max(2, int(round(v / 2)) * 2)


# --------------------------------------------------------------------- layouts and where things sit
LAYOUTS = {"blur": "Full frame + blurred fill", "zoom": "Zoomed in + blurred fill", "crop": "Fill the screen (centre crop)",
           "left": "Fill the screen, keep the left side", "right": "Fill the screen, keep the right side",
           "fit": "Full frame on black", "split": "Split screen: left half on top, right half below (two people)",
           "gameplay": "Gameplay fills the screen, facecam in the corner",
           "podcast": "Podcast split screen: two people one above the other, one full screen, switching with the camera"}
_FILLS = ("crop", "left", "right", "gameplay")      # layouts where the picture covers the whole frame


def geometry(src_w, src_h, layout):
    """Where the video sits in the 1080x1920 frame, and where hook and captions go:
    (layout, foreground height, hook y, caption y)."""
    if src_h >= src_w and layout != "crop":
        layout = "crop"  # already vertical or square: nothing to gain from a blurred fill
    if layout not in LAYOUTS:
        layout = "blur"
    if layout in ("blur", "fit"):
        fg_h = min(H, int(round(W * src_h / src_w / 2)) * 2)
    elif layout == "zoom":
        fg_h = 1000
    else:
        fg_h = H
    top = (H - fg_h) // 2
    if layout in _FILLS:
        return layout, fg_h, 300, 1380
    if layout == "split":
        return layout, fg_h, 230, H // 2        # captions sit on the line between the two people
    return layout, fg_h, max(230, top - 190), min(1640, top + fg_h + 180)


def _groups(words, per):
    """Caption words in small groups: a new group at `per` words, a long line, a pause, or a sentence end."""
    out, cur = [], []
    for w in words:
        if cur and (len(cur) >= per or sum(len(x["w"]) for x in cur) + len(w["w"]) > 16
                    or w["s"] - cur[-1]["e"] > 0.45 or cur[-1]["w"][-1:] in ".?!"):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


# --------------------------------------------------------------------- the heading
def hook_scale(font) -> float:
    """How much bigger or smaller a font is drawn in the heading so its capital letters stand as tall as the classic one."""
    base, f = _Font.get(HOOK["font"]), _Font.get(font)
    return (base.cap / (base.asc + base.desc)) / (f.cap / (f.asc + f.desc))


HOOK_SPEED = {"quick": 0.25, "normal": 0.45, "slow": 0.8}       # seconds an animation takes
# each animation as steps (share of its time from, to; moved up/down from, to; size from, to; see-through from, to)
HOOK_IN = {"fade": [(0, 1, 0, 0, 1, 1, 255, 0)],
           "pop": [(0, .65, 0, 0, .3, 1.1, 255, 0), (.65, 1, 0, 0, 1.1, 1, 0, 0)],
           "zoom": [(0, 1, 0, 0, 1.5, 1, 255, 0)],
           "down": [(0, 1, -120, 0, 1, 1, 255, 0)],
           "up": [(0, 1, 120, 0, 1, 1, 255, 0)],
           "bounce": [(0, .55, -220, 0, 1, 1, 255, 0), (.55, .77, 0, -38, 1, 1, 0, 0), (.77, 1, -38, 0, 1, 1, 0, 0)]}
HOOK_OUT = {"fade": [(0, 1, 0, 0, 1, 1, 0, 255)],
            "pop": [(0, .35, 0, 0, 1, 1.1, 0, 0), (.35, 1, 0, 0, 1.1, .3, 0, 255)],
            "zoom": [(0, 1, 0, 0, 1, 1.4, 0, 255)],
            "up": [(0, 1, 0, -120, 1, 1, 0, 255)],
            "down": [(0, 1, 0, 120, 1, 1, 0, 255)]}


def hook_times(look, dur, words=1):
    """When the heading is in (seconds its coming in takes), and when it starts going and how long that takes
    (None: it stays to the end). dur: how long it's on screen at most."""
    look = look or {}
    base = HOOK_SPEED.get(look.get("speed"), HOOK_SPEED["quick"])
    kind = look.get("in", "fade")
    if kind == "none":
        t_in = 0.0
    elif kind == "bounce":
        t_in = base * 1.5
    elif kind == "words":
        t_in = max(base, words * base * 0.4)
    else:
        t_in = base
    out = look.get("out", "none")
    at = max(float(look.get("after", 4)), t_in + 0.3)          # never before it's all in
    if out == "none" or at + base >= dur - 0.05:
        return t_in, None
    return t_in, (at, base)


def _hook_events(hook, dur, y, info=None, look=None):
    """The heading as ASS events: dark text in a white rounded box that fits it, on one or two balanced lines
    (never more: a longer heading is made smaller instead), with its emoji after the last word.
    `info` (when given) receives where each emoji goes and where the box ends.
    `look`: a style's heading (font, text colour, box on or off and its colour); without it, the classic white box."""
    if look:
        font, ink, box_colour, boxed = look["font"], _bgr(look["color"]), _bgr(look["bgc"]), look["bg"]
        size = int(round(look.get("size", HOOK["size"]) * hook_scale(font)))
    else:
        font, ink, box_colour, boxed = HOOK["font"], HOOK["ink"], HOOK["box"], True
        size = int(round(HOOK["size"] * hook_scale(font)))
    f = _Font.get(font)
    text, emoji = split_hook(hook)
    if look and look.get("upper"):
        text = text.upper()
    if info is None or not emoji_font():
        emoji = []
    words = text.split()
    if not words and not emoji:
        return []

    gap = lambda sz: sz * 0.16            # noqa: E731 - the space before/between emoji
    emoji_w = lambda sz: f.em(sz) * 1.02  # noqa: E731
    extra = lambda sz: len(emoji) * (emoji_w(sz) + gap(sz))  # noqa: E731

    def line_widths(lines, sz):
        widths = [f.width(line, sz) for line in lines]
        widths[-1] += extra(sz)           # the emoji ride on the last line
        return widths

    # One line if it fits, else two balanced lines, else smaller text: never a third line.
    lines = [" ".join(words)]
    for n in (1, 2):
        if n > max(1, len(words)):
            break
        lines = _split_lines(words, n, lambda ls: max(line_widths(ls, size))) if words else [""]
        if max(line_widths(lines, size)) <= HOOK["max_w"]:
            break
    widest = max(line_widths(lines, size))
    if widest > HOOK["max_w"]:
        size = max(40, int(size * HOOK["max_w"] / widest))
        widest = max(line_widths(lines, size))

    line_h = f.em(size) * 1.16
    box_w = widest + 2 * HOOK["pad_x"]
    box_h = line_h * len(lines) + 2 * HOOK["pad_y"]
    align = (look or {}).get("align", "center")
    rot = int((look or {}).get("rot") or 0)
    if align == "center":
        mid_x = W / 2
    elif align == "left":
        mid_x = SIDE_MARGIN + box_w / 2
    else:
        mid_x = W - SIDE_MARGIN - box_w / 2
    radius_setting = (look or {}).get("r")
    r = min(HOOK["radius"] if radius_setting is None else radius_setting, box_h / 2)
    x0, y0 = mid_x - box_w / 2, y - box_h / 2
    x1, y1 = x0 + box_w, y0 + box_h
    edge = look.get("outline", 0 if boxed else 6) if look else 0          # a black edge round the letters
    text_tags = (f"\\fn{font}\\c&H{ink}&" + (f"\\bord{edge}\\3c&H000000&" if edge else "")) if look else ""
    t_in, t_out = hook_times(look, dur, max(1, len(words)))
    kind_in = (look or {}).get("in", "fade")
    kind_out = (look or {}).get("out", "none")

    # The heading is drawn as parts (the box, then each line), each placed relative to the heading's middle
    # so the whole thing can grow, shrink, move and tilt as one: (layer, kind, how it's drawn, x off, y off).
    parts = []
    if boxed:
        # The box is drawn from its own corner so it can grow and shrink about its middle.
        parts.append((3, "box", f"\\c&H{box_colour}&\\p1}}{_round_box(0, 0, box_w, box_h, r)}{{\\p0", 0, 0))
    cos_r, sin_r = math.cos(math.radians(rot)), math.sin(math.radians(rot))

    def turned(px, py):             # a point of the heading, where the tilt puts it (it turns about its middle)
        dx, dy = px - mid_x, py - y
        return mid_x + dx * cos_r + dy * sin_r, y - dx * sin_r + dy * cos_r

    for i, line in enumerate(lines):
        mid_y = y - line_h * (len(lines) - 1) / 2 + i * line_h
        text_w = f.width(line, size) if line else 0.0
        whole = text_w + (extra(size) if emoji and i == len(lines) - 1 else 0)   # last line: words and emoji as one
        if align == "center":
            start_x = mid_x - whole / 2
        elif align == "left":
            start_x = x0 + HOOK["pad_x"]
        else:
            start_x = x1 - HOOK["pad_x"] - whole
        if emoji and i == len(lines) - 1:
            emoji_x = start_x + text_w + gap(size)
            for ch in emoji:
                ex, ey = turned(emoji_x + emoji_w(size) / 2, mid_y)
                info["emoji"].append({"ch": ch, "x": int(round(ex - emoji_w(size) / 2)),
                                      "y": int(round(ey - emoji_w(size) / 2)), "size": int(round(emoji_w(size)))})
                emoji_x += emoji_w(size) + gap(size)
        if line:
            parts.append((4, "text", line, start_x + text_w / 2 - mid_x, mid_y - f.cap_shift(size) - y))

    events = []
    word_no = 0                     # for the word-by-word entrance: words appear in reading order

    def draw(part, a, b, s0=1.0, s1=1.0, dy0=0.0, dy1=0.0, a0=0, a1=0, words_from=None):
        nonlocal word_no
        layer, kind, what, ox, oy = part
        if b - a < 0.005:
            return
        ms = int(round((b - a) * 1000))
        if kind == "box":
            xa, ya = mid_x - box_w * s0 / 2, y + dy0 - box_h * s0 / 2
            xb, yb = mid_x - box_w * s1 / 2, y + dy1 - box_h * s1 / 2
            tags = "\\an7"
        else:
            xa, ya = mid_x + ox * s0, y + oy * s0 + dy0
            xb, yb = mid_x + ox * s1, y + oy * s1 + dy1
            tags = "\\an5"
        if rot:
            tags += f"\\org({mid_x:.0f},{y + dy0:.0f})\\frz{rot}"
        tags += (f"\\pos({xa:.0f},{ya:.0f})" if (round(xa), round(ya)) == (round(xb), round(yb))
                 else f"\\move({xa:.0f},{ya:.0f},{xb:.0f},{yb:.0f},0,{ms})")
        if (s0, s1) != (1.0, 1.0):
            tags += f"\\fscx{s0 * 100:.0f}\\fscy{s0 * 100:.0f}"
        if a0:
            tags += f"\\alpha&H{a0:02X}&"
        moves = ("" if s0 == s1 else f"\\fscx{s1 * 100:.0f}\\fscy{s1 * 100:.0f}") + \
                ("" if a0 == a1 else f"\\alpha&H{a1:02X}&")
        if moves:
            tags += f"\\t(0,{ms},{moves})"
        if kind == "box":
            body = f"{{{tags}{what}}}"
        else:
            body = f"{{{tags}\\fs{size}{text_tags}}}"
            if words_from is not None:      # word by word: each word shows in turn, its place kept from the start
                shown = []
                for w in what.split(" "):
                    t0 = int(round(word_no * words_from * 1000))
                    shown.append(f"{{\\alpha&HFF&\\t({t0},{t0 + 90},\\alpha&H00&)}}{w}")
                    word_no += 1
                body += " ".join(shown)
            else:
                body += what
        events.append(f"Dialogue: {layer},{_ts(a)},{_ts(b)},Hook,,0,0,0,,{body}")

    hold_to = t_out[0] if t_out else dur
    for part in parts:
        steps = HOOK_IN.get(kind_in)
        if kind_in == "words":
            if part[1] == "box":
                draw(part, 0, min(t_in, hold_to) * 0.4, a0=255, a1=0)
                draw(part, min(t_in, hold_to) * 0.4, hold_to)
            else:
                draw(part, 0, hold_to, words_from=t_in / max(1, len(words)))
        elif steps:
            for f0, f1, d0, d1, s0, s1, a0, a1 in steps:
                draw(part, f0 * t_in, f1 * t_in, s0, s1, d0, d1, a0, a1)
            draw(part, t_in, hold_to)
        else:
            draw(part, 0, hold_to)
        if t_out:
            for f0, f1, d0, d1, s0, s1, a0, a1 in HOOK_OUT[kind_out]:
                draw(part, t_out[0] + f0 * t_out[1], t_out[0] + f1 * t_out[1], s0, s1, d0, d1, a0, a1)
    if info is not None:
        info["bottom"] = y1
        # the emoji: in once the heading is, out with it (seconds from when the heading starts)
        info["hook_in"] = (max(0.0, t_in - 0.16), 0.16)
        info["hook_out"] = t_out
    return events


# --------------------------------------------------------------------- caption files (ASS)
def _cap_style(cap):
    """A template's caption settings (or an old style name) as what the caption drawing below needs."""
    if not isinstance(cap, dict):
        cap = templates.legacy(cap if cap in STYLES else "bounce")["cap"]
    cap = templates.clean_look({"cap": cap})["cap"]
    return {"font": cap["font"], "size": cap["size"], "base": _bgr(cap["color"]), "active": _bgr(cap["hi"]),
            "strong": _bgr(cap["key"]), "outline": cap["outline"], "shadow": 4 if cap["shadow"] else 0,
            "pop": cap["pop"] if cap["anim"] == "pop" else 100, "upper": cap["upper"], "per": cap["per"],
            "anim": cap["anim"], "bg": cap["bg"], "bgc": _bgr(cap["bgc"])}


_SCRIPT_RANGES = {"ur": re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]"),
                  "hi": re.compile(r"[\u0900-\u097F]")}


def _in_script(text, script) -> bool:
    """Is this text written (mostly) in the given script's own letters (Urdu or Devanagari)?"""
    pattern = _SCRIPT_RANGES.get(script)
    letters = [c for c in str(text or "") if c.isalpha()]
    return bool(pattern and letters and sum(1 for c in letters if pattern.match(c)) >= len(letters) / 2)


def _placed(groups, places, start):
    """Caption groups where the captions move with the layout (places: [(from, to, height)] in clip seconds): a group
    never runs across a change, and each comes with its height and the moment it must be gone."""
    def place_of(word):
        t = word["s"] - start
        return next((i for i, (_a, b, _y) in enumerate(places) if t < b), len(places) - 1)

    out, spots = [], []
    for group in groups:
        cur, here = [], None
        for word in group:
            i = place_of(word)
            if cur and places[i][2] != places[here][2]:
                out.append(cur)
                spots.append((places[here][2], places[here][1]))
                cur = []
            cur.append(word)
            here = i
        out.append(cur)
        last = here                                   # gone at the next change of height
        while last + 1 < len(places) and places[last + 1][2] == places[here][2]:
            last += 1
        spots.append((places[here][2], places[last][1]))
    return out, spots


def _shift(event, by):
    """An ASS line moved later by `by` seconds."""
    def seconds(v):
        h, m, s = v.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    head, a, b, rest = event.split(",", 3)
    return f"{head},{_ts(seconds(a) + by)},{_ts(seconds(b) + by)},{rest}"


def _move_x(event, dx):
    """An ASS line moved dx pixels across: its \\pos and \\move places."""
    def pos(m):
        return "\\pos(%.0f,%s)" % (float(m.group(1)) + dx, m.group(2))

    def mov(m):
        g = m.groups()
        return "\\move(%.0f,%s,%.0f,%s%s)" % (float(g[0]) + dx, g[1], float(g[2]) + dx, g[3], g[4] or "")

    event = re.sub(r"\\pos\(([-\d.]+),([-\d.]+)\)", pos, event)
    return re.sub(r"\\move\(([-\d.]+),([-\d.]+),([-\d.]+),([-\d.]+)((?:,[-\d.]+){0,2})\)", mov, event)


_ASS_FORMAT = ("Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
               "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
               "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding")


def _ass_head(style_lines):
    """The top of a subtitle file: the frame size, then the named styles the events use."""
    return ("[Script Info]\n"
            "ScriptType: v4.00+\n"
            f"PlayResX: {W}\n"
            f"PlayResY: {H}\n"
            "WrapStyle: 2\n"
            "ScaledBorderAndShadow: yes\n"
            "\n"
            "[V4+ Styles]\n"
            f"{_ASS_FORMAT}\n"
            + "\n".join(style_lines) + "\n"
            "\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")


def _hook_style_line():
    return (f"Style: Hook,{HOOK['font']},{HOOK['size']},&H00{HOOK['ink']},&H00{HOOK['ink']},"
            "&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1")


def text_layers_ass(texts, times):
    """The Studio's own text layers as a subtitle file: each drawn like a heading (its font, colours, box, size, place
    and animation), from when it comes in, for as long as it stays. times(t): the finished clip's moment for t."""
    events = []
    for layer in texts:
        a, b = times(layer["at"]), times(layer["at"] + layer["dur"])
        if b - a < 0.1:
            continue
        look = templates.clean_look({"hook": {**layer,
                                              "out": layer.get("out") if layer.get("out") not in (None, "none") else "fade",
                                              "after": max(1, round(b - a - 0.25))}})["hook"]
        look["after"] = max(0.3, b - a - HOOK_SPEED.get(look.get("speed"), 0.25) - 0.1)  # gone by its end, with its way out
        dx = int(round(W * (layer.get("x", 50) - 50) / 100))      # moved left or right of the middle
        for event in _hook_events(_clean(layer["text"]), b - a, int(H * layer.get("y", 50) / 100), None, look):
            events.append(_shift(_move_x(event, dx) if dx else event, a))
    return _ass_head([_hook_style_line()]) + "\n".join(events) + "\n"


def _group_span(groups, gi, start, end, spots):
    """When caption group gi is on screen, in clip seconds, and where (when the layout moves the captions):
    (from, to, caption y or None). A group stays until the next one starts, or a breath after its last word."""
    group = groups[gi]
    g_start = max(0.0, group[0]["s"] - start)
    next_start = groups[gi + 1][0]["s"] if gi + 1 < len(groups) else end
    g_end = min(group[-1]["e"] + 0.25, next_start) - start
    cap_y = None
    if spots:
        cap_y, until = spots[gi]
        g_end = min(g_end, max(until, g_start + 0.1))
    return g_start, g_end, cap_y


def _script_captions(events, groups, start, end, spots, cap_y, st, f, strong):
    """Urdu/Hindi captions: a whole line at a time, so the caption engine joins the letters and runs Urdu
    right to left; the word being said takes the highlight colour."""
    for gi, group in enumerate(groups):
        g_start, g_end, placed_y = _group_span(groups, gi, start, end, spots)
        if placed_y is not None:
            cap_y = placed_y
        if g_end - g_start < 0.02:
            continue
        texts = [re.sub(r"[.,;:]+$", "", x["w"]) for x in group]
        size = st["size"]
        wide = f.width(" ".join(texts), size)
        if wide > CAP_MAX_W:
            size = max(36, int(size * CAP_MAX_W / wide))
        pos = f"\\an5\\pos({W // 2},{cap_y - f.cap_shift(size):.0f})\\fs{size}"
        base = [st["strong"] if _key(x["w"]) in strong else st["base"] for x in group]

        def line(on, texts=texts, base=base):
            parts = []
            for i, t in enumerate(texts):
                lit = st["anim"] != "none" and (i == on or (st["anim"] == "fill" and 0 <= i < on))
                parts.append(f"{{\\c&H{st['active'] if lit else base[i]}&}}{t}")
            return " ".join(parts)

        if st["anim"] == "none":
            events.append(f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}}}{line(-1)}")
            continue
        marks = [max(g_start, x["s"] - start) for x in group] + [g_end]
        if marks[0] - g_start >= 0.02:
            events.append(f"Dialogue: 1,{_ts(g_start)},{_ts(marks[0])},Cap,,0,0,0,,{{{pos}}}{line(-1)}")
        for i in range(len(group)):
            a, b = marks[i], marks[i + 1]
            if b - a >= 0.02:
                events.append(f"Dialogue: 1,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}}}{line(i)}")


def _word_gap(f, st, size):
    """The space between caption words at this size, plus room for both outlines."""
    return (f.width("n n", size) - 2 * f.width("n", size)
            + (2 * st["outline"] + 6) * size / st["size"]
            + (size * 0.2 if st["anim"] == "box" else 0))


def _word_captions(events, groups, start, end, spots, cap_y, st, f, strong):
    """Captions placed word by word, each word waiting, being said (lit, popped or boxed), then said."""
    for gi, group in enumerate(groups):
        g_start, g_end, placed_y = _group_span(groups, gi, start, end, spots)
        if placed_y is not None:
            cap_y = placed_y
        if g_end - g_start < 0.02:
            continue
        texts = []
        for x in group:
            t = re.sub(r"[.,;:]+$", "", x["w"])
            texts.append(t.upper() if st["upper"] else t)
        if not all(roman.drawable(t) for t in texts):
            # A script the caption font cannot draw (Japanese, Thai, Chinese...): its words cannot be measured, so
            # they are not placed one by one. The line is drawn whole and centred, in a font the system has for it.
            line = " ".join(texts)
            fs = max(44, min(int(st["size"] * 0.7), int(1500 / max(1, len(line)) * 1.6)))
            events.append(f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,60,60,0,,"
                          f"{{\\an5\\pos({W // 2},{cap_y:.0f})\\q0\\fs{fs}}}{line}")
            continue
        size = st["size"]
        gap = _word_gap(f, st, size)
        total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        if total > CAP_MAX_W:                                  # a long phrase: shrink it to fit, never run off the frame
            size = max(36, int(size * CAP_MAX_W / total))
            gap = _word_gap(f, st, size)
            total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        cy = cap_y - f.cap_shift(size)
        x = (W - total) / 2
        if st["bg"]:                                       # a rounded box behind the whole line
            cap_h = f.cap * size / (f.asc + f.desc)
            px, py = size * 0.28, cap_h * 0.55
            box = _round_box(x - px, cap_y - cap_h / 2 - py, x + total + px, cap_y + cap_h / 2 + py,
                             min(size * 0.22, cap_h))
            events.append(f"Dialogue: 0,{_ts(g_start)},{_ts(g_end)},Cap,,0,0,0,,"
                          f"{{\\an7\\pos(0,0)\\bord0\\shad0\\c&H{st['bgc']}&\\p1}}{box}{{\\p0}}")
        for i, (word, t) in enumerate(zip(group, texts)):
            wd = f.width(t, size)
            # Long words grow less when popped, so they never touch their neighbours.
            pop = max(104, min(st["pop"], 100 + int(2200 / max(wd, 1)))) if st["pop"] > 100 else 100
            pos = f"\\an5\\pos({x + wd / 2:.0f},{cy:.0f})\\fs{size}"
            x += wd + gap
            a = max(g_start, word["s"] - start)
            b = (group[i + 1]["s"] - start) if i + 1 < len(group) else g_end
            base = st["strong"] if _key(word["w"]) in strong else st["base"]
            anim = st["anim"]
            if anim == "none":                                                        # plain: the words just sit there
                events.append(f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{base}&}}{t}")
                continue
            if a - g_start >= 0.02:                                                   # waiting to be said
                events.append(f"Dialogue: 1,{_ts(g_start)},{_ts(a)},Cap,,0,0,0,,{{{pos}\\c&H{base}&}}{t}")
            if b - a >= 0.02:                                                         # being said
                if anim == "pop":                                                     # its colour and a quick pop, in front
                    events.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\c&H{st['active']}&\\fscx94\\fscy94"
                                  f"\\t(0,90,\\fscx{pop}\\fscy{pop})\\t(90,200,\\fscx{pop - 5}\\fscy{pop - 5})}}{t}")
                elif anim == "box":                                                   # in a rounded box of its colour
                    cx = x - gap - wd / 2
                    cap_h = f.cap * size / (f.asc + f.desc)
                    px, py = size * 0.16, cap_h * 0.42
                    box = _round_box(cx - wd / 2 - px, cap_y - cap_h / 2 - py,
                                     cx + wd / 2 + px, cap_y + cap_h / 2 + py, min(size * 0.16, cap_h))
                    events.append(f"Dialogue: 0,{_ts(a)},{_ts(b)},Cap,,0,0,0,,"
                                  f"{{\\an7\\pos(0,0)\\bord0\\shad0\\c&H{st['active']}&\\p1}}{box}{{\\p0}}")
                    events.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\bord0\\shad0\\c&H{base}&}}{t}")
                else:                                                                 # fill: said words keep the colour
                    events.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\c&H{st['active']}&}}{t}")
            if g_end - b >= 0.02:                                                     # said
                if anim == "pop":
                    events.append(f"Dialogue: 1,{_ts(b)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{base}&"
                                  f"\\fscx{pop - 5}\\fscy{pop - 5}\\t(0,90,\\fscx100\\fscy100)}}{t}")
                else:
                    events.append(f"Dialogue: 1,{_ts(b)},{_ts(g_end)},Cap,,0,0,0,,"
                                  f"{{{pos}\\c&H{st['active'] if anim == 'fill' else base}&}}{t}")


def build_ass(words, start, end, hook, style_name, highlight, hook_y, cap_y, note="", info=None, show_hook=True,
              hook_look=None, script="", places=None, hook_at=0.0) -> str:
    """The clip's whole subtitle file: heading, the campaign's fixed line, and the captions.
    style_name: a template's caption settings (dict), or one of the old style names. script: "ur" or "hi" when the
    captions are in Urdu or Hindi script. places: where the captions go over time, when the layout changes."""
    st = _cap_style(style_name)
    if script in SCRIPT_FONTS:
        name, _file, grow = SCRIPT_FONTS[script]
        st.update(font=name, size=int(st["size"] * grow), upper=False)
        # the heading keeps its own font and design: the script's font only when the heading itself is written in it
        if _in_script(hook, script):
            hook_look = dict(hook_look or templates.clean_look({})["hook"], font=name, upper=False)
    words = [dict(w, s=w["s"] - CAPTION_LEAD, e=w["e"] - CAPTION_LEAD) for w in words]
    strong = {_key(h) for h in highlight if _key(h)}
    head = _ass_head([
        f"Style: Cap,{st['font']},{st['size']},&H00{st['base']},&H00{st['base']},&H00000000,&H70000000,"
        f"0,0,0,0,100,100,0,0,1,{st['outline']},{st['shadow']},5,0,0,0,{-1 if script == 'ur' else 1}",
        _hook_style_line(),
        f"Style: Note,{HOOK['font']},46,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,4,0,5,0,0,0,1",
    ])
    dur = end - start
    events = _hook_events(_clean(hook), dur - hook_at, hook_y, info, hook_look) if show_hook else []
    if hook_at > 0:
        events = [_shift(e, hook_at) for e in events]
    note = _clean(note)[:60]
    if note:                            # the campaign's fixed line (a tag, a link), small, just under the heading
        note_font, note_size = _Font.get(HOOK["font"]), 46
        if note_font.width(note, note_size) > 940:
            note_size = max(26, int(note_size * 940 / note_font.width(note, note_size)))
        note_y = ((info or {}).get("bottom") or hook_y) + 50
        events.append(f"Dialogue: 4,{_ts(0)},{_ts(dur)},Note,,0,0,0,,"
                      f"{{\\an5\\pos({W // 2},{note_y:.0f})\\fs{note_size}}}{note}")
    f = _Font.get(st["font"])
    inside = [dict(w, w=_clean(w["w"])) for w in words if w["s"] >= start - 0.05 and w["s"] < end]
    inside = sorted((w for w in inside if w["w"]), key=lambda w: w["s"])
    for i, w in enumerate(inside[:-1]):
        w["e"] = max(w["s"], min(w["e"], inside[i + 1]["s"]))
    groups = _groups(inside, st["per"])
    spots = None
    if places and groups:
        groups, spots = _placed(groups, places, start)
    if script in SCRIPT_FONTS:
        _script_captions(events, groups, start, end, spots, cap_y, st, f, strong)
    else:
        _word_captions(events, groups, start, end, spots, cap_y, st, f, strong)
    return head + "\n".join(events) + "\n"


# --------------------------------------------------------------------- filter graphs
PIP_W = 380            # how wide the facecam is in the 1080-wide frame (the gameplay layout)
PIP_MARGIN = 26
# The sound takes the same step as the picture (see _filter): after a seek both streams can still carry a
# timestamp from the file, and moving only one of them would open a gap between sound and picture.
AUDIO = "asetpts=PTS-STARTPTS,loudnorm=I=-14:TP=-1.5:LRA=11"


def _filter(layout, fg_h, facecam=None, fill=None):
    """The layout as an ffmpeg filter graph, ending at [v0]. fill: a plain colour behind the video instead of
    the blurred copy of it (cheaper too)."""
    # Every layout starts from the same two steps. setpts puts the first frame at the beginning: after a seek,
    # ffmpeg hands over its first frame still carrying the timestamp it had in the file (a keyframe can be a
    # second or two before the moment asked for), and fps would then fill the gap from zero by repeating that
    # frame. That is a still picture at the start of the clip, and more frames than the clip has seconds.
    head = f"[0:v]setpts=PTS-STARTPTS,fps={config.OUT_FPS}"
    if layout == "gameplay" and facecam:
        # The game fills the screen, and the webcam sits in the top corner of it, so a viewer sees
        # the play and the face at the same time.
        fx, fy, fw, fh = (int(v) for v in facecam)
        if fw > 8 and fh > 8:
            pip_h = max(2, int(round(PIP_W * fh / fw)))
            return (f"{head},split=2[base][fc];"
                    f"[base]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[b];"
                    f"[fc]crop={fw}:{fh}:{fx}:{fy},scale={PIP_W}:{pip_h},setsar=1[p];"
                    f"[b][p]overlay={W - PIP_W - PIP_MARGIN}:{PIP_MARGIN}[v0];")
    cover = f"{head},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    if layout == "crop" or (layout == "gameplay" and not facecam):
        return cover + ",setsar=1[v0];"
    if layout == "left":
        return cover + ":0:0,setsar=1[v0];"
    if layout == "right":
        return cover + ":in_w-out_w:0,setsar=1[v0];"
    if layout == "fit":
        return f"{head},scale={W}:{fg_h},pad={W}:{H}:0:(oh-ih)/2:black,setsar=1[v0];"
    if layout == "split":
        half = f"scale={W}:{H // 2}:force_original_aspect_ratio=increase,crop={W}:{H // 2}"
        return (f"{head},split=2[l][r];[l]crop=iw/2:ih:0:0,{half}[t];"
                f"[r]crop=iw/2:ih:iw/2:0,{half}[u];[t][u]vstack,setsar=1[v0];")
    if fill:
        return (f"{head},split=2[a][b];[a]scale=16:16,drawbox=x=0:y=0:w=iw:h=ih:color=0x{fill}:t=fill,"
                f"scale={W}:{H},setsar=1[bg];"
                f"[b]scale={W}:{fg_h}:force_original_aspect_ratio=increase,crop={W}:{fg_h}[fg];"
                f"[bg][fg]overlay=0:(H-h)/2,setsar=1[v0];")
    # Blurred fill: the background copy is shrunk before it is blurred, so the blur itself is nearly free.
    return (f"{head},split=2[a][b];"
            f"[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=6:2,"
            f"scale={W}:{H},eq=brightness=-0.14:saturation=1.15[bg];"
            f"[b]scale={W}:{fg_h}:force_original_aspect_ratio=increase,crop={W}:{fg_h}[fg];"
            f"[bg][fg]overlay=0:(H-h)/2,setsar=1[v0];")


def _hook_y(layout, hook_y, facecam=None):
    """Where the heading goes. In the gameplay layout the webcam sits in the top corner, so a heading
    across the top would run under it: it goes just below the picture instead."""
    if layout == "gameplay" and facecam and len(facecam) == 4 and facecam[2] > 8:
        return PIP_MARGIN + int(round(PIP_W * facecam[3] / facecam[2])) + 32
    return hook_y


def cam_plan(dst, src_box, src_w, src_h):
    """Where the streamer's cam comes from (src_box: shares of the source frame) and where it goes (dst: a style's
    box, shares of the 9:16 frame, 0-100). None without both. A cam the full width of the frame at its top or
    bottom is stacked: the game fills the rest of the frame instead of sitting behind it."""
    if not dst or not src_box:
        return None
    bx = _even(W * dst["x"] / 100) if dst["x"] else 0
    by = _even(H * dst["y"] / 100) if dst["y"] else 0
    bw = min(_even(W * dst["w"] / 100), W - bx)
    bh = min(_even(H * dst["h"] / 100), H - by)
    stack = bw >= W - 4 and (by <= 4 or by + bh >= H - 4)
    if stack:
        bx, bw = 0, W
        by = 0 if by <= 4 else H - bh
    sx = _even(src_w * src_box["x"]) if src_box["x"] else 0
    sy = _even(src_h * src_box["y"]) if src_box["y"] else 0
    sw = min(_even(src_w * src_box["w"]), src_w - sx)
    sh = min(_even(src_h * src_box["h"]), src_h - sy)
    return {"bx": bx, "by": by, "bw": bw, "bh": bh, "sx": sx, "sy": sy, "sw": sw, "sh": sh, "stack": stack,
            "seam": by + bh if by == 0 else by}


QUALITIES = (1080, 1440, 2160)
SLACK = 1.4          # how much a part may be enlarged and still look sharp


def needed_height(look, cam_src=None, aspect=16 / 9) -> int:
    """The video quality (its height) a style needs so nothing in its clips is blown up more than SLACK: 1080 for a
    full frame, more when the style zooms in (Fill the screen, Zoomed in, a part of the video, the streamer's cam).
    The highest the video has is fetched, up to this."""
    look = templates.clean_look(look) if isinstance(look, dict) else templates.legacy()
    gs = look.get("game_src") or {"x": 0, "y": 0, "w": 1.0, "h": 1.0}
    cam = cam_plan(look.get("cam"), cam_src or {"x": 0, "y": 0, "w": 0.22, "h": 0.22}, 1920, 1080) if look.get("cam") else None

    def want(rw, rh, dw, dh):        # the source height at which this part (shares rw x rh) fills dw x dh sharply
        return max(dw / (rw * aspect), dh / rh) / SLACK

    if cam and cam["stack"]:
        dw, dh = W, H - cam["bh"]
    elif look["layout"] in _FILLS or look["layout"] == "podcast":    # a podcast split enlarges narrow parts
        dw, dh = W, H
    elif look["layout"] == "zoom":
        dw, dh = W, 1000
    elif look["layout"] == "split":          # each half of the video fills half the frame
        dw, dh = W * 2, H / 2
    else:                            # the blurred fill: the whole width, as tall as the part is
        dw, dh = W, W * gs["h"] / (gs["w"] * aspect)
    need = want(gs["w"], gs["h"], dw, dh)
    if cam:
        box = cam_src or {"w": 0.22, "h": 0.22}
        need = max(need, want(box["w"], box["h"], cam["bw"], cam["bh"]))
    return next((q for q in QUALITIES if q >= need), QUALITIES[-1])


def cam_frame(cam, look_style, out_dir: Path, name: str) -> dict:
    """The pictures that give the cam its rounded corners and border, made for this box: {"mask": the shape (white
    where the cam shows), "border": the outline on a clear background}; empty when the style has neither."""
    st = look_style or {}
    r, bw = int(st.get("r") or 0), int(st.get("bw") or 0)
    if not (r or bw):
        return {}
    from PIL import Image, ImageDraw
    w, h = cam["bw"], cam["bh"]
    r = int(min(w, h) * min(r, 50) / 100)            # % of the shorter side: 50 is fully round (a circle in a square box)
    k = 3                                            # drawn 3x larger and shrunk: smooth curved edges
    out = {}
    if r:
        mask = Image.new("L", (w * k, h * k), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=r * k, fill=255)
        out["mask"] = out_dir / f"{name}.cammask.png"
        mask.resize((w, h), Image.LANCZOS).save(out["mask"])
    if bw:
        rgb = tuple(int(str(st.get("bc") or "FFFFFF")[i:i + 2], 16) for i in (0, 2, 4))
        border = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
        half = bw * k / 2
        ImageDraw.Draw(border).rounded_rectangle((half, half, w * k - 1 - half, h * k - 1 - half),
                                                 radius=max(0, (r - bw / 2)) * k,
                                                 outline=rgb + (255,), width=bw * k)
        out["border"] = out_dir / f"{name}.camborder.png"
        border.resize((w, h), Image.LANCZOS).save(out["border"])
    return out


def cam_filter(cam, layout, fg_h, crop="", frame=None):
    """The video with the streamer's cam: the game as the layout has it (or filling the rest of the frame when the
    cam is stacked), and the cam cut from the source, filling its box. `frame`: {"mask": input index, "border":
    input index} of the pictures that round its corners and draw its border."""
    frame = frame or {}
    fps = config.OUT_FPS
    if cam["stack"]:
        gy, gh = (cam["bh"], H - cam["bh"]) if cam["by"] == 0 else (0, cam["by"])
        game = (f"[s0]{crop}setpts=PTS-STARTPTS,fps={fps},format=yuv420p,"
                f"scale={W}:{gh}:force_original_aspect_ratio=increase,crop={W}:{gh},"
                f"pad={W}:{H}:0:{gy}:black,setsar=1[vg];")
    else:
        game = _filter(layout, fg_h).replace("[0:v]", "[s0]" + crop, 1).replace("[v0];", "[vg];")
    cam_chain = (f"[s1]setpts=PTS-STARTPTS,fps={fps},format=yuv420p,"
                 f"crop={cam['sw']}:{cam['sh']}:{cam['sx']}:{cam['sy']},"
                 f"scale={cam['bw']}:{cam['bh']}:force_original_aspect_ratio=increase,"
                 f"crop={cam['bw']}:{cam['bh']},setsar=1")
    if "mask" in frame:
        cam_chain += (f",format=rgba[cr];[{frame['mask']}:v]format=gray,scale={cam['bw']}:{cam['bh']}[cmk];"
                      "[cr][cmk]alphamerge[cm];")
    else:
        cam_chain += "[cm];"
    overlay = f"[vg][cm]overlay={cam['bx']}:{cam['by']}:shortest=1"
    if "border" in frame:
        overlay += f"[vc];[vc][{frame['border']}:v]overlay={cam['bx']}:{cam['by']}:shortest=1[v0];"
    else:
        overlay += "[v0];"
    return "[0:v]split=2[s0][s1];" + game + cam_chain + overlay


LOGO_BOX = {"s": (220, 70), "m": (320, 100), "l": (420, 130)}          # the most room a logo gets, by size
LOGO_AT = {"tl": "44:56", "tc": "(W-w)/2:56", "tr": "W-w-44:56",
           "bl": "44:H-h-300", "bc": "(W-w)/2:H-h-300", "br": "W-w-44:H-h-300"}
LOGO_STILL, LOGO_MOVING = (".png", ".jpg", ".jpeg", ".webp"), (".gif", ".mp4", ".mov", ".webm")


def _logo(logo, n):
    """ffmpeg inputs and the filter that scales this logo for input n. A full-frame one (a 1080x1920 template with the
    logo already in place) covers the whole clip; any other sits in a corner, clear of the heading and the captions."""
    path = Path(logo["path"])
    ext = path.suffix.lower()
    if ext == ".gif":
        args = ["-ignore_loop", "0"]
    elif ext in LOGO_MOVING:
        args = ["-stream_loop", "-1"]
    else:
        args = ["-loop", "1"]
    if logo.get("pos") == "full":
        return args + ["-i", str(path)], f"[{n}:v]scale={W}:{H},format=rgba[lg]", "0:0"
    bw, bh = LOGO_BOX.get(logo.get("size"), LOGO_BOX["m"])
    return (args + ["-i", str(path)],
            f"[{n}:v]scale=w={bw}:h={bh}:force_original_aspect_ratio=decrease,format=rgba[lg]",
            LOGO_AT.get(logo.get("pos"), LOGO_AT["tl"]))


# --------------------------------------------------------------------- drawing the clip
_qsv_ok = None               # has the hardware encoder worked on this machine? (None: not tried yet)
RENDER_SECONDS = 600         # one clip's video encode; far beyond normal, so a frozen encoder is stopped, not waited on


def _ffmpeg(cmd, cwd, timeout=RENDER_SECONDS):
    """One ffmpeg run in the work folder, its output captured for the error message if it fails."""
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=NO_WINDOW, timeout=timeout)


def _metadata_args(meta):
    """Title/description written into the file itself, for any place that reads them from it."""
    return [arg for key, value in (meta or {}).items() if value for arg in ("-metadata", f"{key}={value}")]


def _cover(work, name, at):
    """The clip's cover picture: a frame from near its start."""
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{at:.2f}", "-i", f"{name}.mp4", "-frames:v", "1",
         "-q:v", "3", f"{name}.jpg"], cwd=work)


def _move_out(work, out_dir, name, extensions):
    for ext in extensions:
        shutil.move(str(work / f"{name}.{ext}"), str(out_dir / f"{name}.{ext}"))


def render_clip(src: Path, out_dir: Path, name: str, clip: dict, words: list, src_w: int, src_h: int,
                extras: dict = None) -> dict:
    """Writes <name>.mp4, <name>.jpg and <name>.ass into out_dir. Returns file names.
    extras: what the creator's campaign puts on every clip: {"logo": {"path", "pos", "size"}, "note": "a fixed line",
    "cam": where the streamer's cam was found in the source (shares of its frame)}."""
    extras = extras or {}
    start, end = float(clip["start"]), float(clip["end"])
    if start < 0:
        start = 0.0
    if end <= start:
        raise ValueError(f"Invalid clip timestamps: start ({start:.2f}s) must be before end ({end:.2f}s).")
    out_dir.mkdir(parents=True, exist_ok=True)
    if isinstance(clip.get("look"), dict):
        look = templates.clean_look(clip["look"])
    else:
        look = templates.legacy(clip.get("style", "bounce"), clip.get("layout", "blur"))

    # Only this part of the video is shown, when the style says so (a zoomed-in stream, say).
    game_src, crop = look.get("game_src"), ""
    seen_w, seen_h = src_w, src_h
    if game_src:
        gx = _even(src_w * game_src["x"]) if game_src["x"] else 0
        gy = _even(src_h * game_src["y"]) if game_src["y"] else 0
        seen_w = min(_even(src_w * game_src["w"]), src_w - gx)
        seen_h = min(_even(src_h * game_src["h"]), src_h - gy)
        crop = f"crop={seen_w}:{seen_h}:{gx}:{gy},"

    want, podcast = look["layout"], None
    if want == "podcast":                 # who is on screen, shot by shot (studio/split.py)
        try:
            podcast = split.plan(src, start, end, seen_w, seen_h, crop)
        except Exception:  # noqa: BLE001 - the clip is still made, whole over a blurred fill
            traceback.print_exc()
        if not podcast:
            want = "blur"
    layout, fg_h, hook_y, cap_y = geometry(seen_w, seen_h, want)
    if podcast:
        layout, hook_y, cap_y = "podcast", 200, H // 2
    # The streamer's cam: drawn on the style, else found in the source.
    cam = None if podcast else cam_plan(look.get("cam"), look.get("cam_src") or extras.get("cam"), src_w, src_h)
    # The gameplay layout: the webcam (found in pixels of the source, clip["facecam"]) in the top corner of the game,
    # and the heading just below it. With a style's own cam box, that box is used instead.
    face = clip.get("facecam") if layout == "gameplay" and not cam and not game_src else None
    if layout == "gameplay" and not (face and len(face) == 4):
        layout, face = "crop", None       # no webcam found: the game fills the screen, which is still the right shape
    hook_y = _hook_y(layout, hook_y, face)
    if cam and cam["stack"]:              # cam above or below the game: captions on the line between, heading in the game
        cap_y = cam["seam"]
        hook_y = H - 380 if cam["by"] == 0 else 300
    places = split.cap_places(podcast) if podcast and look["cap"]["y"] is None else None
    if look["cap"]["y"] is not None:                     # the template puts the captions somewhere of its own
        cap_y = int(H * look["cap"]["y"] / 100)
    if look["hook"]["y"] is not None:
        hook_y = int(H * look["hook"]["y"] / 100)

    info = {"emoji": []}
    show_caps = look["cap"]["show"] and clip.get("captions", True) is not False     # the style, and the captions switch
    ass = build_ass(words if show_caps else [], start, end, clip.get("hook", ""), look["cap"],
                    clip.get("highlight_words", []), hook_y, cap_y, note=extras.get("note", ""), info=info,
                    show_hook=look["hook"]["show"], hook_look=look["hook"],
                    script=clip.get("script") or "", places=places)
    work = Path(tempfile.mkdtemp(prefix="pk"))
    try:
        meta = {"title": clip.get("title") or "", "description": clip.get("description") or "",
                "comment": clip.get("description") or ""}
        got = _render_in(work, src, out_dir, name, start, end, layout, fg_h, ass, look, cam, crop, face, info,
                         extras, meta, picture=split.graph(podcast, crop) if podcast else "")
        return dict(got, layout=layout, hook_y=hook_y, cap_y=cap_y)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def cut_clip(full: Path, out_dir: Path, name: str, a: float, b: float, meta=None) -> dict:
    """A re-trimmed clip cut out of its wider drawing (render_clip run on the clip and some seconds either side):
    no captions or heading drawn again, so it takes seconds. a, b: where it starts and ends in that drawing."""
    work = Path(tempfile.mkdtemp(prefix="pk"))
    try:
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{max(0.0, a):.3f}", "-i", str(full), "-t", f"{b - a:.3f}",
               "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-crf", "21", "-preset", "veryfast",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ar", "48000"]
        cmd += _metadata_args(meta)
        p = _ffmpeg(cmd + ["-movflags", "+faststart", f"{name}.mp4"], cwd=work)
        if p.returncode != 0:
            raise RuntimeError(f"Cutting the clip failed: {p.stderr[-600:]}")
        _cover(work, name, min(1.2, (b - a) / 2))
        _move_out(work, out_dir, name, ("mp4", "jpg"))
        return {"file": f"{name}.mp4", "cover": f"{name}.jpg"}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _emoji_fade(in_at, in_d, out, off):
    """The heading's emoji fading in (and out, when the heading goes), for a piece of the clip starting `off` seconds in."""
    parts = []
    a = in_at - off
    if a + in_d > 0:
        parts.append(f"fade=t=in:st={max(0.0, a):.2f}:d={in_d if a >= 0 else a + in_d:.2f}:alpha=1")
    if out:
        b = out[0] - off
        if b + out[1] <= 0:
            return "colorchannelmixer=aa=0"                           # gone before this piece
        parts.append(f"fade=t=out:st={max(0.0, b):.2f}:d={out[1] if b >= 0 else b + out[1]:.2f}:alpha=1")
    return ",".join(parts) or "null"


# ---- Clips ready sooner: a clip is drawn in pieces at once when processors are standing idle, then joined.
PIECES_MAX = int(os.environ.get("CLIPVAULT_STUDIO_RENDER_PIECES", "4"))      # 1: a clip is never drawn in pieces
PIECE_THREADS = 4
_pieces_out, _pieces_lock = 0, threading.Lock()      # pieces being drawn right now, by every clip together


def spare_pieces() -> int:
    """How many pieces a clip can be drawn in at once: one per 4 processors standing idle right now (never more than
    PIECES_MAX, and never more than are left when other clips are being drawn in pieces too). A busy computer draws
    it in one go, as ever."""
    if PIECES_MAX <= 1:
        return 1
    try:
        from . import load
        idle = (os.cpu_count() or 4) * (1 - float(load.state()["cpu"]) / 100)
    except Exception:  # noqa: BLE001
        return 1
    left = (os.cpu_count() or 4) // PIECE_THREADS - _pieces_out
    return max(1, min(PIECES_MAX, int(idle // PIECE_THREADS), left))


def _pieces(work, src, name, start, dur, more, fc_of, k, meta):
    """A clip drawn as k pieces at once, each its own ffmpeg, then joined without drawing again. The same picture,
    captions and encoder settings as in one go: each piece is cut on a frame of the clip, sees the captions on the
    clip's clock, and starts with a keyframe; the sound is made once, for the whole clip, and joined on. Raises when
    a piece fails (the clip is then drawn in one go)."""
    from concurrent.futures import ThreadPoolExecutor
    fps = config.OUT_FPS
    total = max(k, int(round(dur * fps)))
    per = total // k
    cuts = [i * per for i in range(k)] + [total]

    def piece(i):
        n0, n1 = cuts[i], cuts[i + 1]
        cmd = ["ffmpeg", "-y", "-v", "error", "-filter_threads", "2", "-filter_complex_threads", "2",
               "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", str(src), *more,
               "-filter_complex", fc_of(n0 / fps, n0, n1), "-map", "[vz]", "-an", "-frames:v", str(n1 - n0),
               "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "21", "-preset", "veryfast",
               "-threads", str(PIECE_THREADS), f"{name}.p{i}.mp4"]
        r = _ffmpeg(cmd, cwd=work)
        if r.returncode:
            raise RuntimeError(r.stderr[-600:])

    def sound():
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", str(src), "-vn",
               "-map", "0:a:0", "-af", AUDIO, "-c:a", "aac", "-b:a", "160k", "-ar", "48000", f"{name}.snd.m4a"]
        r = _ffmpeg(cmd, cwd=work, timeout=900)
        if r.returncode:
            raise RuntimeError(r.stderr[-600:])

    parts = [work / f"{name}.p{i}.mp4" for i in range(k)]
    lst, snd = work / f"{name}.join.txt", work / f"{name}.snd.m4a"
    try:
        with ThreadPoolExecutor(k + 1) as pool:
            for future in [pool.submit(piece, i) for i in range(k)] + [pool.submit(sound)]:
                future.result()
        lst.write_text("".join(f"file '{x.name}'\n" for x in parts), encoding="utf-8")
        run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst.name, "-i", snd.name,
             "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", *_metadata_args(meta),
             "-movflags", "+faststart", f"{name}.mp4"], cwd=work)
    finally:
        for f in (*parts, lst, snd):
            f.unlink(missing_ok=True)


def _piece_graph(fc, caps, head, last, name, emoji_at):
    """A function giving one piece's filter graph: the clip's frames n0..n1 only, with the captions and emoji
    still on the clip's clock."""
    def fc_of(off, n0, n1):
        # After the fps filter the clock counts in frames, so moving it by n0 is exact: no rounding at a join.
        graph = fc
        if n0:
            graph = graph.replace(
                caps, f"[v0]setpts=PTS+{n0},ass=filename={name}.ass:fontsdir=f,setpts=PTS-{n0}[v1]")
        # Every piece opens the clip at its start, as one go does, and counts frames to its own.
        graph = graph.replace(head, f"{head}trim=start_frame={n0}:end_frame={n1},setpts=PTS-{n0},")
        graph += f";[{last}]setpts=PTS-STARTPTS[vz]"
        if off:
            for fade, times, label in emoji_at:
                graph = graph.replace(fade, _emoji_fade(*times, off) + label)
        return graph
    return fc_of


def _draw_in_pieces(work, src, name, start, dur, more, fc_of, k, meta) -> bool:
    """Try drawing the clip in k pieces at once. False (and the pieces tidied away) when that fails:
    the clip is then drawn in one go, as ever."""
    global _pieces_out
    with _pieces_lock:
        _pieces_out += k
    try:
        _pieces(work, src, name, start, dur, more, fc_of, k, meta)
        return True
    except Exception:  # noqa: BLE001 - drawn in one go, as ever
        traceback.print_exc()
        for leftover in work.glob(f"{name}.p*.mp4"):
            leftover.unlink(missing_ok=True)
        return False
    finally:
        with _pieces_lock:
            _pieces_out -= k


def _encode(base, work, name):
    """Draw the clip in one go: the hardware encoder when this machine has it, the software one otherwise
    (and after a hardware failure, which is remembered so it is not tried again). Returns the last error."""
    global _qsv_ok
    encoders = []
    if _qsv_ok is not False:
        encoders.append(("qsv", ["nv12", "-c:v", "h264_qsv", "-global_quality", "23", "-preset", "fast"]))
    encoders.append(("x264", ["yuv420p", "-c:v", "libx264", "-crf", "21", "-preset", "veryfast"]))
    err = None
    for label, encoder in encoders:
        p = _ffmpeg(base + encoder + [f"{name}.mp4"], cwd=work)
        if p.returncode == 0:
            if label == "qsv":
                _qsv_ok = True
            return None
        err = p.stderr[-1200:]
        if label == "qsv":
            _qsv_ok = False
    return err


def _render_in(work: Path, src: Path, out_dir: Path, name: str, start, end, layout, fg_h, ass: str, look, cam,
               crop, face, info, extras, meta, picture="") -> dict:
    """Draw the clip inside the short work folder, then move <name>.mp4/.jpg/.ass into out_dir."""
    (work / f"{name}.ass").write_text(ass, encoding="utf-8")
    (work / "f").mkdir()
    for font_file in config.FONTS_DIR.glob("*.ttf"):
        shutil.copyfile(font_file, work / "f" / font_file.name)

    # Extra inputs (cam frame pictures, logo, emoji) and the graph that lays them over the picture.
    # `more` is their ffmpeg input arguments, `n` the next input number, `last` the current top layer.
    more, last, n, frame = [], "v1", 1, {}
    if cam:                                              # the cam's rounded corners and border: pictures, as inputs
        for kind, picture_file in cam_frame(cam, look.get("cam_style"), work, name).items():
            more += ["-loop", "1", "-i", picture_file.name]
            frame[kind] = n
            n += 1
    if picture:                                           # the podcast split's own graph
        fc = picture
    elif cam:
        fc = cam_filter(cam, layout, fg_h, crop, frame)
    else:
        fill = (look or {}).get("fill") if isinstance(look, dict) else None
        fc = _filter(layout, fg_h, face, fill).replace("[0:v]", "[0:v]" + crop, 1)
    caps = f"[v0]ass=filename={name}.ass:fontsdir=f[v1]"
    fc += caps

    logo = extras.get("logo")
    if logo and Path(logo.get("path", "")).is_file():
        args, scale, at = _logo(logo, n)
        more += args
        fc += f";{scale};[{last}][lg]overlay={at}:shortest=1[vl]"
        last, n = "vl", n + 1
    emoji_at = []                                         # each emoji's fade, to put on a piece's own clock
    for i, e in enumerate(info["emoji"]):
        png = work / f"{name}.e{i}.png"
        if emoji_png(e["ch"], png, e["size"]):
            more += ["-loop", "1", "-i", png.name]
            hook_in = info.get("hook_in") or (0.0, 0.16)
            hook_out = info.get("hook_out")
            fade = _emoji_fade(hook_in[0], hook_in[1], hook_out, 0)
            emoji_at.append((f"{fade}[e{i}];", (hook_in[0], hook_in[1], hook_out), f"[e{i}];"))
            fc += f";[{n}:v]format=rgba,{fade}[e{i}];[{last}][e{i}]overlay={e['x']}:{e['y']}:shortest=1[ve{i}]"
            last, n = f"ve{i}", n + 1

    base = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", str(src), *more,
            "-filter_complex", fc, "-map", f"[{last}]", "-map", "0:a:0",
            "-af", AUDIO,
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000"]
    base += _metadata_args(meta)
    base += ["-movflags", "+faststart", "-pix_fmt"]

    # In pieces only with the encoder every piece can share (the hardware one is tried once first), a graph of the
    # usual shape, no moving picture, and a clip long enough to be worth it.
    moving = bool(logo) and Path(str(logo.get("path", ""))).suffix.lower() in (".gif", ".webm", ".mov")
    head = f"fps={config.OUT_FPS},"
    if picture or moving or _qsv_ok is not False or end - start < 8 or fc.count(head) != 1 or fc.count(caps) != 1:
        k = 1
    else:
        k = spare_pieces()
    ok = k > 1 and _draw_in_pieces(work, src, name, start, end - start, more,
                                   _piece_graph(fc, caps, head, last, name, emoji_at), k, meta)
    if not ok:
        err = _encode(base, work, name)
        if err is not None:
            raise RuntimeError(f"Render failed: {err}")
    _cover(work, name, min(1.2, (end - start) / 2))
    _move_out(work, out_dir, name, ("mp4", "jpg", "ass"))
    return {"file": f"{name}.mp4", "cover": f"{name}.jpg"}
