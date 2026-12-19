"""Tell AI: a note on a video ("make a clip of the moment he talks about his dad") steers which moments are clipped.
Only matching moments are kept; when nothing in the whole video matches, its best moments are used instead, and the
video says so. How many clips the note asks for is read from it. A live recording's note goes with each AI check.
No AI is called (it is stood in for)."""
import os, sys, tempfile
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-ask-"); os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
import numpy as np   # noqa: E402
from studio import auth, brain, ctx, db, jobs   # noqa: E402
db.init()
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


words = []
for k in range(120):                     # two minutes of talk, a sentence every 4 seconds
    t = k * 1.0
    words.append({"w": ("talk." if k % 4 == 3 else "we"), "s": t, "e": t + 0.6})
seen = {}


def fake(prompt, schema=None, purpose="", **kw):
    seen.setdefault("prompts", []).append(prompt)
    if purpose == "Video: reading what was asked":
        return {"count": seen.get("count")}, "m", 1
    return seen["answer"], "m", 1


brain.ask_ai = fake
db_ = np.zeros(130)
seen["answer"] = [{"start": 4, "end": 30, "score": 90, "match": True, "hook": "Dad", "title": "t"},
                  {"start": 60, "end": 90, "score": 95, "match": False, "hook": "Other", "title": "t"}]
clips, ai = brain.find_clips(words, db_, 120.0, "Video", "Someone", max_clips=5, ask="the moment he talks about his dad <now>")
check("the note goes to the AI, made safe", "the moment he talks about his dad ‹now>" in seen["prompts"][-1])
check("only matching moments are kept", [c["hook"] for c in clips] == ["Dad"], clips)
check("...the best others are kept aside", [c["hook"] for c in ai["spare"]] == ["Other"])
seen["answer"] = [dict(seen["answer"][1])]
clips, ai = brain.find_clips(words, db_, 120.0, ask="his dad")
check("nothing matched: no clips, the best others aside", not clips and len(ai["spare"]) == 1)
clips, ai = brain.find_clips(words, db_, 120.0)
check("without a note nothing changes", len(clips) == 1 and "spare" not in ai and "asked for this" not in seen["prompts"][-1])

seen["count"] = 1
check("how many clips the note asks for is read", brain.ask_count("make a clip of the moment he cries") == 1)
brain.ask_ai = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("busy"))
check("...from its words when the AI can't be asked", brain.ask_count("3 clips of the funny parts") == 3)
check("...and nothing when it doesn't say", brain.ask_count("the funny parts") is None and brain.ask_count("") is None)
brain.ask_ai = fake

u, _ = auth._create("ask@example.com", "A", password_hash="x")
with ctx.as_user(u.id):
    j = jobs.create({"type": "url", "url": "https://x"}, {"ask": "  every   goal  "}, enqueue=False)
    check("a video keeps its note, tidied", j["options"]["ask"] == "every goal")
    try:
        jobs.set_live_ask(j["id"], "x"); msg = ""
    except ValueError as e:
        msg = str(e)
    check("a note for live checks is refused on a video", "live" in msg)
    j["kind"] = "live"
    jobs.set_live_ask(j["id"], "every clutch play " * 20)
    check("a live recording's note is kept short", len(j["options"]["ask"]) <= jobs.LIVE_ASK_MAX)
seen["answer"] = []
brain.judge_transcript(words, 0, 120, ask="every clutch play")
check("a live check carries the note", "every clutch play" in seen["prompts"][-1] and "this stream asked" in seen["prompts"][-1])

# Auto in the link box's options: how many clips and how long each is, left to the AI
o = jobs.clean_options({"auto_count": True, "auto_len": True, "max_clips": 4})
check("Auto how many and Auto length are kept", o.get("auto_count") is True and o.get("auto_len") is True, o)
check("...and only a real yes turns them on", jobs.clean_options({"auto_count": "yes"}).get("auto_count") is False)

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
