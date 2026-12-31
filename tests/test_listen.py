"""Hearing a decided clip once, and the live signals around it.

Only Gemini can hear audio: the clip's sound is sent once so the exact cut
lands on sentence boundaries in a quiet moment and captions come from the
sound itself, in the language actually spoken. With any other provider
nothing is sent and the local transcript stands. Also covered: chat-speed
counting on Kick, jump detection against the creator's own setting, forced
live clips still needing a real moment, caption proofreading, aligning a
clip on the recording clock, and emoji rationing across a video's clips.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-listen-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_VERIFY_EMAIL="0",
    CLIPVAULT_STUDIO_AI_PROVIDER="gemini", CLIPVAULT_STUDIO_AI_BASE_URL="",
    CLIPVAULT_STUDIO_AI_MODELS="text-model", CLIPVAULT_STUDIO_AI_AUDIO_MODELS="ear-model",
    CLIPVAULT_STUDIO_AI_KEY="k" * 40, CLIPVAULT_STUDIO_AI_KEY_FILE="",
    CLIPVAULT_STUDIO_AI_FIX_MODELS="cheap-model", CLIPVAULT_STUDIO_AI_FIX_THINKING="minimal",
    CLIPVAULT_STUDIO_AI_TIMING_MODEL="timing-model",
    CLIPVAULT_STUDIO_AI_INTERACTIONS="https://ai.example.com/interactions")
sys.path.insert(0, ".")
from pathlib import Path
import numpy as np
from studio import ai, brain, config, jobs, live, profiles, usage
problems = []

def verify(label, actual, expected=True):
    matched = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if matched else "FAIL ") + label + ("" if matched else f"   got {actual!r}"))
    if not matched:
        problems.append(label)


w = brain._phrase_words([{"text": "Bro what", "start": 1.0, "end": 1.6}, {"text": "is that?",
    "start": 1.6, "end": 2.2}], 30)

# Phrase words, timing leaned on the local transcript, quiet cuts.
verify("each phrase's words are spread over its time, in order", [(word_item["w"],
    word_item["s"]) for word_item in w], [("Bro", 1.0), ("what", 1.27), ("is", 1.6), ("that?",
    1.8)])
local = [{"w": "bro", "s": 1.05, "e": 1.3}, {"w": "what", "s": 1.35, "e": 1.6}, {"w": "is",
    "s": 1.7, "e": 1.8}, {"w": "this", "s": 1.82, "e": 2.1}]
shifted_words = [dict(v, s=v["s"] + 7, e=v["e"] + 7) for v in w]
placed_words = brain._place(shifted_words, local, 0.5, 3.0)
verify("the AI's words are put on the local transcript's clock, even when its own is seconds off",
    [(v["w"], v["s"]) for v in placed_words], [("Bro", 1.05), ("what", 1.35), ("is", 1.7), ("that?",
    1.8)])
english_words = [{"w": text_item, "s": 0,
    "e": 0} for text_item in "Bro what is that my friend".split()]
spoken_words = [{"w": "क्या", "s": 1.0, "e": 1.5}, {"w": "है", "s": 1.5, "e": 2.0}, {"w": "यार",
    "s": 5.0, "e": 5.5}]
placed_english = brain._place(english_words, spoken_words, 0.5, 6.0)
verify("with no words in common, the AI's own times stay (never spread out, which drifted)",
    placed_english, english_words)
pcm = np.full(16000 * 4, 3000, dtype=np.int16)
pcm[int(16000 * 2.4):int(16000 * 2.46)] = 0
verify("the cut goes into the quietest moment nearby", abs(brain._quiet(pcm, 2.3, 2.2,
    2.7) - 2.41) < 0.03)
verify("no sound to look at: the cut stays where it was", brain._quiet(None, 2.3, 2.2, 2.7), 2.3)
stub_answer = {}
brain.ask_ai = lambda prompt, schema=None, purpose="", audio=None, **k: (stub_answer["now"], "m",
    {})
words = [{"text": text_item, "start": s, "end": s + 0.5} for text_item, s in (("So", 7.0),
    ("what happened", 7.5), ("was", 9.0), ("crazy.", 20.0), ("Later.", 31.0))]
stub_answer["now"] = {"start": 6.8, "end": 31.6, "language": "en", "phrases": words}
got = brain.listen((b'x', "audio/ogg"), None, 40, 8.0, 30.0, 15, 60)

# Accepting, moving or refusing the AI's cut.
verify("the AI's cut is used when it keeps the moment and the length", (got["start"], got["end"],
    got["lang"]), (6.8, 31.6, "en"))
verify("...and the captions are its words inside the cut",
    " ".join((word_item["w"] for word_item in got["words"])), "So what happened was crazy. Later.")
local_line_rows = [{"w": text_item, "s": start_at, "e": start_at + 0.5} for text_item,
    start_at in (("so", 7.0), ("what", 7.5), ("was", 9.0), ("crazy", 20.0), ("wow", 34.0), ("later",
    38.0))]
stub_answer["now"] = {"start": 7.0, "end": 21.0, "payoff_end": 34.2, "payoff": "the lift",
    "phrases": words}
g = brain.listen((b'x', "audio/ogg"), None, 40, 8.0, 30.0, 15, 60, local_line_rows)
verify("an end before the payoff it named itself is moved to just after the payoff", (g["start"],
    g["end"]), (7.0, 34.5))
stub_answer["now"] = {"start": 0.0, "end": 8.0, "phrases": words}
verify("a cut that loses the picked moment is not taken", (lambda g: (g["start"],
    g["end"]))(brain.listen((b'x', "audio/ogg"), None, 40, 8.0, 30.0, 15, 60)), (8.0, 30.0))
stub_answer["now"] = {"start": 7.0, "end": 39.5, "phrases": words}
verify("one longer than allowed keeps its end (the payoff) and starts later",
    (lambda g: (g["start"], g["end"]))(brain.listen((b'x', "audio/ogg"), None, 40, 8.0, 30.0, 15,
    25)), (14.5, 39.5))
stub_answer["now"] = {"start": 7.0, "end": 31.6, "phrases": words,
    "hook": "speed tries 225 with no warm up"}
verify("the heading is written again for the final cut", brain.listen((b'x', "audio/ogg"), None, 40,
    8.0, 30.0, 15, 60)["hook"], "Speed tries 225 with no warm up")
stub_answer["now"] = {"start": 1.0, "end": 38.0, "phrases": words}
verify("a stretch someone asked for moves 4 seconds at most", (lambda g: (g["start"],
    g["end"]))(brain.listen((b'x', "audio/ogg"), None, 40, 8.0, 30.0, 5, 60, near=True)), (4.0,
    34.0))
stub_answer["now"] = {"start": 7.0, "end": 30.0, "phrases": []}
try:
    brain.listen((b'x', "audio/ogg"), None, 40, 8.0, 30.0, 15, 60)
    verify("an answer with no words means nobody talks in the clip", False)
except brain.NoSpeech:
    verify("an answer with no words means nobody talks in the clip", True)
listen_prompt = brain.LISTEN.format(dur=40, a=8, b=30, why="", cut=brain.CUT_FREE.format(mn=15,
    mx=60), title="", hook="", transcript="")
verify(
    # The prompt's pinned promises about language and the payoff.
    "the AI is told: speakers only, not the game; Spanish stays Spanish; Hindi and Urdu in Roman letters, never translated",
    all((word_item in listen_prompt for word_item in ("Leave out game sounds",
    "Spanish stays Spanish", "Hindi and Urdu are written in Roman letters", "never translated",
    "in the WHOLE audio"))))
verify("...and to hold the whole moment: listen past the end, never end before the payoff",
    all((word_item in listen_prompt for word_item in ("Listen past the picked end",
    "never end before the payoff", "start later and drop setup"))))
verify("the picking rules say the same, and a forced pick must still be a real moment",
    ("Never end before the payoff" in brain.RULES, "return [] anyway" in brain.MUST_PICK), (True,
    True))
line_rows = [{"s": word_item, "text": "x"} for word_item in (0.0, 10.0, 25.0, 31.0, 50.0)]
word_rows = [{"w": "w", "s": word_item, "e": word_item + 0.4} for word_item in range(0, 90)]
verify("a picked moment that runs too long keeps its end and loses setup", (lambda g: (g[0],
    79.0 <= g[1] <= 81.0))(brain._snap({"start": 0.0, "end": 80.0}, line_rows, word_rows, 15, 60,
    100)), (24.85, True))
import importlib
importlib.reload(brain)
sent_calls, noted_usage = ([], [])
ai.call = lambda model, prompt, schema, timeout=None, temperature=0.4, images=None, thinking="": sent_calls.append(
    (model, None, thinking)) or ({"ok": 1}, 100, 20)
ai.hear = lambda model, prompt, audio, schema, timeout=None, temperature=0.4: sent_calls.append((
    model, audio, "")) or ({"ok": 1}, 1100, 100)
usage.record = lambda i, o, purpose: noted_usage.append((i, o, purpose))
brain.ask_ai("hear this", brain.LISTEN_SCHEMA, purpose="Clip: listening for captions",
    audio=(b'ogg', "audio/ogg"))

# Audio routing: Gemini hears, other providers are refused outright.
verify("sound goes to the models that hear", sent_calls[-1], ("ear-model", (b'ogg', "audio/ogg"),
    ""))
verify("...and its tokens are noted as AI use", noted_usage[-1], (1100, 100,
    "Clip: listening for captions"))
brain.ask_ai("read this", purpose="x")
verify("text still goes to the text models", sent_calls[-1][0], "text-model")
brain.ask_ai("fix this", brain.FIX_SCHEMA, purpose="Clip: fixing misheard words", cheap=True)
verify("the word-fixing pass goes to the cheapest model, with its lowest thinking",
    sent_calls[-1][0::2], ("cheap-model", "minimal"))
saved_provider = ai.provider
ai.provider = lambda: "openai"
sent_calls.clear()
try:
    brain.ask_ai("hear this", brain.LISTEN_SCHEMA, purpose="Clip: listening for captions",
        audio=(b'ogg', "audio/ogg"))
    was_refused = False
except RuntimeError:
    was_refused = True
verify("with another AI service, sound is refused at once and nothing is sent", (was_refused,
    sent_calls, brain.can_listen(), jobs.can_listen()), (True, [], False, False))
try:
    brain.listen((b'x', "audio/ogg"), None, 40, 8.0, 30.0, 15, 60)
    was_refused = False
except RuntimeError:
    was_refused = True
verify("...and listening to a clip is refused, so the clip keeps the local transcript", was_refused)
ai.provider = saved_provider
saved_models = ai.models
ai.models = lambda: ["text-model", "backup-model"]
models_tried = []

def busy_first_model(model, *a, **k):
    models_tried.append(model)
    if model == "text-model":
        raise RuntimeError("HTTP 503 busy")
    return ({"ok": 4}, 1100, 100)


ai.call = busy_first_model
started_at_ts = __import__("time").time()
brain.ask_ai("x", purpose="p", audio=None)

# Busy and retired models are skipped without waiting.
verify("when a model is busy the next one is asked straight away", (models_tried,
    __import__("time").time() - started_at_ts < 1), (["text-model", "backup-model"], True))
verify("...and the tokens of the one that answered are noted", noted_usage[-1], (1100, 100, "p"))
models_tried[:] = []
gone_model = lambda model, *a, **k: (models_tried.append(model),
    (_ for _ in ()).throw(RuntimeError("HTTP 404 no longer available")))[1]
ai.call = gone_model
try:
    brain.ask_ai("x", purpose="p")
except RuntimeError:
    pass
verify("a model that is gone for good is not asked again and again", models_tried, ["text-model",
    "backup-model"])
ai.models = saved_models
flaky_answers = iter([ai.Unreadable("cut off", 500, 20), ({"ok": 2}, 500, 60)])

def flaky_call(*a, **k):
    word_item = next(flaky_answers)
    if isinstance(word_item, Exception):
        raise word_item
    return word_item


ai.call, noted_usage[:] = (flaky_call, [])
got = brain.ask_ai("read this", purpose="Video: finding clips")

# Every counted token is noted, even for unreadable answers.
verify("an answer that couldn't be read still counts as AI use, then the AI is asked again",
    (got[0], noted_usage), ({"ok": 2}, [(500, 20, "Video: finding clips"), (500, 60,
    "Video: finding clips")]))
call_count = []
ai.call = lambda *a, **k: call_count.append(1) or ({"ok": 3}, 10, 2)
usage.record = lambda *a: (_ for _ in ()).throw(RuntimeError("database hiccup"))
try:
    brain.ask_ai("read this", purpose="x")
except RuntimeError:
    pass
verify("a hiccup noting the use never makes the AI be asked again", len(call_count), 1)
usage.record = lambda i, o, purpose: noted_usage.append((i, o, purpose))
job_folder = Path(os.environ["CLIPVAULT_STUDIO_DATA"]) / "j"
job_folder.mkdir()
src = job_folder / "src.mp4"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
    "sine=frequency=300:duration=60", "-f", "lavfi", "-i", "color=c=black:s=320x180:d=60",
    "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(src)], check=True)
heard_info = {}

def stub_listen(sound, pcm, dur, a, b, mn, mx, local=(), near=False, title="", why="", hook="",
    **k):
    heard_info.update(type=sound[1], size=len(sound[0]), dur=dur, a=a, b=b, samples=len(pcm),
        local=len(local), near=near)
    return {"start": a - 1.2, "end": b + 0.8, "lang": "es", "words": [{"w": "¿Qué", "s": a - 1.0,
        "e": a - 0.6}, {"w": "pasó?", "s": a - 0.5, "e": a}]}


jobs.brain.listen = stub_listen
jobs.transcribe.transcribe = lambda pcm, lang=None: [{"w": "que", "s": 7.5, "e": 7.9}, {"w": "far",
    "s": 43.0, "e": 43.4}]
job_row = {"duration": 60.0, "options": {"min_len": 15, "max_len": 60}, "title": "x"}
clip = {"start": 20.0, "end": 40.0, "reason": "funny"}
jobs._listen(job_row, clip, src, 0.0, [{"w": "que", "s": 19.5, "e": 19.9}, {"w": "far", "s": 55.0,
    "e": 55.4}])

# A real file: the clip's sound is cut out and heard.
verify("the AI hears the clip with 8 seconds before and 20 after, small and compressed",
    (heard_info["type"], round(heard_info["dur"], 1), heard_info["a"],
    heard_info["size"] < 48 * 16000 * 2 / 5), ("audio/ogg", 48.0, 8.0, True))
verify(
    "...the samples to find quiet moments come with it, and the words of that very sound for timing",
    (heard_info["samples"], heard_info["local"]), (48 * 16000, 2))
verify("the clip takes the new cut", (clip["start"], clip["end"]), (18.8, 40.8))
verify("...and keeps what was heard, on the video's clock", (clip["heard"]["lang"],
    [word_item["w"] for word_item in clip["heard"]["words"]], clip["heard"]["words"][0]["s"]),
    ("es", ["¿Qué", "pasó?"], 19.0))
near = {"start": 40.0, "end": 58.0, "asked": True}
jobs._listen(job_row, near, src, 0.0, [])
verify("a clip someone asked for is heard as such, and never past the end of the video",
    (heard_info["near"], round(heard_info["dur"], 1)), (True, 28.0))

def raise_no_speech(*a, **k):
    raise brain.NoSpeech("nobody")


jobs.brain.listen = raise_no_speech
jobs.config.LISTEN = True
quiet_job = {"id": "v", "dir": str(job_folder), "duration": 60.0, "options": {"min_len": 15,
    "max_len": 60}, "title": "x", "source_path": str(src), "source": {"type": "url"}, "clips": [],
    "width": 320, "height": 180}
quiet_clip = {"id": "c1", "start": 20.0, "end": 40.0, "status": "queued", "hook": "x"}
quiet_job["clips"].append(quiet_clip)
jobs.save = lambda j: None
jobs.render_one(quiet_job, quiet_clip, [])

# Silence is dropped unless somebody asked for the clip.
verify("a clip nobody talks in is left out, and not shown", (quiet_clip["status"],
    jobs.public(quiet_job)["clips"]), ("dropped", []))
chat_pages = iter([{"data": {"messages": [{"id": f'm{i}'} for i in range(25)]}},
    {"data": {"messages": [{"id": f'm{i}'} for i in range(5, 30)]}},
    {"data": {"messages": [{"id": f'm{i}'} for i in range(12, 37)]}}])

def stub_get(url, accept="", limit=0):
    if url.endswith("/messages"):
        try:
            return ("application/json", json.dumps(next(chat_pages)).encode())
        except StopIteration:
            raise RuntimeError("no more")
    return ("application/json", json.dumps({"id": 4242, "chatroom": {"id": 99}}).encode())


profiles._get = stub_get
live.Session.KICK_EVERY = 0.05
job_row = {"id": "k", "dir": str(job_folder), "ai": {}, "clips": [], "source": {"name": "x live",
    "url": "https://kick.com/someone"}, "status": "live"}
s = live.Session(job_row, {"buffer_min": 20, "auto_jump_pct": 100})
s.start_chat()
time.sleep(1.2)
s.stop_flag.set()

# Chat speed on Kick, and jumps against the creator's setting.
verify("Kick chat: new messages are counted, the backlog isn't", s.chat_total, 12)
verify("...and the text of messages is never kept", all((isinstance(v,
    int) for v in s.chat.values())))
spike_session = live.Session(dict(job_row, source={"url": "https://www.youtube.com/@x/live"}),
    {"buffer_min": 20, "auto_jump_pct": 100})
spike_session.db = [-30.0] * 200
spike_session.chat = __import__("collections").Counter({text_item: 2 for text_item in range(200)})
for text_item in range(192, 200):
    spike_session.chat[text_item] = 5
spike_session.chat_total = sum(spike_session.chat.values())
spike_session._watch_spikes()
verify("a jump uses the creator's setting: 150% busier is a jump at 100%", (spike_session.spike or
    {}).get("why", ""), lambda v: v.startswith("chat +"))
strict_session = live.Session(dict(job_row, source={"url": "https://www.youtube.com/@x/live"}),
    {"buffer_min": 20, "auto_jump_pct": 200})
strict_session.db, strict_session.chat, strict_session.chat_total = (spike_session.db,
    spike_session.chat, spike_session.chat_total)
strict_session._watch_spikes()
verify("...and is not one at 200%", strict_session.spike, None)
forced_settings = {"buffer_min": 20, "min_score": 80, "must_clip_min": 15, "live_per_hour": 4,
    "decide_mode": "both", "min_gap_min": 2, "ai_every_min": 1, "min_len": 15, "max_len": 60,
    "style": "bounce", "layout": "blur"}
forced_session = live.Session(dict(job_row, clips=[],
    source={"url": "https://www.youtube.com/@x/live", "name": "x"}, title="t", uploader="u",
    creator=None), forced_settings)
forced_session.started_at = time.time() - 3600
made_clips = []
forced_session._add_clip = lambda c: made_clips.append(c)
live.brain.judge_signals = lambda *a, **k: ([], 0)
forced_session.db = [-30.0] * 70
forced_pick = {}
live.brain.judge_transcript = lambda *a, **k: ([dict(forced_pick)], 0)
sparse_words = [{"w": "music", "s": float(text_item),
    "e": text_item + 0.3} for text_item in range(0, 60, 6)]
talky_words = [{"w": "word", "s": text_item / 2, "e": text_item / 2 + 0.3} for text_item in range(0,
    120)]
for case_words, case_score, want, case_name in ((sparse_words, 45, 0,
    # Forced live clips still need a real, talky moment.
    "a weak forced pick (45) is not made"), (sparse_words, 65, 0,
    "a decent forced pick where hardly anyone talks is not made"), (talky_words, 65, 1,
    "a decent forced pick with people talking is made")):
    forced_session.words, made_clips[:] = (case_words, [])
    forced_pick.update(start=5.0, end=50.0, score=case_score, hook="h", title="t", description="",
        hashtags=[], reason="r", category="other")
    forced_session._ai_check(window=(0.0, 60.0))
    verify(case_name, len(made_clips), want)
said_words = [{"w": text_item, "s": i * 0.5, "e": i * 0.5 + 0.4} for i,
    text_item in enumerate("he pulled all those bobs over here".split())]
fix_reply = {}
brain.ask_ai = lambda prompt, schema=None, purpose="", audio=None, temperature=0.4, cheap=False: (
    fix_reply.update(prompt=prompt, cheap=cheap) or fix_reply["out"], "m", {})
fix_reply["out"] = ["He", "pulled", "all", "those", "mobs", "over", "here."]
got = brain.fix_heard(said_words, "we keep pulling mobs in this dungeon", "WoW dungeons")

# Caption proofreading as one passage, timings untouched.
verify("a misheard word is fixed from what is being talked about; every word keeps its timing",
    ([w["w"] for w in got], [w["s"] for w in got]), (["He", "pulled", "all", "those", "mobs",
    "over", "here."], [w["s"] for w in said_words]))
verify("...reading the whole caption as one passage, with the earlier talk and the title",
    ("he pulled all those bobs over here" in fix_reply["prompt"],
    "pulling mobs" in fix_reply["prompt"], "WoW dungeons" in fix_reply["prompt"]), (True, True,
    True))
fix_reply["out"] = ["he", "pulled", "all", "those", "enemies", "over", "here"]
verify("a word that doesn't sound like what was heard is not taken",
    [w["w"] for w in brain.fix_heard(said_words, "", "")][4], "bobs")
fix_reply["out"] = ["she", "pushed", "all", "these", "mobs", "over", "there"]
verify("too many changes at once and the words stay as they were",
    [w["w"] for w in brain.fix_heard(said_words, "", "")], [w["w"] for w in said_words])
fix_reply["out"] = ["he", "pulled"]
verify("an answer of the wrong length changes nothing", brain.fix_heard(said_words, "", ""),
    said_words)
fast_words = [{"w": text_item, "s": i * 0.5, "e": i * 0.5 + 0.4} for i,
    text_item in enumerate("we going win this base ball game".split())]
fix_reply["out"] = ["we", "going to", "win", "this", "baseball", "", "game"]
got = brain.fix_heard(fast_words, "", "")
verify("a word said too fast is added beside it, sharing its moment", [w["w"] for w in got], ["we",
    "going", "to", "win", "this", "baseball", "game"])
verify("...and a word split in two is joined, taking both moments; nothing moves out of order",
    (got[1]["s"] == fast_words[1]["s"] and got[2]["e"] <= fast_words[1]["e"] + 0.01,
    got[5]["s"] == fast_words[4]["s"] and got[5]["e"] == fast_words[5]["e"],
    all((got[i]["s"] <= got[i + 1]["s"] for i in range(len(got) - 1)))), (True, True, True))
fix_reply["out"] = ["we", "going", "lose", "this", "base", "ball", "game"]
verify("one wrong swap is dropped, not the whole answer",
    [w["w"] for w in brain.fix_heard(fast_words, "", "")][2], "win")
number_words = [{"w": text_item, "s": i * 0.5, "e": i * 0.5 + 0.4} for i,
    text_item in enumerate("he got eleven kills in round two".split())]
fix_reply["out"] = ["He", "got", "11", "kills", "in", "round", "2."]
verify("numbers become digits", [w["w"] for w in brain.fix_heard(number_words, "", "")][2::4],
    ["11", "2."])
live_words = [{"w": text_item, "s": 3600.0 + i * 0.4, "e": 3600.3 + i * 0.4} for i,
    text_item in enumerate(
    "mana shield dazed dismounted pulled mobs bring these over here burning going all the way andre firebird quest pulling those mobs bringing them here pretty big pool way over twenty mobs".split(
    ))]
heard_clip_words = [{"w": w["w"], "s": round(w["s"] - 3600.0 - 6.0, 2),
    "e": 0} for w in live_words[12:]]
align_session = live.Session(dict(job_row, clips=[], source={"url": "https://www.twitch.tv/x",
    "name": "x"}), {"buffer_min": 20})
align_session.words = live_words
live.media.extract_audio = lambda src, wav: None
live.media.load_audio = lambda wav: np.zeros(16000, dtype=np.int16)
live.transcribe.transcribe = lambda audio, lang=None: heard_clip_words

# Placing a clip on the recording clock by its own words.
verify("the clip is placed by its own words even 25 s from where the clocks say",
    round(align_session._align(Path(str(job_folder / "x.ts")), 3581.0, 20.0), 2), 3606.0)
verify("...and with nothing to line up, the clock's guess is kept", (setattr(live.transcribe,
    "transcribe", lambda a, lang=None: []), align_session._align(Path(str(job_folder / "x.ts")),
    3581.0, 20.0))[1], 3581.0)
from studio import render
many_job = {"id": "m", "dir": str(job_folder), "duration": 60.0, "options": {"min_len": 15,
    "max_len": 60}, "title": "x", "source_path": str(src), "source": {"type": "url"}, "width": 320,
    "height": 180, "creator": None, "campaign": "", "clips": [{"id": f'c{i}',
    "hook": f'Heading number {i} 💀', "score": 90 - i, "start": 5.0, "end": 25.0, "status": "done",
    "title": "t", "description": "", "hashtags": []} for i in range(6)]}
jobs.brain.listen = raise_no_speech
seen_hook_texts = []
render.render_clip = lambda src_, out, cid, clip, words, w, h, extras=None: seen_hook_texts.append(
    clip["hook"]) or {"file": "x.mp4"}
jobs.brain.english_captions = lambda raw, *a, **k: raw
for c in many_job["clips"]:
    c.update(status="queued", asked=True)
for c in many_job["clips"]:
    jobs.render_one(many_job, c, [])

# Emoji rationing: the best clips keep theirs.
verify("in a video of 6 clips, only the 2 best keep their emoji",
    sum((1 for h in seen_hook_texts if render.split_hook(h)[1])), 2)
verify("...and they are the best two", [render.split_hook(h)[1] != [] for h in seen_hook_texts],
    [True, True, False, False, False, False])
verify("emoji pictures can come from a folder, named by their code points",
    (lambda: (setattr(config, "EMOJI_DIR", str(job_folder)),
    (job_folder / "1f62d.png").write_bytes(b'x'),
    render._emoji_file("😭") == job_folder / "1f62d.png")[-1])())
importlib.reload(brain)
stub_answer2 = {}
brain.ask_ai = lambda prompt, schema=None, purpose="", audio=None, **k: (stub_answer2["now"], "m",
    {})
whole_phrases = [{"text": start_value, "start": start_at, "end": start_at + 0.6} for start_value,
    start_at in (("Before", 2.0), ("the", 5.0), ("cut", 9.0), ("inside", 20.0), ("after", 38.0))]
stub_answer2["now"] = {"start": 8.5, "end": 40.3, "language": "en", "spoken": "en",
    "phrases": whole_phrases}
g = brain.listen((b'x', "audio/ogg"), None, 40.0, 8.0, 30.0, 15, 60)

# Captions in every language, on the moments they are said.
verify("a cut a moment past the end of the sound is taken, not thrown away", (g["start"], g["end"]),
    (8.5, 40.0))
verify("...and has its words, from the AI writing down the whole sound",
    [w["w"] for w in g["words"]], ["cut", "inside", "after"])
spanish_phrases = [{"text": start_value, "start": start_at, "end": start_at + 0.4} for start_value,
    start_at in (("hola", 9.0), ("amigo", 12.0), ("qué", 15.0), ("tal", 20.0))]
exact_words = [{"w": start_value, "s": start_at, "e": start_at + 0.3} for start_value,
    start_at in (("hola", 10.0), ("amigo", 10.5), ("qué", 11.0), ("tal", 11.4))]
retime_calls = []
stub_answer2["now"] = {"start": 8.0, "end": 30.0, "language": "es", "spoken": "es",
    "phrases": spanish_phrases}
g = brain.listen((b'x', "audio/ogg"), None, 40.0, 8.0, 30.0, 15, 60,
    retime=lambda lang: retime_calls.append(lang) or exact_words)
verify("words not in English are timed by the speech-to-text model, in their language",
    (retime_calls, [w["s"] for w in g["words"]], g["lang"]), (["es"], [10.0, 10.5, 11.0, 11.4],
    "es"))
retime_calls[:] = []
hindi_words = [{"w": start_value, "s": start_at, "e": start_at + 0.3} for start_value,
    start_at in (("भाई", 10.0), ("क्या", 10.4), ("है", 10.8))]
brain.translate_caption_words = lambda ws, lang="", title="": [{"w": "Bro,", "s": 10.0, "e": 10.5},
    {"w": "what", "s": 10.5, "e": 10.8}, {"w": "is", "s": 10.8, "e": 11.0}, {"w": "this?",
    "s": 11.0, "e": 11.1}]
stub_answer2["now"] = {"start": 8.0, "end": 30.0, "language": "en", "spoken": "hi",
    "phrases": [{"text": "something else", "start": 9.0, "end": 9.5}]}
g = brain.listen((b'x', "audio/ogg"), None, 40.0, 8.0, 30.0, 15, 60,
    retime=lambda lang: retime_calls.append(lang) or hindi_words)
verify("Hindi: the exact words said, each in Roman letters (Hinglish) on its own moment",
    (retime_calls, " ".join((w["w"] for w in g["words"])), [w["s"] for w in g["words"]], g["lang"]),
    (["hi"], "bhai kya hai", [10.0, 10.4, 10.8], "hi"))
verify("English needs no extra timing call", (retime_calls.clear(),
    stub_answer2.update(now={"start": 8.0, "end": 30.0, "spoken": "en", "phrases": whole_phrases}),
    brain.listen((b'x', "audio/ogg"), None, 40.0, 8.0, 30.0, 15, 60,
    retime=lambda lang: retime_calls.append(lang) or exact_words), retime_calls)[-1], [])
verify("captions that should be English but came out Hinglish are spotted",
    (brain.looks_hinglish([{"w": word_item} for word_item in "bhai ye kya hai yaar dekho".split()]),
    brain.looks_hinglish([{"w": word_item} for word_item in "bro what is this man look".split()])),
    (True, False))
import httpx
timing_reply = {"usage": {"total_input_tokens": 501, "total_output_tokens": 64,
    "input_tokens_by_modality": [{"modality": "audio", "tokens": 500}]},
    "steps": [{"content": [{"text": "Hola amigo", "annotations": [{"type": "word_info",
    "text": "Hola", "start_offset": "0.400s", "end_offset": "1.300s"}, {"type": "word_info",
    "text": "amigo", "start_offset": "1.300s", "end_offset": "2s"}]}]}]}
timing_posts = []

class TimingReply:
    status_code = 200
    headers = {}
    text = ""

    def json(self):
        return timing_reply

    def iter_bytes(self, chunk_size=None):
        import json as _json
        yield _json.dumps(timing_reply).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


httpx.post = lambda url, json=None, headers=None, timeout=0: timing_posts.append((url,
    json)) or TimingReply()
httpx.stream = lambda method, url, **k: httpx.post(url, **k)
timing_noted = []
brain.usage.record = lambda i, o, purpose: timing_noted.append((i, o, purpose))
timed_words = brain.word_times((b'ogg', "audio/ogg"), "es")

# Word timings from the transcription model, noted as AI use.
verify("the speech-to-text model's words come back with their start and end", timed_words,
    [{"w": "Hola", "s": 0.4, "e": 1.3}, {"w": "amigo", "s": 1.3, "e": 2.0}])
verify("...asked for word timings, in the language heard", (timing_posts[-1][0],
    timing_posts[-1][1]["generation_config"]["transcription_config"]),
    ("https://ai.example.com/interactions", {"mode": {"type": "verbatim",
    "timestamp_granularities": ["word"]}, "language_codes": ["es"]}))
verify("...and noted as AI use", timing_noted[-1], (501, 64, "Clip: timing the words"))
ai.provider = lambda: "openai"
timing_posts.clear()
try:
    brain.word_times((b'ogg', "audio/ogg"), "es")
    was_refused = False
except RuntimeError:
    was_refused = True
verify("with another AI service there is no word-timing model: nothing is sent", (was_refused,
    timing_posts), (True, []))
ai.provider = saved_provider
print("ALL PASSED" if not problems else f'{len(problems)} FAILED')
import shutil
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if problems else 0)
