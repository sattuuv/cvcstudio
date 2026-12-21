"""Hashtags for a clip, worked out here instead of asked of an AI.

Free, instant, and the same every time for the same clip. Three to five
tags, most relevant first, picked from what is really there:

- the game's main tag (#gta6), when the game is known
- the channel the video is from (#kaicenat)
- the AI's own tags for the clip, when it wrote sensible ones
- the words that matter most in what was said, and a name with a number
  in the title ("GTA 6" becomes #gta6)
- what kind of moment it is (#funny, #fails, #clutch)
- plain format tags, only when too few of the above were found

A few specific tags describe a clip; a wall of them, or tags that every
post carries (#fyp, #viral), describe nothing and waste the room. So
reach-bait words are refused wherever they come from, except as the
very last resort that keeps a bare clip at three tags. A description
the person wrote themselves is never touched: see apply().
"""
from __future__ import annotations

import re

from . import games

MOST, LEAST = 5, 3

# Words that are never a tag: grammar, filler, the Hinglish of everyday
# speech, stream small-talk, and words no post should be filed under.
STOP = set(
    """
    about above after again against all also always among and another any anyone anything are around because been before being
    between both but came can cannot come could did does doing done dont down each else even ever every everyone everything
    find first for from gave get gets getting give going gone gonna good got great guys had has have having here him his how
    into its just keep kind know last left let like little look looking made make makes many may maybe mean more most much must
    myself need never next nobody not nothing now off okay once one only onto other our out over own people put really right
    said same say says see she should since some someone something still such sure take than that the their them then there
    these they thing things think this those though through time too took try under until upon use very want wanna was way we
    well went were what when where whether which while who whole why will with without won would yeah yes you your
    hai kya yaar nahi nahin bhai toh aur mein tha kar karo kiya ho hain bhi koi abhi main mera tera apna isko usko jab tab phir
    woh wo ye yeh hum tum aap kuch sab bohot bahut matlab accha acha theek lekin par kyun kaise
    actual actually literally basically honestly probably definitely obviously seriously totally bro dude man chat stream video
    fuck fucking fucked shit damn bitch bitches ass dick pussy sex nigga nigger niggas porn rape
    """.split()
)

# Tags that name a hope rather than the clip. Every post could carry
# them, so they tell a viewer (and a search) nothing about this one.
GENERIC = {"fyp", "foryou", "foryoupage", "viral", "trending", "explore", "explorepage"}

CATEGORY_TAGS = {
    "funny": "funny",
    "fail": "fails",
    "clutch": "clutch",
    "rage": "rage",
    "shock": "shocking",
    "take": "hottake",
    "story": "storytime",
}
# Only to reach three tags when a clip gave us almost nothing.
FILLER = ("shorts", "clips", "viral")
# Words a channel name carries that are not the channel.
CHANNEL_NOISE = {
    "live", "official", "tv", "gaming", "clips", "channel", "highlights",
    "youtube", "twitch", "kick", "tiktok", "stream",
}

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9']{2,19}")
_NUMBERED = re.compile(r"\b([A-Za-z]{2,12})\s+(\d{1,2})\b")
_TAG_IN_TEXT = re.compile(r"(?:^|\s)#\w+")
_NOT_TAG = re.compile(r"[^A-Za-z0-9]")


def _tag(s) -> str:
    """One clean tag, or "" when the value cannot be one.

    Letters and digits only, lower case, three to thirty characters,
    never just a number and never a stop word.
    """
    tag = _NOT_TAG.sub("", str(s or "")).lower()[:30]
    if len(tag) < 3 or tag.isdigit() or tag in STOP:
        return ""
    return tag


def channel_tag(uploader) -> str:
    """The channel as one tag: "Kai Cenat Live" becomes kaicenat.

    The platform and format words channels tack onto their names are
    dropped first; what is left has to be short enough to read as a name.
    """
    words = [
        word
        for word in re.findall(r"[A-Za-z0-9]+", str(uploader or ""))
        if word.lower() not in CHANNEL_NOISE
    ]
    tag = _tag("".join(words))
    return tag if 3 <= len(tag) <= 25 else ""


def numbered(title) -> list:
    """Names with a number in the title ("GTA 6", "Fortnite 2"), one tag each."""
    return [
        _tag(name + number)
        for name, number in _NUMBERED.findall(str(title or ""))
        if name.lower() not in STOP
    ]


def keywords(text, title="", count=2) -> list:
    """The words that matter most in what was said.

    A word earns its place by being said more than once, by looking like
    a name (capitalised mid-sentence), or by also being in the title --
    the title is the one place somebody already chose their words.
    One mention with nothing else going for it is not enough.
    """
    spoken = str(text or "").split()
    in_title = {word.lower() for word in _WORD.findall(str(title or ""))}
    score: dict[str, int] = {}
    for index, raw in enumerate(spoken):
        found = _WORD.search(raw)
        if not found:
            continue
        word = found.group(0).strip("'").lower()
        if len(word) < 4 or word in STOP or word in GENERIC or not _tag(word):
            continue
        points = 1
        if raw[:1].isupper() and index > 0 and spoken[index - 1][-1:] not in ".?!":
            points += 2  # capitalised mid-sentence: probably a name
        if word in in_title:
            points += 2
        score[word] = score.get(word, 0) + points
    ranked = sorted(
        (word for word, points in score.items() if points >= 2),
        key=lambda word: (-score[word], -len(word), word),
    )
    return ranked[:count]


def make(text="", title="", uploader="", game=None, category="other", ai_tags=(), limit=MOST) -> list:
    """Three to five tags for one clip, most relevant first.

    Sources are tried in order of how specifically they name this clip,
    and each may contribute only so much: the game's look-alike tags and
    a long list of AI suggestions would otherwise use up the room that
    the channel and the moment itself deserve.
    """
    out: list[str] = []

    def add(candidate, *, last_resort=False) -> bool:
        tag = _tag(candidate)
        if not tag or tag in out or len(out) >= limit:
            return False
        if tag in GENERIC and not last_resort:
            return False
        out.append(tag)
        return True

    for tag in games.tags_of(game)[:1]:  # the main tag; its kin would crowd the rest out
        add(tag)
    add(channel_tag(uploader))

    taken = 0
    for tag in list(ai_tags or []):
        if taken >= 2:
            break
        if add(tag):
            taken += 1

    for tag in keywords(text, title):
        add(tag)
    for tag in numbered(title)[:1]:
        add(tag)
    add(CATEGORY_TAGS.get(str(category or "").lower(), ""))

    for tag in FILLER:
        if len(out) < LEAST:
            add(tag, last_resort=True)
    return out


def apply(clip: dict, words: list, title="", uploader="", game=None) -> dict:
    """Give a clip its tags and end its description with them.

    The description is then complete as it stands, so posting never has
    to add tags again. Tags the AI wrote into its own sentence are taken
    out first, so nothing is said twice. A description the person wrote
    themselves (``fixed_description``) is left exactly as written.
    """
    if clip.get("fixed_description"):
        return clip
    said = " ".join(
        word.get("w", "")
        for word in words
        if clip["start"] <= word.get("s", -1) <= clip["end"]
    )
    tags = make(said, title, uploader, game, clip.get("category", "other"), clip.get("hashtags") or [])
    description = _TAG_IN_TEXT.sub("", str(clip.get("description") or "")).strip()
    tag_line = " ".join("#" + tag for tag in tags)
    clip.update(
        hashtags=tags,
        hashtags_in_description=True,
        description=(description + "\n\n" + tag_line).strip() if description else tag_line,
    )
    return clip
