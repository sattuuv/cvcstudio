"""Headings that move: brand kits can have the heading pop, zoom, bounce, slide or come in word by word, go away
after some seconds, sit tilted like a sticker, keep to a side, and have rounder or squarer corners; a kit can put a
plain colour behind the video instead of the blurred copy. Every ready-made kit really draws (real ffmpeg)."""
import os, subprocess, sys, tempfile
from pathlib import Path
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-moves-"); os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import media, render, templates   # noqa: E402
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


lk = templates.clean_look({"hook": {"in": "bounce", "out": "fade", "after": 99, "rot": 40, "r": 200, "align": "left", "speed": "x"},
                           "fill": "#0e1014", "layout": "zoom"})
h = lk["hook"]
check("heading options are kept in range", (h["in"], h["out"], h["after"], h["rot"], h["r"], h["align"], h["speed"]) ==
      ("bounce", "fade", 15, 10, 60, "left", "quick"), h)
check("a plain colour behind the video is kept", lk["fill"] == "0E1014")
check("...only where the video doesn't fill the screen", templates.clean_look({"fill": "FFFFFF", "layout": "crop"})["fill"] is None)
check("unknown motions fall back to a plain fade", templates.clean_look({"hook": {"in": "spin", "out": "wobble"}})["hook"]["in"] == "fade")
check("old looks still draw the same (fade in, stays)", not templates.hook_moves(templates.clean_look({})))
check("a heading that bounces in moves", templates.hook_moves(lk))

ass = render.build_ass([], 0, 10, "This heading bounces in", templates.clean_look({})["cap"], [], 300, 1400,
                       hook_look=dict(templates.clean_look({})["hook"], **{"in": "bounce", "rot": -5, "out": "fade", "after": 4}))
check("a tilted heading is turned", "\\frz-5" in ass)
check("...it moves as it comes in", "\\move(" in ass)
check("...and goes after its seconds", "0:00:04" in ass)
ass = render.build_ass([], 0, 10, "One word at a time", templates.clean_look({})["cap"], [], 300, 1400,
                       hook_look=dict(templates.clean_look({})["hook"], **{"in": "words"}))
check("word by word: each word shows in turn", ass.count("\\alpha&HFF&\\t(") >= 4)

src = Path(tempfile.mkdtemp()) / "s.mp4"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i",
                "sine=frequency=440", "-t", "4", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(src)], check=True)
words = [{"w": w, "s": 0.2 + i * 0.4, "e": 0.5 + i * 0.4} for i, w in enumerate("no way he actually did that".split())]
out = Path(tempfile.mkdtemp())
bad = []
for t in templates.BUILTIN:
    if t["look"].get("cam") or t["look"]["layout"] in ("podcast", "split", "gameplay"):
        continue
    clip = {"start": 0.0, "end": 3.0, "hook": "A heading for this test 😂", "look": t["look"], "captions": True}
    try:
        got = render.render_clip(src, out, t["id"], clip, words, 640, 360)
        if abs(media.probe(out / got["file"])["duration"] - 3.0) > 0.3:
            bad.append(t["id"])
    except Exception as e:  # noqa: BLE001
        bad.append(f"{t['id']}: {str(e)[:200]}")
check("every ready-made brand kit draws a clip", not bad, bad)

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
