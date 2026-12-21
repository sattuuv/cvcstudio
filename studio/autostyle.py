"""Auto brand kit: letting the AI choose a video's caption look.

When a video is made with the Auto style, one small AI call looks at a
single picture of the video -- a dozen frames side by side, or its
thumbnail when there is no file yet -- together with its title and
channel, and picks the ready-made look that suits it. The choice is made
once per video, never per clip, so every clip from the same video wears
the same look, the way a channel's clips should.

This is a nicety, never a gate. No picture, a busy AI, an answer that is
not on the list: all of them quietly leave the usual look in place
rather than stopping the video.
"""
import io
import math
import traceback

from . import brain, media, templates

__all__ = ["SKIP", "TILE_W", "TILE_H", "COLS", "PROMPT",
           "choices", "picture", "pick"]

# Looks the AI may not pick. The streamer's-cam look only works when the
# stream actually has a cam in it, which a still picture cannot promise,
# so it stays a choice a person makes deliberately.
SKIP = {"b-cam"}

# One frame's tile in the picture sent to the AI, and how many sit in a
# row: twelve frames make a 4x3 sheet the model can take in at a glance.
TILE_W, TILE_H, COLS = 320, 180, 4
_FRAMES = 12
_JPEG_QUALITY = 78

# The question put to the AI. It is told to judge the video it can see --
# topic, mood, audience -- and to match the look's energy to the video's,
# because captions that shout over a calm talk (or whisper over a hype
# moment) read badly on a phone however well they are drawn. The answer
# is constrained twice over: the prompt asks for one id from the list,
# and the schema in pick() only allows those ids.
PROMPT = """You choose the caption look for short vertical clips cut from one video.
The picture shows the video. Title: "{title}". Channel: "{uploader}".

Choose the ONE look below that fits this video best: its topic, its mood and
the audience it is made for (gaming, podcast, news, sport, music, business,
comedy, vlog, education, tech...). Read the picture as well as the title: two
people side by side talking suits "b-podcast"; a calm talk suits a calm,
easy-to-read look; a loud, fast video suits a loud one. Match the energy --
captions that shout over a quiet video, or sit politely on a hype moment,
both look wrong. Do not fall back on the same safe look every time: pick the
one a top creator in this niche would use for this video.

Looks (id: what it suits):
{styles}

Answer with JSON: {{"id": "<one id from the list>"}}"""


def choices() -> dict:
    """The looks on offer, as {id: what it suits}, in catalogue order."""
    return {look["id"]: templates.ABOUT.get(look["id"], look["name"])
            for look in templates.BUILTIN if look["id"] not in SKIP}


def _tile(raw: bytes):
    """One picture fitted inside a tile, or None if it cannot be read."""
    from PIL import Image
    try:
        image = Image.open(io.BytesIO(raw)).convert("RGB")
        image.thumbnail((TILE_W, TILE_H))
    except Exception:  # noqa: BLE001 - a broken frame is simply left out
        return None
    return image


def _grid(pics: list) -> bytes:
    """Pictures laid out in one JPEG, COLS across, each centred in its tile.

    Broken pictures are skipped rather than failing the sheet; b"" when
    none of them could be read.
    """
    from PIL import Image
    tiles = [tile for tile in (_tile(raw) for raw in pics)
             if tile is not None]
    if not tiles:
        return b""
    cols = min(COLS, len(tiles))
    rows = math.ceil(len(tiles) / cols)
    sheet = Image.new("RGB", (cols * TILE_W, rows * TILE_H), (0, 0, 0))
    for index, tile in enumerate(tiles):
        left = (index % cols) * TILE_W + (TILE_W - tile.width) // 2
        top = (index // cols) * TILE_H + (TILE_H - tile.height) // 2
        sheet.paste(tile, (left, top))
    buffer = io.BytesIO()
    sheet.save(buffer, "JPEG", quality=_JPEG_QUALITY)
    return buffer.getvalue()


def picture(video=None, thumb=None) -> bytes:
    """One picture of the video for the AI to look at, or b"".

    Frames from the file itself say the most, so they are tried first;
    the thumbnail is the fallback for a video that has not been fetched
    yet. `thumb` may be a path or the picture bytes themselves.
    """
    if video:
        try:
            sheet = _grid(media.frames(video, _FRAMES))
            if sheet:
                return sheet
        except Exception:  # noqa: BLE001 - fall through to the thumbnail
            pass
    if thumb:
        try:
            raw = thumb.read_bytes() if hasattr(thumb, "read_bytes") \
                else thumb
            return _grid([raw])
        except Exception:  # noqa: BLE001 - no picture, then
            pass
    return b""


def _clean(text, limit: int) -> str:
    """A title or channel name made safe to quote inside the prompt.

    Length-capped, with quote marks softened so the value cannot break
    out of the quoted slot it is placed in. Titles come from the open
    internet and are treated as untrusted text.
    """
    return (text or "")[:limit].replace('"', "'")


def pick(title="", uploader="", video=None, thumb=None):
    """The id of the look the AI picks for this video, or None.

    None means "keep the usual look" and covers every failure: the AI
    unreachable, its answer not on the list, anything unexpected. The
    traceback is printed for whoever runs the server, but the video
    itself is never stopped over a brand kit.
    """
    offered = choices()
    try:
        sheet = picture(video, thumb)
        prompt = PROMPT.format(
            title=_clean(title, 200),
            uploader=_clean(uploader, 80),
            styles="\n".join(f"- {look_id}: {about}"
                             for look_id, about in offered.items()))
        # The schema only allows ids from the list, so even a creative
        # answer comes back as a look that exists -- and it is checked
        # against the list again below before being trusted.
        schema = {"type": "OBJECT",
                  "properties": {"id": {"type": "STRING",
                                        "enum": list(offered)}},
                  "required": ["id"]}
        answer, _model, _usage = brain.ask_ai(
            prompt, schema, purpose="Video: picking a brand kit",
            temperature=0.2, cheap=True,
            images=[(sheet, "image/jpeg")] if sheet else None)
        chosen = answer.get("id") if isinstance(answer, dict) else None
        return chosen if chosen in offered else None
    except Exception:  # noqa: BLE001 - the usual look, then
        traceback.print_exc()
        return None
