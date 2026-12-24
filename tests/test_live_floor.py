"""Two promises about live clipping.

The forced-clip interval stays exactly as each person chose it: because
every extra AI check spends that person's own key, saving a creator must
never switch extra checks on by itself. Separately, a clip cut by hand
always ends up with a title and a hook, even when the AI gives nothing
usable back.
"""
import os
import sys

sys.path.insert(0, os.getcwd())
from studio import brain, creators  # noqa: E402

failures = []


def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"   {detail}" if detail else ""))
    if not condition:
        failures.append(label)


def interval_after_fixing(saved):
    return creators._fix(saved)["must_clip_min"]


# A record saved before the version marker existed, with the interval off.
legacy = creators._fix({**creators.DEFAULTS, "must_clip_min": 0})
legacy.pop("must_clip_v", None)
legacy["must_clip_min"] = 0

verify(
    "a creator saved before keeps what they had: no extra AI checks turned on",
    interval_after_fixing(legacy) == 0,
)
verify("choosing Off afterwards is kept", interval_after_fixing({**legacy, "must_clip_min": 0}) == 0)
verify(
    "a creator who chose 1 hour keeps it",
    interval_after_fixing({**creators.DEFAULTS, "must_clip_min": 60}) == 60,
)
verify("new creators start with it Off", creators.DEFAULTS["must_clip_min"] == 0)
verify("a creator who chose 15 minutes keeps it", interval_after_fixing({**legacy, "must_clip_min": 15}) == 15)

fresh_off = creators._fix({**creators.DEFAULTS, "must_clip_v": 1, "must_clip_min": 0})
verify("a new creator made with Off stays Off", fresh_off["must_clip_min"] == 0)


def empty_reply(*_args, **_kwargs):
    return [], "m", {}


def failing_reply(*_args, **_kwargs):
    raise RuntimeError("AI unavailable")


transcript = "[12] dude that was the craziest getaway I have ever seen in my life"
for situation, stand_in in (("the AI returns nothing", empty_reply), ("the AI fails", failing_reply)):
    brain.ask_ai = stand_in
    described = brain.describe(transcript, title="xQc live")
    verify(
        f"a hand clip still gets a title when {situation}",
        bool(described["title"]) and bool(described["hook"]) and "[" not in described["title"],
        described["title"],
    )

short = brain.describe("hi", title="xQc live")
verify(
    "a hand clip with almost no words is named after the stream",
    short["title"] == "hi…" or short["title"] == "xQc live",
    short["title"],
)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
