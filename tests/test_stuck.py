"""Two reported problems: captions in another language drawn over each
other, and one hung clip keeping a whole video "in progress" forever.
Also covers clips ending on sentence boundaries. Runs against the code
directly in its own empty data folder."""
import os
import re
import sys
import tempfile
import threading
import time

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-stuck-")
os.environ["DATABASE_URL"] = ""
os.environ["CLIPVAULT_STUDIO_CLIP_MINUTES"] = "0.03"
sys.path.insert(0, ".")
from concurrent.futures import ThreadPoolExecutor

from studio import brain, jobs, render, roman

failures = []


def check(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


def timed_words(text, gap=0.5):
    return [{"w": word, "s": i * gap, "e": i * gap + 0.4}
            for i, word in enumerate(text.split())]


def caption_events(ass_text):
    events = []
    for line in ass_text.splitlines():
        match = re.match(r"Dialogue: \d+,(\d):(\d\d):(\d\d\.\d\d),(\d):(\d\d):(\d\d\.\d\d),Cap,", line)
        if match:
            start = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
            end = int(match[4]) * 3600 + int(match[5]) * 60 + float(match[6])
            events.append((start, end, line))
    return events


# Letters the caption fonts cannot draw are spelled out where possible.
check("Russian-style letters are spelled in Roman letters", roman.to_roman("Привет, Москва"), "Privet, Moskva")
check("Greek too", roman.to_roman("Ελλάδα"), "Ellada")
check("Korean too", roman.to_roman("안녕하세요"), "annyeonghaseyo")
check("accented Latin letters are left alone and can be drawn",
      (roman.to_roman("niño été"), roman.drawable("niño été")), ("niño été", True))
check("Japanese cannot be drawn by the caption fonts", roman.drawable("こんにちは"), False)

ass_text = render.build_ass(timed_words("こんにちは 世界 今日は いい 天気 です"), 0, 6, "HOOK", "bounce", [], 300, 1380)
events = caption_events(ass_text)
check("a script the font lacks is drawn as whole centred lines, not word by word",
      all("\\q0" in line and "\\pos(540," in line for _, _, line in events) and len(events) >= 2)
check("...one line at a time, never two at once",
      all(events[i][1] <= events[i + 1][0] + 0.011 for i in range(len(events) - 1)))

# Word timings that run into each other: a translation squeezed into a short
# line, or a doubled transcript.
tangled = [{"w": "one", "s": 0.0, "e": 2.5}, {"w": "two", "s": 0.3, "e": 2.6},
           {"w": "three", "s": 0.6, "e": 2.7}, {"w": "four", "s": 0.5, "e": 3.0},
           {"w": "five", "s": 1.4, "e": 1.2}, {"w": "six", "s": 1.6, "e": 4.0}]
events = caption_events(render.build_ass(tangled, 0, 5, "", "bounce", [], 300, 1380))


def most_groups_at_once(evs):
    """The most different caption groups (rows of words) on screen at any moment."""
    worst = 0
    for moment in [start + 0.001 for start, _, _ in evs]:
        visible = {line.split("}")[-1] for start, end, line in evs if start <= moment < end}
        worst = max(worst, len(visible))
    return worst


check("overlapping word times never put more than one caption group on screen",
      most_groups_at_once(events) <= 3)
spread = brain._spread("this is a much longer english line than the time it was said in", 10.0, 10.4)
check("a long translation stays inside its own line's time",
      spread[0]["s"] == 10.0 and spread[-1]["e"] <= 10.4 + 0.31
      and all(spread[i]["e"] <= spread[i + 1]["s"] + 0.011 for i in range(len(spread) - 1)))

# The Hindi/Urdu instruction is only sent to the AI for those videos.
prompts_seen = []


def fake_ai(prompt, schema=None, purpose=""):
    prompts_seen.append(prompt)
    return [w for w in prompt.split("Words (")[1].splitlines()[1:] and ["Hello", "there", "friend."]], "m", 5


brain.ask_ai = fake_ai
brain.fix_caption_words(timed_words("hello there friend"), "", "en")
check("an English video's captions are tidied without the Hindi rule", "Hinglish" in prompts_seen[-1], False)
brain.ask_ai = lambda prompt, schema=None, purpose="": (prompts_seen.append(prompt), (["jo", "usko", "laga"], "m", 5))[1]
brain.fix_caption_words(timed_words("जो उसको लगा"), "", "hi")
check("a Hindi video's captions get it", "Hinglish" in prompts_seen[-1], True)

# One clip hangs; the rest must still finish and the video must move on.
job = {"id": "job-12345678", "dir": os.environ["CLIPVAULT_STUDIO_DATA"],
       "creator": None, "user": "u_test01", "clips": []}
jobs.save = lambda j: None
clips = [{"id": f"clip0{i}", "status": "rendering", "title": f"Clip {i}"} for i in range(1, 5)]
started_at, release = {}, threading.Event()


def render_one(clip):
    started_at[clip["id"]] = time.time()
    if clip["id"] == "clip02":
        release.wait(30)   # this one hangs
    clip["status"] = "done"


pool = ThreadPoolExecutor(2)
pending = [(pool.submit(render_one, clip), clip) for clip in clips]
began_waiting = time.time()
jobs._wait_for_clips(job, pending, started_at, 2)
waited = time.time() - began_waiting
check("the video stops waiting for a clip that hangs", waited < 10)
check("the hung clip is marked as failed, with what to do",
      (clips[1]["status"], "re-make" in clips[1].get("error", "")), ("error", True))
check("every other clip is finished",
      [clip["status"] for clip in clips if clip["id"] != "clip02"], ["done", "done", "done"])
release.set()
pool.shutdown(wait=True)


# Clips should end where a sentence ends.
def spoken(sentences, start=0.0, pause=0.15, punct=True):
    """Words for some sentences, half a second a word."""
    words, moment = [], start
    for sentence in sentences:
        pieces = sentence.split()
        for i, word in enumerate(pieces):
            suffix = "." if punct and i == len(pieces) - 1 else ""
            words.append({"w": word + suffix, "s": round(moment, 2), "e": round(moment + 0.4, 2)})
            moment += 0.5
        moment += pause
    return words


sentences = ["so this is how the whole thing started", "nobody believed me when I said it",
             "and then the door opened and everyone screamed",
             "that was the craziest moment of my life",
             "anyway let us move on to the next part of the video", "first we need to set things up"]
words = spoken(sentences)   # sentence ends near 3.9, 7.55, 11.7, 15.85, 21.5, 25.15
lines = brain.make_lines(words)
start, end = brain._snap({"start": 0.0, "end": 13.4}, lines, words, 5, 60, 30)   # AI stopped mid-sentence 4
check("an end in the middle of a sentence is moved to the end of that sentence", 15.8 <= end <= 16.2)
start, end = brain._snap({"start": 0.0, "end": 15.9}, lines, words, 5, 60, 30)
check("an end already on a sentence end stays there", 15.8 <= end <= 16.2)
check("...with a breath after it, but not into the next sentence", end < 16.1)   # next starts at 16.1
start, end = brain._snap({"start": 0.0, "end": 13.4}, lines, words, 5, 14, 30)   # no room: use the one before
check("with no room to finish the sentence, the clip ends at the one before", 11.6 <= end <= 12.1)
unpunctuated = spoken(sentences, pause=0.9, punct=False)   # YouTube style: pauses, no punctuation
sentence_ends = brain.sentence_ends(unpunctuated)
start, end = brain._snap({"start": 0.0, "end": 14.0}, brain.make_lines(unpunctuated), unpunctuated, 5, 60, 40)
check("without punctuation, a pause counts as the end of a sentence",
      any(abs(end - x) < 0.5 for x in sentence_ends) and len(sentence_ends) == 6)
import numpy as np   # noqa: E402

loudness = np.zeros(30)
loudness[13] = 9.0
brain.ask_ai = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("The AI is not set up on this server."))
try:
    brain.find_clips(words, loudness, 30.0, max_clips=1, min_len=8, max_len=14, log=lambda m: None)
    outcome = "clips"
except brain.NoAI:
    outcome = "refused"
check("with no AI, nothing is picked from the sound", outcome == "refused")

print("ALL PASSED" if not failures else f"{len(failures)} failed")
import shutil   # noqa: E402

shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if failures else 0)
