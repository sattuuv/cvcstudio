"""Hashtags chosen without asking an AI.

Three to five fitting tags are picked from the game, the channel, words
repeated in the clip, its kind, and any sensible tags the AI suggested,
skipping rude words, filler, repeats, and junk. The tags are appended to
the description unless the person wrote that description themselves, in
which case it is left exactly as written. Everything runs locally.
"""
import os
import shutil
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-tags-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import db, hashtags, posting  # noqa: E402

db.init()
failures = []


def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(label)


HEADLINE = "Kai Cenat's First Time Playing GTA 6!"
SPOKEN = (
    "Yo they locked me up bro. Actual prison, actual Prison man. "
    "I'm not going back to the prison. Fuck that shit, the cop said stick up"
)

chosen = hashtags.make(SPOKEN, HEADLINE, "Kai Cenat Live", "GTA 6", "funny", ["GTA6", "gaming", "x"])
verify("three to five tags", 3 <= len(chosen) <= 5, str(chosen))
verify("the game comes first", chosen[0] == "gta6", str(chosen))
verify("the channel is a tag", "kaicenat" in chosen, str(chosen))
verify("a word said again and again is a tag", "prison" in chosen, str(chosen))
verify(
    "no rude words and no filler words",
    not set(chosen) & {"fuck", "shit", "actual", "they", "that"},
    str(chosen),
)
verify("no tag repeats", len(set(chosen)) == len(chosen))
verify(
    "the AI's own sensible tags are used, its junk is not",
    "gaming" in chosen and "x" not in chosen,
    str(chosen),
)
verify(
    "a name with a number in the title is a tag",
    "gta6" in hashtags.make("", HEADLINE, "", None),
    str(hashtags.make("", HEADLINE, "", None)),
)
verify("with nothing to go on there are still three", len(hashtags.make()) == 3, str(hashtags.make()))
verify(
    "a clip's kind can be a tag",
    "fails" in hashtags.make("hello there", "Some video", "Some Channel", None, "fail"),
)
verify(
    "every tag is plain letters and digits",
    all(tag.isalnum() and tag == tag.lower() for tag in chosen),
    str(chosen),
)
verify(
    "a channel name loses its Live and Official",
    (hashtags.channel_tag("Kai Cenat Live"), hashtags.channel_tag("Pewdiepie Official"))
    == ("kaicenat", "pewdiepie"),
)
verify(
    "at most five even with many to choose from",
    len(
        hashtags.make(
            SPOKEN,
            HEADLINE,
            "Kai Cenat",
            "GTA 6",
            "funny",
            ["a1b", "c2d", "e3f", "g4h", "i5j", "k6l"],
        )
    )
    == 5,
)

newline = chr(10)
timed_words = [
    {"w": word, "s": 10 + index, "e": 10.5 + index}
    for index, word in enumerate(SPOKEN.split())
]

clip = {
    "start": 10,
    "end": 40,
    "category": "fail",
    "description": "Kai gets stuck up #gta",
    "hashtags": ["GTA6"],
}
hashtags.apply(clip, timed_words, HEADLINE, "Kai Cenat Live", "GTA 6")
verify(
    "the tags end the description",
    clip["description"].startswith("Kai gets stuck up" + newline * 2 + "#gta6 ")
    and clip["description"].count("#") == len(clip["hashtags"]),
    clip["description"],
)
verify(
    "a tag the AI wrote into its sentence is not said twice",
    clip["description"].count("#gta ") == 0
    and "#gta" not in clip["description"].split(newline * 2)[0],
)
verify(
    "the clip is marked, so posting does not add them again",
    clip["hashtags_in_description"] is True
    and posting._caption(clip, {"post_footer": ""}) == clip["description"],
)

hand_written = {
    "start": 10,
    "end": 40,
    "description": "My own text #mine",
    "fixed_description": True,
    "hashtags": ["old"],
}
hashtags.apply(hand_written, timed_words, HEADLINE, "Kai Cenat Live", "GTA 6")
verify(
    "a description the person wrote is left exactly as it is",
    hand_written["description"] == "My own text #mine"
    and hand_written["hashtags"] == ["old"]
    and "hashtags_in_description" not in hand_written,
)

no_description = {"start": 10, "end": 40, "description": "", "hashtags": []}
hashtags.apply(no_description, timed_words, HEADLINE, "Kai Cenat Live", "GTA 6")
verify(
    "with no description at all, the tags are the description",
    no_description["description"].startswith("#") and newline not in no_description["description"],
    no_description["description"],
)
verify(
    "a clip made before this keeps posting as it did",
    posting._caption({"description": "D", "hashtags": ["a", "b"]}, {"post_footer": "F"})
    == "D" + newline * 2 + "#a #b" + newline * 2 + "F",
)

print("ALL PASSED" if not failures else f"{len(failures)} failed")
db.engine.dispose()
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if failures else 0)
