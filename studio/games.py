"""Naming the game a stream is playing, from the words around it.

A gaming stream usually says which game it is -- in its title, in the
category the platform shows, in the channel name. Knowing the game is
worth two things: the AI can be told what kind of moment it is judging
(a clutch means something different from a talking segment), and the
post can carry the tags people actually search for (#GTA6) instead of
only #gaming.

This is a hint for the copy, never a filter. A chat stream whose title
mentions GTA 6 still gets clipped; it just gets GTA tags. And a word
that only sometimes means a game ("rust", "the finals") is deliberately
left out of the table: a missed game costs a tag, a wrong one puts
someone else's game on the post.
"""
from __future__ import annotations

import re

# Each row: the game's proper name, the spellings that mean it in a
# title, and the tags its posts should carry, best first.
GAMES: list[tuple[str, list[str], list[str]]] = [
    ("Grand Theft Auto VI",
     ["grand theft auto vi", "grand theft auto 6", "gta vi", "gta 6", "gta6"],
     ["GTA6", "GTA6Game", "ViceCity", "RockstarGames", "GTA6Launch"]),
    ("Grand Theft Auto V",
     ["grand theft auto v", "grand theft auto 5", "gta online", "gta v", "gta 5", "gta5", "gtav"],
     ["GTA5", "GTAOnline", "RockstarGames", "GTA5RP"]),
    ("Grand Theft Auto IV",
     ["grand theft auto iv", "gta 4", "gta4"],
     ["GTA4", "RockstarGames"]),
    ("Fortnite", ["fortnite"], ["Fortnite", "FortniteOG", "BattleRoyale"]),
    ("Minecraft", ["minecraft"], ["Minecraft", "MinecraftGame"]),
    ("Valorant", ["valorant"], ["Valorant", "ValRadiant"]),
    ("League of Legends",
     ["league of legends", "league of legend"],
     ["LeagueOfLegends", "LoL", "RiotGames"]),
    ("Counter-Strike",
     ["counter-strike", "counter strike", "cs2", "csgo"],
     ["CS2", "CounterStrike", "Esports"]),
    ("Elden Ring", ["elden ring"], ["EldenRing", "SoulsLike", "FromSoftware"]),
    ("Palworld", ["palworld"], ["Palworld", "Survival"]),
    ("Call of Duty", ["call of duty", "warzone"], ["CallOfDuty", "Warzone", "COD"]),
    ("Helldivers 2", ["helldivers 2", "helldivers2"], ["Helldivers2", "StarshipTroopers", "CoOp"]),
    ("Cyberpunk 2077", ["cyberpunk 2077", "cyberpunk"], ["Cyberpunk2077", "NightCity"]),
    ("Starfield", ["starfield"], ["Starfield", "Bethesda"]),
    ("Black Myth Wukong", ["black myth", "wukong"], ["BlackMythWukong", "ActionRPG"]),
    ("Marvel Rivals", ["marvel rivals"], ["MarvelRivals", "Heroes"]),
    ("Overwatch 2", ["overwatch 2", "overwatch"], ["Overwatch2", "OW2", "Blizzard"]),
    ("ARK", ["ark: survival", "ark survival"], ["ARK", "Survival"]),
    ("Dead by Daylight", ["dead by daylight"], ["DeadByDaylight", "Asymmetric"]),
    ("Rocket League", ["rocket league"], ["RocketLeague", "CarSports"]),
    ("Apex Legends", ["apex legends"], ["ApexLegends", "EApex"]),
    ("PUBG", ["pubg", "playerunknown"], ["PUBG", "BattleRoyale"]),
    ("Grand Theft Auto: San Andreas",
     ["grand theft auto san andreas", "gta sa"],
     ["GTA", "SanAndreas"]),
]

# For a stream whose game nobody can name.
GENERIC = ["Gaming", "Gameplay", "GamingClips", "StreamHighlights"]

_NOT_WORD = re.compile(r"[^a-z0-9]+")


def _norm(text: str) -> str:
    """Lower-case words separated by single spaces; punctuation dropped.

    "GTA 6!!" and "gta-6" both become "gta 6", so one spelling in the
    table covers however the streamer typed it.
    """
    return _NOT_WORD.sub(" ", str(text or "").lower()).strip()


# Every spelling that means a game, longest first. Length is what makes
# "grand theft auto vi" win over a shorter spelling inside it, and the
# table order breaks ties, so the earlier game keeps a shared word.
_ALIASES: list[tuple[str, str, list[str]]] = sorted(
    ((alias, name, tags) for name, aliases, tags in GAMES for alias in aliases),
    key=lambda row: -len(row[0]),
)

# Look-ups by exact spelling, built once. First row wins a shared key
# (two games both carry #Survival; the earlier one answers for it),
# which is the same answer a walk down the table would give.
_BY_SPELLING: dict[str, tuple[str, list[str]]] = {}
_BY_ANY_WORD: dict[str, tuple[str, list[str]]] = {}
for _name, _aliases, _tags in GAMES:
    for _word in [_name, *_aliases]:
        _BY_SPELLING.setdefault(_norm(_word), (_name, _tags))
        _BY_ANY_WORD.setdefault(_norm(_word), (_name, _tags))
    for _word in _tags:
        _BY_ANY_WORD.setdefault(_norm(_word), (_name, _tags))
del _name, _aliases, _tags, _word


def detect(*texts) -> tuple[str | None, list[str]]:
    """The game named in the text, and the tags that belong on its posts.

    Several texts may be given (title, channel, category); they are read
    as one. A spelling only counts as whole words, so "GTA 60 seconds"
    is not GTA 6. Returns (None, []) when no known game is named.
    """
    haystack = _norm(" ".join(str(text or "") for text in texts))
    if not haystack:
        return None, []
    padded = f" {haystack} "
    for alias, name, tags in _ALIASES:
        if f" {_norm(alias)} " in padded:
            return name, list(tags)
    return None, []


def name_of(game: str | None) -> str:
    """The game's proper name, from its name or any spelling of it.

    A game nobody knows is handed back as typed (trimmed), so the AI is
    still told what the person said rather than nothing.
    """
    if not game:
        return ""
    found = _BY_SPELLING.get(_norm(game))
    return found[0] if found else str(game)[:40]


def tags_of(game: str | None) -> list[str]:
    """The tags for a game, named in full, short, or by one of its tags.

    An unknown game becomes a single tag made from its own name
    ("Hades II" -> ["HadesII"]) -- one word, because a hashtag with a
    space in it arrives broken.
    """
    if not game:
        return []
    found = _BY_ANY_WORD.get(_norm(game))
    if found:
        return list(found[1])
    squashed = re.sub(r"\W", "", str(game))[:30]
    return [squashed] if squashed else []
