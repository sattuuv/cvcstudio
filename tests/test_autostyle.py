"""Auto brand kit: the AI picks one ready-made look for a whole video from a picture of it. An answer that is not on
the list, or an AI that fails, leaves the usual look. No AI is called (it is stood in for)."""
import os, sys, tempfile
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-auto-"); os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import auth, autostyle, brain, ctx, db, jobs, templates   # noqa: E402
db.init()
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


seen = {}
def fake(prompt, schema=None, purpose="", **kw):
    seen.update(prompt=prompt, schema=schema, kw=kw)
    if seen.get("boom"):
        raise RuntimeError("busy")
    return seen["out"], "m", {}
brain.ask_ai = fake

check("every ready-made look but the cam one is on the AI's list",
      set(autostyle.choices()) == {t["id"] for t in templates.BUILTIN} - {"b-cam"})
seen["out"] = {"id": "b-podcast"}
check("the AI's pick is taken", autostyle.pick('Two "friends" talk', "Some channel") == "b-podcast")
check("...the title goes in without its quote marks", "Two 'friends' talk" in seen["prompt"])
check("...and the AI may only answer with a look on the list", seen["schema"]["properties"]["id"]["enum"] == list(autostyle.choices()))
seen["out"] = {"id": "b-cam"}
check("a look that is not on the list is refused", autostyle.pick("x") is None)
seen["out"] = "nonsense"
check("nonsense is refused", autostyle.pick("x") is None)
seen["boom"] = True
check("an AI that fails gives nothing, and never an error", autostyle.pick("x") is None)
seen["boom"] = False

from PIL import Image   # noqa: E402
import io               # noqa: E402
buf = io.BytesIO(); Image.new("RGB", (640, 360), (200, 80, 20)).save(buf, "JPEG")
sheet = Image.open(io.BytesIO(autostyle._grid([buf.getvalue()] * 6 + [b"broken"])))
check("frames are laid side by side in one picture, a broken one left out", sheet.size == (4 * 320, 2 * 180))
seen["out"] = {"id": "b-hype"}
autostyle.pick("x", thumb=buf.getvalue())
check("the picture is sent with the question", (seen["kw"].get("images") or [(b"", "")])[0][1] == "image/jpeg")

# a video made with Auto: the usual look until the AI has picked, then the picked one, once
u, _ = auth._create("auto@example.com", "A", password_hash="x")
with ctx.as_user(u.id):
    j = jobs.create({"type": "url", "url": "https://x"}, {"template": "auto"}, enqueue=False)
    o = j["options"]
    check("an Auto video starts with the usual look", o["template"] == "auto" and o["auto_style"] and o["look"] == templates.pick(None)[1])
    d = jobs.job_dir(j["id"]) if hasattr(jobs, "job_dir") else None
    jobs._auto_style(j, o, d or tempfile.mkdtemp())
    check("...and gets the look the AI picked", o["template"] == "b-hype" and o["look"] == templates.pick("b-hype")[1] and o["auto_picked"] == "b-hype")
    seen["out"] = {"id": "b-clean"}
    jobs._auto_style(j, o, d or tempfile.mkdtemp())
    check("...picked once only", o["template"] == "b-hype")
    j2 = jobs.create({"type": "url", "url": "https://y"}, {"template": "auto"}, enqueue=False)
    seen["boom"] = True
    jobs._auto_style(j2, j2["options"], tempfile.mkdtemp())
    check("an AI that fails leaves the usual look", j2["options"]["look"] == templates.pick(None)[1] and j2["options"]["auto_picked"] == "default")
    j3 = jobs.create({"type": "url", "url": "https://z"}, {"template": "b-clean"}, enqueue=False)
    check("a video with its own brand kit is never Auto", not j3["options"].get("auto_style") and j3["options"]["template"] == "b-clean")

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
