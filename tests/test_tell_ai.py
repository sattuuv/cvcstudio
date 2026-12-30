"""Steering clip selection with a free-text note from the owner.

A note on a video is passed to the AI in sanitised form; only moments the
AI marks as matching become clips, with the best non-matching moments
held aside as spares. Without a note, selection is unchanged. The number
of clips a note requests is read from it, falling back to its own wording
when the AI cannot be asked. Live recordings carry their note into each
AI check, and the Auto count/length options only accept a real boolean.
The AI is stubbed throughout.
"""
import os
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-ask-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

import numpy as np  # noqa: E402

from studio import auth, brain, ctx, db, jobs  # noqa: E402

db.init()
failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


# Two minutes of speech: one word per second, a sentence ending every four.
transcript_words = [
    {
        "w": "talk." if index % 4 == 3 else "we",
        "s": index * 1.0,
        "e": index * 1.0 + 0.6,
    }
    for index in range(120)
]

# Stub AI: records prompts, answers the count question from staged state,
# and otherwise returns the staged clip selection.
captured = {}


def stub_ai(prompt, schema=None, purpose="", **kwargs):
    captured.setdefault("prompts", []).append(prompt)
    if purpose == "Video: reading what was asked":
        return {"count": captured.get("count")}, "m", 1
    return captured["answer"], "m", 1


brain.ask_ai = stub_ai
loudness = np.zeros(130)

captured["answer"] = [
    {"start": 4, "end": 30, "score": 90, "match": True, "hook": "Dad", "title": "t"},
    {"start": 60, "end": 90, "score": 95, "match": False, "hook": "Other", "title": "t"},
]
clips, ai_result = brain.find_clips(
    transcript_words,
    loudness,
    120.0,
    "Video",
    "Someone",
    max_clips=5,
    ask="the moment he talks about his dad <now>",
)
record(
    "the note goes to the AI, made safe",
    "the moment he talks about his dad ‹now>" in captured["prompts"][-1],
)
record("the answer schema declares the match mark the prompt asks for",
       brain.SCHEMA["items"]["properties"].get("match") == {"type": "BOOLEAN"})
record("only matching moments are kept", [clip["hook"] for clip in clips] == ["Dad"], clips)
record(
    "...the best others are kept aside",
    [clip["hook"] for clip in ai_result["spare"]] == ["Other"],
)

captured["answer"] = [dict(captured["answer"][1])]
clips, ai_result = brain.find_clips(transcript_words, loudness, 120.0, ask="his dad")
record(
    "nothing matched: no clips, the best others aside",
    not clips and len(ai_result["spare"]) == 1,
)

clips, ai_result = brain.find_clips(transcript_words, loudness, 120.0)
record(
    "without a note nothing changes",
    len(clips) == 1
    and "spare" not in ai_result
    and "asked for this" not in captured["prompts"][-1],
)

# Reading how many clips the note wants, with and without a working AI.
captured["count"] = 1
record(
    "how many clips the note asks for is read",
    brain.ask_count("make a clip of the moment he cries") == 1,
)


def unavailable_ai(*args, **kwargs):
    raise RuntimeError("busy")


brain.ask_ai = unavailable_ai
record(
    "...from its words when the AI can't be asked",
    brain.ask_count("3 clips of the funny parts") == 3,
)
record(
    "...and nothing when it doesn't say",
    brain.ask_count("the funny parts") is None and brain.ask_count("") is None,
)
brain.ask_ai = stub_ai

# Storing the note: tidied on a video, live-only setter refused there,
# and length-capped once the job is a live recording.
user, _ = auth._create("ask@example.com", "A", password_hash="x")
with ctx.as_user(user.id):
    job = jobs.create(
        {"type": "url", "url": "https://x"}, {"ask": "  every   goal  "}, enqueue=False
    )
    record("a video keeps its note, tidied", job["options"]["ask"] == "every goal")
    try:
        jobs.set_live_ask(job["id"], "x")
        refusal = ""
    except ValueError as error:
        refusal = str(error)
    record("a note for live checks is refused on a video", "live" in refusal)
    job["kind"] = "live"
    jobs.set_live_ask(job["id"], "every clutch play " * 20)
    record(
        "a live recording's note is kept short",
        len(job["options"]["ask"]) <= jobs.LIVE_ASK_MAX,
    )

captured["answer"] = []
brain.judge_transcript(transcript_words, 0, 120, ask="every clutch play")
record(
    "a live check carries the note",
    "every clutch play" in captured["prompts"][-1]
    and "this stream asked" in captured["prompts"][-1],
)

# Auto count/length from the link options require an actual boolean true.
cleaned = jobs.clean_options({"auto_count": True, "auto_len": True, "max_clips": 4})
record(
    "Auto how many and Auto length are kept",
    cleaned.get("auto_count") is True and cleaned.get("auto_len") is True,
    cleaned,
)
record(
    "...and only a real yes turns them on",
    jobs.clean_options({"auto_count": "yes"}).get("auto_count") is False,
)

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
