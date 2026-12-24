"""Recognising which game a gaming stream is playing.

The detected game shapes the extra guidance the model reads and the tags
attached to every post. Also covered: a live session picking the game up
from its title, chat membership handed out as a copy, a slow model answer
never stalling the recording, hand-picked clips surviving a model failure,
and chat names being trimmed on a long stream.

Everything runs in-process against a fresh data folder.
"""

import os
import sys
import tempfile
import time
from unittest.mock import patch

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-games-")
sys.path.insert(0, ".")

from studio import brain, games, live  # noqa: E402

failures = []


def check(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


def idle_session(title, game=""):
    """A session object that records nothing; only its game logic is used."""
    return live.Session(
        {"title": title, "uploader": "someone",
         "dir": tempfile.mkdtemp(prefix="pc-games-live-"), "creator": "", "ai": {},
         "source": {"url": "", "name": title}},
        {"game": game},
    )


# Reading the game out of a stream title.
for label, title, expected in [
    ("GTA 6 in a title is GTA VI", "CLICK THIS STREAM IF YOU WANT GTA 6!", "Grand Theft Auto VI"),
    ("spelled out is GTA VI", "grand theft auto vi lets go", "Grand Theft Auto VI"),
    ("GTA 5 is GTA V", "GTA V RP tonight", "Grand Theft Auto V"),
    ("gta5 and gta online are GTA V", "gta5 gta online", "Grand Theft Auto V"),
    ("another game is found", "Fortnite ranked", "Fortnite"),
    ("a chat stream has no game", "just chatting with friends", None),
    ("GTA 60 seconds is not a game", "GTA 60 seconds of gameplay", None),
]:
    check(label, games.detect(title)[0], expected)

# Tags derived from the game.
check("a GTA VI post carries the GTA VI tags", "GTA6" in games.tags_of("gta 6"), True)
check("the tags do not double up", games.tags_of("GTA6Launch") == games.tags_of("gta 6"), True)
check("an unknown game has no tags", games.tags_of("Hades II"), ["HadesII"])
# A tag containing a space would break apart when posted, so none may.
cyberpunk_tags = brain._tidy({"hashtags": []}, 0, 1, game="cyberpunk 2077")["hashtags"]
check("every tag a post carries is one word",
      all(tag and " " not in tag and "#" not in tag for tag in cyberpunk_tags), True)

# Merging game tags into whatever the model wrote.
tidied = brain._tidy(
    {"start": 1, "end": 9, "score": 80, "category": "clutch", "hook": "one vs three",
     "title": "He got them all", "description": "three of them",
     "hashtags": ["Gaming", "FPS"], "highlight_words": ["three"]},
    1, 9, game="gta 6")
check("the game's tags are added to the post", "GTA6" in tidied["hashtags"], True)
check("the AI's own tags are kept",
      "Gaming" in tidied["hashtags"] and "FPS" in tidied["hashtags"], True)
check("the game's tags are not written twice", tidied["hashtags"].count("GTA6"), 1)

without_game = brain._tidy(
    {"start": 1, "end": 9, "score": 80, "category": "clutch", "hook": "x", "title": "t",
     "description": "d", "hashtags": ["Gaming"], "highlight_words": []},
    1, 9)
check("a stream with no game gets no game tags", "GTA6" in without_game["hashtags"], False)

# Guidance handed to the model.
extra_rules = brain._game_rules("gta 6")
check("the game is named in the extra rules", "Grand Theft Auto VI" in extra_rules, True)
check("the tags are named in the extra rules", "GTA6" in extra_rules, True)
check("a stream with no game gets no extra rules", brain._game_rules(""), "")

# A live session resolving its own game.
check("a live session finds the game in its title",
      idle_session("CLICK THIS STREAM IF YOU WANT GTA 6!")._game(), "Grand Theft Auto VI")
check("the creator's own setting wins over the title",
      idle_session("just chatting", "gta 6")._game(), "Grand Theft Auto VI")
check("a live stream with no game in it says so", idle_session("morning everyone")._game(), "")

# Short names that usually mean something else stay undetected.
check("'rust' is not read as the game Rust",
      games.detect("Rust removal and restoration")[0], None)
check("'the finals' is not read as a game",
      games.detect("The finals of the world cup")[0], None)

# Chat membership is copied out, so callers cannot mutate the original.
session = idle_session("morning everyone")
session.chat_users[5] = {"someone"}
snapshot = session.chat_people()
snapshot[5].add("not really there")
check("the people in chat are a copy", session.chat_users[5], {"someone"})

# Asking the model happens off the recording path, and never twice at once.
session = idle_session("morning everyone")
session._ai_check = lambda *args, **kwargs: time.sleep(2)
started = time.time()
session._ask_ai()
check("asking the AI does not hold up the recording", time.time() - started < 0.5, True)
started = time.time()
session._ask_ai()
check("a second ask does not pile up",
      time.time() - started < 0.5 and session.ai_busy > 0, True)

# A hand-picked moment is still clipped when the model cannot describe it.
produced = []
session = idle_session("morning everyone")
session.words = [{"w": "hello", "s": 0.5, "e": 0.9, "p": 0}]
session.t_done, session.samples = 10.0, 10 * 16000
session._add_clip = produced.append
session.manual.append({"start": 0.0, "end": 2.0})
with patch.object(brain, "describe", side_effect=RuntimeError("The AI did not answer")):
    session._manual_step()
check("a hand-picked clip is made when the AI fails", len(produced), 1)
check("it is made without a hook rather than not at all", produced and produced[0]["hook"], "")
check("the failure is remembered",
      "AI did not answer" in (session.job["ai"]["last_error"] or ""), True)

# Hours of chat must not mean a retained name for every second.
names_by_second, kept_until = {}, 0
for second in range(0, 3000):
    names_by_second.setdefault(second, set()).add(f"person{second}")
    kept_until = live._trim_names(names_by_second, second, kept_until)
check("the chat names of a whole stream are not kept", len(names_by_second) <= 700, True)
check("the last few minutes of them still are",
      2999 in names_by_second and min(names_by_second) >= 2999 - 660, True)
check("the dict is not walked on every message",
      live._trim_names(names_by_second, 3005, 2999), 2999)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
