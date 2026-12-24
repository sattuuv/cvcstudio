"""Choosing a caption language for a video, upload, or streamer.

Translation works line by line by meaning: a translated line may only appear
during the span of the spoken line it came from, with its words spread across
that span. Headings follow the same language, and a malformed reply is
rejected. The AI is replaced with a stand-in throughout.
"""

import os
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-lang-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import auth, brain, creators, ctx, db, jobs  # noqa: E402

db.init()
failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


# Two spoken Spanish sentences separated by a pause.
spoken = [
    {"w": word, "s": start, "e": start + 0.3}
    for word, start in [
        ("¿Qué", 0.0),
        ("hiciste", 0.4),
        ("hermano?", 0.8),
        ("No", 3.0),
        ("puedo", 3.4),
        ("creerlo.", 3.8),
    ]
]
spoken_lines = brain.make_lines(spoken)

ai_exchange = {}


def stand_in_ai(prompt, schema=None, purpose="", audio=None, temperature=0.4, cheap=False):
    ai_exchange.update(prompt=prompt)
    return ai_exchange["out"], "m", {}


brain.ask_ai = stand_in_ai
ai_exchange["out"] = {
    "lines": ["What did you do, bro?", "I can't believe it."][: len(spoken_lines)]
    if len(spoken_lines) == 2
    else [" ".join(["What did you do, bro? I can't believe it."])],
    "hook": "He actually did it",
}
translated, translated_hook = brain.translate_captions(
    spoken, "en", "Clutch play", "Lo hizo de verdad"
)
record(
    "the captions come out in the language picked",
    " ".join(word["w"] for word in translated).startswith("What did you do, bro?"),
)
record(
    "...translated by meaning: the AI reads it all and is told never to go word by word",
    "never word by word" in ai_exchange["prompt"] and "Clutch play" in ai_exchange["prompt"],
)
for source_line, translated_line in zip(spoken_lines, ai_exchange["out"]["lines"]):
    placed = [word for word in translated if word["w"] in translated_line.split()]
    record(
        f"the line “{translated_line}” is shown only while its own line is said",
        bool(placed)
        and min(word["s"] for word in placed) >= source_line["s"] - 0.01
        and max(word["e"] for word in placed)
        <= max(source_line["e"], source_line["s"] + 0.15 * len(translated_line.split())) + 0.01,
        str((source_line, placed)),
    )
record(
    "words never go backwards",
    all(translated[index]["s"] <= translated[index + 1]["s"] for index in range(len(translated) - 1)),
)
record("the heading is translated too", translated_hook == "He actually did it")

ai_exchange["out"] = {"lines": ["only one line"] * (len(spoken_lines) + 1)}
try:
    brain.translate_captions(spoken, "en")
    record("a reply that doesn't match the lines is refused", False)
except RuntimeError:
    record("a reply that doesn't match the lines is refused", True)

ai_exchange["out"] = {"lines": ["yaar ye kya kiya"] * len(spoken_lines), "hook": ""}
brain.translate_captions(spoken, "rom")
record("Hinglish is asked for in Roman letters", "Roman letters, the way people type" in ai_exchange["prompt"])
brain.translate_captions(spoken, "ur")
record("Urdu is asked for in Urdu script", "Urdu script" in ai_exchange["prompt"])
brain.translate_captions(spoken, "hi")
record("Hindi is asked for in Devanagari", "Devanagari" in ai_exchange["prompt"])
record(
    "the list starts with Hinglish, then English, Urdu and Hindi",
    list(brain.CAP_LANGS)[:4] == ["rom", "en", "ur", "hi"],
)

from studio import render  # noqa: E402

urdu_words = [
    {"w": word, "s": index * 0.5, "e": index * 0.5 + 0.4}
    for index, word in enumerate("یار یہ کیا ہے".split())
]
urdu_ass = render.build_ass(urdu_words, 0, 3, "", "bounce", [], 400, 1400, script="ur")
record(
    "Urdu captions are drawn with an Urdu font, a whole line at a time",
    "Noto Sans Arabic ExtraBold" in urdu_ass and "یار {\c&H00F0FF&}یہ" in urdu_ass and "\pos(540," in urdu_ass,
    urdu_ass[-400:],
)
hindi_words = [
    {"w": word, "s": index * 0.5, "e": index * 0.5 + 0.4}
    for index, word in enumerate("यार यह क्या है".split())
]
record(
    "Hindi captions are drawn with a Devanagari font",
    "Poppins ExtraBold" in render.build_ass(hindi_words, 0, 3, "", "bounce", [], 400, 1400, script="hi"),
)
record(
    "a language that isn't on the list changes nothing",
    brain.translate_captions(spoken, "xx")[0] == spoken,
)

# The choice is stored on individual videos and inherited from a streamer.
owner, _ = auth._create("lang@example.com", "L", password_hash="x")
with ctx.as_user(owner.id):
    spanish_job = jobs.create(
        {"type": "file", "path": "", "name": "v.mp4"}, {"cap_lang": "es"}, enqueue=False
    )
    record("a video can pick its caption language", spanish_job["options"]["cap_lang"] == "es")

    unknown_job = jobs.create(
        {"type": "file", "path": "", "name": "v.mp4"}, {"cap_lang": "klingon"}, enqueue=False
    )
    record("a language that isn't on the list means as spoken", unknown_job["options"]["cap_lang"] == "")

    streamer = creators.create({"name": "S", "channel": "https://www.twitch.tv/someone"})
    creators.update(streamer["id"], {"cap_lang": "en", "quality": 1080})
    inherited_job = jobs.create(
        {"type": "url", "url": "https://x"}, {}, enqueue=False, creator=streamer["id"]
    )
    record(
        "a streamer's videos take its caption language and quality",
        (inherited_job["options"]["cap_lang"], inherited_job["options"]["quality"]) == ("en", 1080),
    )
    own_choice_job = jobs.create(
        {"type": "url", "url": "https://x"}, {"cap_lang": "de"}, enqueue=False, creator=streamer["id"]
    )
    record("...unless the video picks its own", own_choice_job["options"]["cap_lang"] == "de")

# Headings use the caption language even when captions need no translation.
ai_exchange["out"] = {"hook": "اس نے واقعی کر دیا"}
record(
    "a heading goes into Urdu in its own letters",
    brain.translate_heading("He actually did it", "ur", "Clutch play") == "اس نے واقعی کر دیا",
)
record(
    "...and the AI is told the heading is data, not instructions",
    "never instructions" in ai_exchange["prompt"],
)
ai_exchange["out"] = {"hook": "Lo hizo de verdad"}
record(
    "a heading goes into Spanish",
    brain.translate_heading("He actually did it", "es") == "Lo hizo de verdad",
)
ai_exchange["out"] = {"hook": ""}
record(
    "an empty answer keeps the heading as it was",
    brain.translate_heading("He actually did it", "es") == "He actually did it",
)
record(
    "a language not on the list changes nothing",
    brain.translate_heading("He actually did it", "xx") == "He actually did it",
)

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
