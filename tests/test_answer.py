"""Model replies are messy: prose around the JSON, a second object trailing
it, or a code fence wrapping it. Parsing should find the intended object
inside that clutter, and a hand-picked clip should survive empty or failed
model answers. In-process, scratch data folder."""

import os
import sys
import tempfile
from unittest.mock import patch

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-answer-")
sys.path.insert(0, ".")

from studio.ai import _parse  # noqa: E402


class Verdicts:
    def __init__(self):
        self.missed = []

    def expect_equal(self, label, actual, expected=True):
        passed = expected(actual) if callable(expected) else actual == expected
        suffix = "" if passed else f"   got {actual!r}"
        print(("PASS " if passed else "FAIL ") + label + suffix)
        if not passed:
            self.missed.append(label)


# Each row: label, raw reply text, items that must come back.
PARSE_CASES = [
    ("plain JSON is read", '{"items":[{"hook":"A"}]}', [{"hook": "A"}]),
    ("a sentence in front is ignored", 'Here you go: {"items":[{"hook":"B"}]}', [{"hook": "B"}]),
    ("a sentence after is ignored", '{"items":[{"hook":"C"}]} Hope that helps!', [{"hook": "C"}]),
    (
        "a second object after the first is ignored",
        '{"items":[{"hook":"D"}]}\n{"items":[{"hook":"E"}]}',
        [{"hook": "D"}],
    ),
    ("a code fence around it is ignored", '```json\n{"items":[{"hook":"F"}]}\n```', [{"hook": "F"}]),
    (
        "two objects in one line: the first is read",
        '{"items":[{"hook":"H"}]} and {"items":[{"hook":"I"}]}',
        [{"hook": "H"}],
    ),
]

SPOKEN_WORDS = "Okay, I hope. You are all planning wild night out there. You can"


def sample_item():
    return {
        "start": 0,
        "end": 0,
        "score": 70,
        "category": "funny",
        "hook": "WILD NIGHT",
        "title": "T",
        "description": "D",
        "hashtags": ["Gaming"],
        "highlight_words": [],
    }


def describe_with_stubbed_ai(side_effect):
    """Run brain.describe with ask_ai replaced; return (clip, mock)."""
    from studio import brain

    with patch.object(brain, "ask_ai", side_effect=side_effect) as stub:
        clip = brain.describe(SPOKEN_WORDS, "GTA V #16", "Chan")
    return clip, stub


def main():
    verdicts = Verdicts()

    for label, raw_reply, expected_items in PARSE_CASES:
        verdicts.expect_equal(label, _parse(raw_reply), expected_items)

    try:
        _parse('{"items":[{"hook":"G"}]')
        verdicts.expect_equal("an answer with no closing bracket is refused", False, True)
    except Exception:
        verdicts.expect_equal("an answer with no closing bracket is refused", True, True)

    # An empty first answer earns exactly one retry, and its result is used.
    clip, stub = describe_with_stubbed_ai([([], "m", 1), ([sample_item()], "m", 2)])
    verdicts.expect_equal("an empty answer is asked again", stub.call_count, 2)
    verdicts.expect_equal(
        "the second answer is used (headings in sentence case)",
        clip["hook"],
        "Wild night",
    )

    clip, _stub = describe_with_stubbed_ai([([], "m", 1), ([], "m", 2)])
    verdicts.expect_equal(
        "two empty answers still give a clip, headed by what was said, not an error",
        (bool(clip["hook"]), bool(clip["title"])),
        (True, True),
    )

    clip, _stub = describe_with_stubbed_ai(RuntimeError("The AI did not answer"))
    verdicts.expect_equal(
        "a failed call still gives a clip, headed by what was said, not an error",
        (bool(clip["hook"]), bool(clip["title"])),
        (True, True),
    )

    print("ALL PASSED" if not verdicts.missed else f"{len(verdicts.missed)} FAILED")
    return 1 if verdicts.missed else 0


if __name__ == "__main__":
    sys.exit(main())
