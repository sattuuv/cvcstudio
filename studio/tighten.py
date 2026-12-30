"""Tighten a finished clip: long pauses and filler words, review-first.

Nothing here cuts anything by itself. ``look`` only *proposes* cuts --
long silences found in the clip's own sound (ffmpeg's silencedetect)
and filler words ("um", "uh", "matlab"...) found in its caption words
-- and the person ticks which ones to take. Applying the ticked cuts
makes a *new* clip beside the original (see ``jobs.tighten_clip``);
the original file is never touched, so a bad cut costs nothing.

All times are on the finished clip's own clock (0 = its first frame),
the same clock the Studio's cuts use. The burned-in captions travel
with the frames they are drawn on, so they stay in sync by
construction; ``remap_words`` keeps the caption *words* (the .srt
download, the export pack) on the tightened clock too.
"""

import math
import re
import subprocess
from pathlib import Path

from . import media

# Filler words offered by default. Deliberately short and safe: words
# that are almost never the point of a sentence. "like" and "actually"
# are not here -- they carry meaning too often. Hinglish speakers'
# "matlab" (and its Devanagari spelling, for Hindi captions that were
# not romanised) is the classic one. The list is the person's to edit.
DEFAULT_FILLERS = ("um", "uh", "umm", "uhh", "hmm", "hm", "er", "erm",
                   "matlab", "मतलब", "हम्म")

MIN_SILENCE = 0.8        # a pause this long (seconds) is worth proposing
PAD = 0.15               # pause left either side of a cut, so speech breathes
NOISE_DB = -35           # quieter than this counts as silence
MIN_CUT = 0.25           # shorter proposals are not worth a jump cut
MAX_CUTS = 40            # a review list longer than this is not reviewable
                         # (and the Studio's own cuts stop at 40 too)


def _num(value, lo, hi, fallback):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return max(lo, min(hi, number)) if math.isfinite(number) else fallback


def clean_options(raw) -> dict:
    """The person's choices, checked: how long a pause must be, how much
    pause to leave, whether filler words count, and which words they are."""
    raw = raw if isinstance(raw, dict) else {}
    fillers = raw.get("filler_words")
    if isinstance(fillers, str):
        fillers = re.split(r"[,\s]+", fillers)
    words = []
    for word in fillers if isinstance(fillers, list) else []:
        word = _norm(word)
        if word and word not in words:
            words.append(word)
    return {
        "min_silence": round(_num(raw.get("min_silence"), 0.4, 3.0, MIN_SILENCE), 2),
        "pad": round(_num(raw.get("pad"), 0.0, 0.5, PAD), 2),
        "noise_db": round(_num(raw.get("noise_db"), -60, -15, NOISE_DB)),
        "fillers": bool(raw.get("fillers", True)),
        "filler_words": words[:40] or list(DEFAULT_FILLERS),
    }


def _norm(word) -> str:
    """A caption word as it is compared: lower case, no punctuation."""
    return re.sub(r"[^\w']", "", str(word or "").strip().lower(),
                  flags=re.UNICODE).strip("'")


# --------------------------------------------------------------- silences

_START = re.compile(r"silence_start:\s*([0-9.]+)")
_END = re.compile(r"silence_end:\s*([0-9.]+)")


def parse_silencedetect(text: str, duration: float = 0.0) -> list:
    """(start, end) silences from ffmpeg silencedetect output.

    A silence still running at the end of the file has no
    ``silence_end`` line; it is closed at ``duration`` when known.
    """
    spans, opened = [], None
    for line in str(text or "").splitlines():
        if (m := _START.search(line)):
            opened = float(m.group(1))
        elif (m := _END.search(line)) and opened is not None:
            spans.append((opened, float(m.group(1))))
            opened = None
    if opened is not None and duration > opened:
        spans.append((opened, float(duration)))
    return [(round(a, 3), round(b, 3)) for a, b in spans if b > a]


def silence_cuts(spans, duration, min_silence=MIN_SILENCE, pad=PAD) -> list:
    """Proposed cuts inside long silences, leaving ``pad`` of pause at
    each end (none at the clip's own edges: dead air there is all cut)."""
    cuts = []
    for start, end in spans:
        if end - start < min_silence:
            continue
        a = start if start <= pad else start + pad
        b = end if end >= duration - pad else end - pad
        if b - a >= MIN_CUT:
            cuts.append({"start": round(a, 3), "end": round(b, 3),
                         "type": "silence", "label": "Long pause"})
    return cuts


def detect_silences(path: Path, duration: float, opts: dict) -> list:
    """Long silences in the clip file itself, as proposed cuts."""
    # Ask ffmpeg for slightly shorter silences than the threshold: the
    # pad is taken off afterwards, and a pause just over the line must
    # still be found whole.
    ask = max(0.2, opts["min_silence"] - 0.1)
    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "info", "-i", str(path), "-vn",
             "-af", f"silencedetect=noise={opts['noise_db']}dB:d={ask:.2f}",
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=600,
            creationflags=media.NO_WINDOW)
    except (subprocess.SubprocessError, OSError) as e:
        raise RuntimeError("The clip's sound couldn't be checked for pauses. "
                           "Try again in a moment.") from e
    spans = parse_silencedetect(result.stderr, duration)
    return silence_cuts(spans, duration, opts["min_silence"], opts["pad"])


# ---------------------------------------------------------------- fillers

def filler_cuts(words, filler_words) -> list:
    """Proposed cuts over filler words in the caption words.

    A hair of room is taken either side so the word's tail does not
    survive as a click; neighbouring fillers ("um, uh") merge later.
    """
    wanted = {_norm(w) for w in filler_words or []} - {""}
    cuts = []
    for word in words or []:
        try:
            start, end = float(word["s"]), float(word["e"])
        except (TypeError, ValueError, KeyError):
            continue
        text = _norm(word.get("w"))
        if text in wanted and end > start:
            cuts.append({"start": round(max(0.0, start - 0.03), 3),
                         "end": round(end + 0.03, 3),
                         "type": "filler", "label": f"“{word.get('w', text)}”"})
    return cuts


# ------------------------------------------------------------------ merge

def merge_cuts(cuts, duration) -> list:
    """Overlapping proposals become one cut; each gets a stable id the
    page ticks and the server re-checks when applying."""
    merged = []
    for cut in sorted(cuts or [], key=lambda c: (c["start"], c["end"])):
        start = max(0.0, min(float(cut["start"]), duration))
        end = max(0.0, min(float(cut["end"]), duration))
        if end - start < 0.05:
            continue
        if merged and start <= merged[-1]["end"] + 0.02:
            last = merged[-1]
            last["end"] = max(last["end"], end)
            if cut["type"] not in last["type"]:
                last["type"] = "silence+filler"
                last["label"] = "Pause and filler"
            elif cut["type"] == "filler" and "“" in cut["label"] \
                    and cut["label"] not in last["label"]:
                last["label"] = (last["label"] + " " + cut["label"])[:60]
        else:
            merged.append({"start": start, "end": end,
                           "type": cut["type"], "label": cut["label"]})
    out = []
    for cut in merged[:MAX_CUTS]:
        cut = {**cut, "start": round(cut["start"], 3), "end": round(cut["end"], 3)}
        cut["dur"] = round(cut["end"] - cut["start"], 3)
        cut["id"] = f"{cut['type']}-{cut['start']:.2f}-{cut['end']:.2f}"
        out.append(cut)
    return out


def look(path: Path, duration: float, words, raw_options) -> dict:
    """Every proposed cut for one finished clip, plus what they save.

    Proposals only: applying is a separate, explicit step.
    """
    opts = clean_options(raw_options)
    cuts = detect_silences(path, duration, opts)
    if opts["fillers"]:
        cuts += filler_cuts(words, opts["filler_words"])
    cuts = merge_cuts(cuts, duration)
    saved = round(sum(c["dur"] for c in cuts), 3)
    return {"duration": round(duration, 3), "cuts": cuts, "saved": saved,
            "kept": round(max(0.0, duration - saved), 3), "options": opts}


def chosen(cuts, ids) -> list:
    """The ticked proposals, by id. Ids that match nothing (the clip
    changed since the list was made) are dropped, never guessed at."""
    wanted = {str(i) for i in ids} if isinstance(ids, list) else set()
    return [c for c in cuts if c["id"] in wanted]


# ------------------------------------------------------------- remapping

def _spans(cuts) -> list:
    """Cut spans as sorted, merged (start, end), from proposals or stored
    pairs. Overlapping spans become one, so the shared stretch is only
    ever taken out once when times are remapped."""
    spans = []
    for cut in cuts or []:
        try:
            if isinstance(cut, dict):
                a, b = float(cut["start"]), float(cut["end"])
            else:
                a, b = float(cut[0]), float(cut[1])
        except (TypeError, ValueError, KeyError, IndexError):
            continue
        if b > a and math.isfinite(a) and math.isfinite(b):
            spans.append((a, b))
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def map_time(t: float, cuts) -> float:
    """Where a moment on the old clock lands once the cuts are taken out.
    A moment inside a cut lands where playback resumes."""
    gone = 0.0
    for a, b in _spans(cuts):
        if t <= a:
            break
        gone += min(t, b) - a
    return round(max(0.0, t - gone), 3)


def remap_words(words, cuts) -> list:
    """Caption words on the tightened clock: words inside a cut (the
    filler words themselves) go, the rest move earlier by the time
    taken out before them, so captions stay with the speech."""
    spans = _spans(cuts)
    if not spans:
        return list(words or [])
    out = []
    for word in words or []:
        try:
            start, end = float(word["s"]), float(word["e"])
        except (TypeError, ValueError, KeyError):
            continue
        if any(a - 0.02 <= start and end <= b + 0.02 for a, b in spans):
            continue                      # spoken inside a cut: gone
        new_start, new_end = map_time(start, spans), map_time(end, spans)
        if new_end - new_start < 0.02:
            continue                      # squeezed out by the cuts
        out.append({**word, "s": new_start, "e": new_end})
    return sorted(out, key=lambda w: w["s"])
