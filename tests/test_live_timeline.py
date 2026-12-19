"""The live timeline: a part of a live recording marked by hand (two ends) becomes a clip, with the heading typed
there; parts too short, too long or no longer kept are refused. Pause AI stops the AI checks (the recording goes on)
and carrying on starts the AI's schedule again from now. No stream, no AI."""
import os, sys, tempfile
from pathlib import Path
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-ltl-"); os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import brain, live   # noqa: E402
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


d = Path(tempfile.mkdtemp(prefix="pc-ltl-job-"))
job = {"id": "lt", "dir": str(d), "ai": {}, "clips": [], "title": "Stream", "uploader": "someone", "creator": "",
       "options": {}, "source": {"name": "x live", "url": "https://www.twitch.tv/someone"}, "status": "live"}
s = live.Session(job, {"buffer_min": 20, "auto_jump_pct": 100})
s.samples = 600 * live.SR                 # ten minutes recorded
s.segments = [("p00_00001.ts", 120.0, 600.0)]


def refused(a, b):
    try:
        s.clip_range(a, b)
        return ""
    except ValueError as e:
        return str(e)


check("too short is refused", "at least 3" in refused(500, 501))
check("there is no 3 minute limit", refused(300, 560) == "")
check("a part no longer kept is refused", "no longer kept" in refused(30, 60))
s.manual.clear()
s.clip_range(540, 575.5, "  The   best  bit ")
check("a marked part is asked for, with the heading typed", s.manual == [
    {"start": 540.0, "end": 575.5, "why": "Marked on the timeline", "hook": "The best bit"}], s.manual)
s.clip_range(590, 700)
check("its end is never past what was recorded", s.manual[-1]["end"] == 600.0, s.manual[-1])

made = []
s._add_clip = made.append
s.t_done = 650
brain.describe = lambda *a, **k: {"score": 70, "category": "funny", "hook": "AI's own", "title": "t", "description": "",
                                  "hashtags": [], "highlight_words": []}
s._manual_step()
check("the marked part becomes a clip with the typed heading", made and made[0]["hook"] == "The best bit"
      and made[0]["start"] == 540.0 and made[0]["reason"] == "Marked on the timeline", made[:1])
check("...one with no heading typed keeps the AI's", len(made) == 2 and made[1]["hook"] == "AI's own")

s._publish = lambda: None
s.set_ai_paused(True)
check("Pause AI is kept", s.ai_paused)
s.t_done, s.last_check = 900, 100
s.set_ai_paused(False)
check("carrying on starts the AI's schedule again from now", not s.ai_paused and s.last_check == 900)

s.db = [-30.0] * 700
del s._publish
try:
    s._publish()
except Exception as e:  # noqa: BLE001 - parts of publishing that need a full recording
    print("  (publish stopped early:", e, ")")
L = job.get("live") or {}
check("the page gets the timeline's loudness and what is still kept",
      len(L.get("tl_db", [])) == 600 and L.get("tl_end") == 700 and L.get("tl_from") == 120.0 and L.get("ai_paused") is False, {k: L.get(k) for k in ("tl_end", "tl_from", "ai_paused")})

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
