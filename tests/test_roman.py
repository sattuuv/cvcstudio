"""Hindi and Urdu captions written in Roman letters (Hinglish).

The words and their timings stay the same; they are never translated. A
stand-in replaces the AI, so nothing leaves this machine.
"""

import os
import shutil
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-roman-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import brain, roman  # noqa: E402

failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


def timed_words(sentence):
    return [
        {"w": word, "s": index * 0.5, "e": index * 0.5 + 0.4}
        for index, word in enumerate(sentence.split())
    ]


def joined(words):
    return " ".join(word["w"] for word in words)


# The spelling conversion by itself.
for hindi_text, expected_roman in [
    ("चूना जो उसको", "chuna jo usko"),
    ("कहना करता समझना", "kahna karta samajhna"),
    ("आज", "aaj"),
    ("ज़िंदगी", "zindagi"),
    ("नहीं यार", "nahi yaar"),
    ("बात", "baat"),
    ("हमारा", "hamara"),
    ("GTA गेम में 1000", "GTA gem mein 1000"),
]:
    record(
        f"{hindi_text} -> {expected_roman}",
        roman.to_roman(hindi_text) == expected_roman,
        roman.to_roman(hindi_text),
    )
record(
    "English is left alone",
    roman.to_roman("Hello there, 25 cars!") == "Hello there, 25 cars!",
)


# With no AI available, local spelling still covers every word in place.
def unavailable_ai(*args, **kwargs):
    raise RuntimeError("The AI is not set up on this server.")


brain.ask_ai = unavailable_ai
hindi_source = timed_words("अरे चूना जो उसको लगा")
roman_output = brain.fix_caption_words(hindi_source, "test")
record(
    "without AI, Hindi captions come out in Roman letters",
    joined(roman_output) == "are chuna jo usko laga",
    joined(roman_output),
)
record(
    "...with every word at its own time",
    [(word["s"], word["e"]) for word in roman_output]
    == [(word["s"], word["e"]) for word in hindi_source],
)
record(
    "short clips are spelled out too",
    joined(brain.fix_caption_words(timed_words("जो उसको"), "")) == "jo usko",
)
urdu_output = joined(brain.fix_caption_words(timed_words("یار یہ کیا ہے بھائی"), ""))
record(
    "without AI, Urdu captions come out in Roman letters too",
    urdu_output == "yaar ye kya hai bhai",
    urdu_output,
)
record(
    "Urdu punctuation and digits become plain ones",
    roman.to_roman("ہاں، ۱۰۰۰ روپے؟") == "haan, 1000 rupay?",
    roman.to_roman("ہاں، ۱۰۰۰ روپے؟"),
)


# With an AI: accept its Hinglish, reject a translation, and still fix any
# words it leaves in Hindi or Urdu script. Other languages stay as spoken.
ai_answers = {}


def scripted_ai(prompt, schema=None, purpose=""):
    return ai_answers["now"], "m", 10


brain.ask_ai = scripted_ai
ai_answers["now"] = ["Arre", "choona", "jo", "usko", "laga."]
record(
    "the AI's Hinglish spelling is used",
    joined(brain.fix_caption_words(hindi_source, "")) == "Arre choona jo usko laga.",
)
ai_answers["now"] = ["Hey", "lime", "that", "him", "hit"]
translated_output = joined(brain.fix_caption_words(hindi_source, ""))
record(
    "a translation is refused: the word is spelled out instead",
    translated_output == "are chuna jo usko laga",
    translated_output,
)
ai_answers["now"] = ["Arre", "चूना", "jo", "usko", "laga"]
record(
    "Hindi the AI left in its script is still spelled out",
    joined(brain.fix_caption_words(hindi_source, "")) == "Arre chuna jo usko laga",
)
urdu_source = timed_words("یار یہ کیا ہے")
ai_answers["now"] = ["Yaar", "ye", "kya", "hai"]
record(
    "Urdu script becomes the AI's Roman spelling",
    joined(brain.fix_caption_words(urdu_source, "")) == "Yaar ye kya hai",
)
spanish_source = timed_words("hola amigo que pasa")
ai_answers["now"] = ["Hola", "amigo,", "¿qué", "pasa?"]
record(
    "Spanish stays Spanish",
    joined(brain.fix_caption_words(spanish_source, "")) == "Hola amigo, ¿qué pasa?",
)
ai_answers["now"] = ["one", "two"]
record(
    "an answer of the wrong length keeps the words, in Roman letters",
    joined(brain.fix_caption_words(hindi_source, "")) == "are chuna jo usko laga",
)

# Text the AI writes for display follows the same rule.
tidied_clip = brain._tidy(
    {
        "hook": "चूना लगा",
        "title": "उसको चूना",
        "highlight_words": ["चूना", "boss"],
        "score": 90,
    },
    1,
    20,
)
record(
    "hook, title and highlighted words are in Roman letters",
    (tidied_clip["hook"], tidied_clip["title"], tidied_clip["highlight_words"])
    == ("Chuna laga", "usko chuna", ["chuna", "boss"]),
    str(tidied_clip),
)

# Latin-script languages stay as said; Hindi and Urdu stay too, in Roman
# letters; the remaining languages become English.
record(
    "which languages become English (Hindi and Urdu stay, in Roman letters)",
    [brain.needs_translation(code) for code in ("en", "en-US", "hi", "ur", "es", "pt-BR", "ar", "ja", "")]
    == [False, False, False, False, False, False, True, True, False],
)


def ai_by_purpose(prompt, schema=None, purpose=""):
    if purpose == "Caption translation":
        line_count = int(prompt.split("Lines (")[1].split(")")[0])
        return [f"English line {index + 1}" for index in range(line_count)], "m", 10
    return ai_answers["now"], "m", 10


brain.ask_ai = ai_by_purpose
spanish_timed = [
    {"w": word, "s": start, "e": start + 0.4}
    for word, start in (
        ("hola", 0.0),
        ("amigo", 0.5),
        ("que", 1.0),
        ("pasa", 1.5),
        ("hoy.", 2.0),
        ("vamos", 5.0),
        ("a", 5.5),
        ("ganar", 6.0),
        ("esto", 6.5),
    )
]
youtube_english_words = [
    {"w": word, "s": index * 0.5, "e": index * 0.5 + 0.4}
    for index, word in enumerate("hi friend what is up today".split())
]
ai_answers["now"] = ["Hi", "friend,", "what", "is", "up", "today?"]
ai_answers["now"] = ["Hola", "amigo,", "¿qué", "pasa", "hoy?", "Vamos", "a", "ganar", "esto."]
spanish_result = brain.english_captions(
    spanish_timed, "es", "", youtube_english=lambda: youtube_english_words
)
record(
    "Spanish stays Spanish, in its own spelling, even when YouTube has English",
    joined(spanish_result) == "Hola amigo, ¿qué pasa hoy? Vamos a ganar esto.",
    joined(spanish_result),
)

hindi_timed = [
    {"w": word, "s": start, "e": start + 0.4}
    for word, start in (
        ("यार", 0.0),
        ("ये", 0.5),
        ("क्या", 1.0),
        ("है", 1.5),
        ("भाई", 5.0),
        ("चलो", 5.5),
    )
]
hindi_result = brain.english_captions(hindi_timed, "hi", "", youtube_english=lambda: None)
record(
    "Hindi stays Hindi, in Roman letters (Hinglish), never translated",
    joined(hindi_result) == "yaar ye kya hai bhai chalo",
    joined(hindi_result),
)
record(
    "...each word on its own moment",
    [word["s"] for word in hindi_result] == [0.0, 0.5, 1.0, 1.5, 5.0, 5.5],
    str(hindi_result),
)
hindi_result = brain.english_captions(
    hindi_timed, "hi", "", youtube_english=lambda: youtube_english_words
)
record(
    "...even when YouTube has English captions",
    joined(hindi_result) == "yaar ye kya hai bhai chalo",
    joined(hindi_result),
)

brain.ask_ai = unavailable_ai
arabic_source = timed_words("مرحبا يا صديقي كيف حالك")
arabic_result = brain.english_captions(arabic_source, "ar", "", youtube_english=lambda: None)
record(
    "Arabic with neither: still in English letters",
    not any(roman.needs_roman(word["w"]) for word in arabic_result) and len(arabic_result) == 5,
    joined(arabic_result),
)
short_hindi_result = brain.english_captions(timed_words("जो उसको"), "hi", "")
record(
    "Hindi with no AI at all: never drawn in its own script, spelled in Roman letters",
    joined(short_hindi_result) == "jo usko",
    joined(short_hindi_result),
)

brain.ask_ai = ai_by_purpose
ai_answers["now"] = ["Hello", "there", "friend."]
record(
    "English stays English",
    joined(brain.english_captions(timed_words("hello there friend"), "en", ""))
    == "Hello there friend.",
)

print("ALL PASSED" if not failures else f"{len(failures)} failed")
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if failures else 0)
