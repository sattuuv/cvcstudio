"""Campaign branding on clips, and the shape of the big title.

Titles are cleaned into short sentences, carrying at most one drawable
emoji at the end. A campaign contributes its hashtags, its small overlay
line and its logo to clips made for it — and to no others. The logo upload
route and one genuine render, checked by looking at the cover picture,
round it out. The model is never consulted.
"""

import io
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-campaign-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_VERIFY_EMAIL="0")
sys.path.insert(0, ".")

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402
from studio import auth, brain, creators, ctx, db, render, server  # noqa: E402

db.init()
render.install_fonts()
failures = []
ORIGIN = "https://clips.example.com"


def check(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


# --- Cleaning a title ---------------------------------------------------------
for label, raw, expected in [
    ("a sentence keeps its emoji and starts with a capital",
     "bro gave up on his own race 😭", "Bro gave up on his own race 😭"),
    ("a shouted title is calmed down",
     "HE REALLY THOUGHT THAT WOULD WORK 💀", "He really thought that would work 💀"),
    ("an emoji that can't be drawn is dropped",
     "this is insane 🦄 no way", "This is insane no way"),
    ("only one emoji, moved to the end",
     "Speed loses it 😤😤 at chat.", "Speed loses it at chat 😤"),
]:
    check(label, brain.hook_text(raw), expected)

check("links never get onto the video", "x.com" in brain.hook_text("visit www.x.com now 🔥"), False)
check("the AI is asked for a sentence; an emoji only when it adds something",
      "complete sentence" in brain.RULES
      and "An emoji is optional" in brain.RULES
      and "Never add one just to have one" in brain.RULES
      and "ALL CAPS, shown" not in brain.RULES)
check("a heading without an emoji stays without one",
      brain.hook_text("most traders quit right before this happens"),
      "Most traders quit right before this happens")

# --- Placing the emoji and wrapping the title ---------------------------------
placement = {"emoji": []}
events = render._hook_events("bro gave up on his own race 😭", 10, 466, placement)
check("the title text has no emoji character left in it (it is drawn as a picture)",
      any("😭" in event for event in events), False)
if render.emoji_font():
    placed = (placement["emoji"] or [{}])[0]
    check("the emoji is placed to the right of the words, on the title's line",
          (placed.get("ch"), 540 < placed.get("x", 0) < 1000,
           abs(placed.get("y", 0) + placed.get("size", 0) / 2 - 466) < 6),
          ("😭", True, True))


def title_rows(event_lines):
    # Every line is emitted twice (arriving, then settled); count distinct
    # vertical positions among the settled lines instead.
    positions = set()
    for line in event_lines:
        if line.startswith("Dialogue: 4"):
            positions.add(re.search(r"\\(?:pos|move)\(\d+,(\d+)", line).group(1))
    return len(positions)


long_placement = {"emoji": []}
long_events = render._hook_events(
    "he really thought nobody would notice that at all and kept going anyway 💀",
    10, 466, long_placement)
check("a long sentence takes a second line, never a third: the text is made smaller instead",
      title_rows(long_events), 2)
check("...and fits the frame",
      all(int(match.group(1)) < render.HOOK["size"]
          for line in long_events if (match := re.search(r"\\fs(\d+)", line))))

shouted_events = render._hook_events("WAIT FOR IT", 10, 466)
check("an old shouted title still draws",
      (title_rows(shouted_events),
       any(line.startswith("Dialogue: 3") for line in shouted_events)),
      (1, True))

# --- A campaign and its settings ----------------------------------------------
owner, _ = auth._create("clipper@example.com", "clipper", password_hash="x")
client = TestClient(server.app, base_url=ORIGIN, follow_redirects=False)
client.cookies.set(auth.COOKIE, auth.start_session(owner.id))
headers = {"Origin": ORIGIN}

creator = client.post("/api/creators", json={"name": "Faze"}, headers=headers).json()
created = client.post(
    f"/api/creators/{creator['id']}/campaigns",
    json={"name": "FaZe Flank", "brief": "Use #TheWeeknd, #fayewong #AD #ad"},
    headers=headers).json()
campaign_key = created["campaign"]["key"]
campaign_url = f"/api/creators/{creator['id']}/campaigns/{campaign_key}"
check("hashtags are read from the brief: no doubles",
      created["campaign"]["hashtags"], ["TheWeeknd", "fayewong", "AD"])

edited = client.put(
    campaign_url,
    json={"overlay_text": "@faze{flank}", "logo": "evil.exe", "logo_pos": "tr",
          "logo_size": "s", "hashtags": "TheWeeknd, #fayewong #AD #ad"},
    headers=headers).json()["campaign"]
check("hashtags typed by hand are tidied: one #, no doubles",
      edited["hashtags"], ["TheWeeknd", "fayewong", "AD"])
check("the small text can't carry caption commands", edited["overlay_text"], "@faze flank")
check("a form can't point the logo at a file", edited["logo"], "")

second = client.post(
    f"/api/creators/{creator['id']}/campaigns",
    json={"name": "Another deal", "brief": "Use #other"},
    headers=headers).json()["campaign"]
second_key = second["key"]

with ctx.as_user(owner.id):
    stored_creator = creators.get(creator["id"])
    check("a clip made for the campaign gets its hashtags first",
          creators.with_tags(stored_creator, ["funny", "theweeknd", "clips"], campaign_key),
          ["TheWeeknd", "fayewong", "AD", "funny", "clips"])
    check("a clip of another campaign gets that one's, and a clip of none keeps its own",
          (creators.with_tags(stored_creator, ["funny"], second_key),
           creators.with_tags(stored_creator, ["funny"], "")),
          (["other", "funny"], ["funny"]))

# --- Logo upload ---------------------------------------------------------------
png_buffer = io.BytesIO()
Image.new("RGBA", (300, 100), (255, 139, 51, 255)).save(png_buffer, "PNG")
upload = client.post(campaign_url + "/logo",
                     files={"file": ("logo.png", png_buffer.getvalue(), "image/png")},
                     headers=headers)
with ctx.as_user(owner.id):
    check("a PNG logo uploads onto the campaign",
          (upload.status_code, creators.campaign(upload.json(), campaign_key)["logo"]),
          (200, f"logo-{campaign_key}.png"))
check("...and can be shown",
      (client.get(campaign_url + "/logo").status_code,
       client.get(campaign_url + "/logo").headers["content-type"]),
      (200, "image/png"))
check("a file that isn't a picture is refused",
      client.post(campaign_url + "/logo",
                  files={"file": ("logo.png", b"not a picture", "image/png")},
                  headers=headers).status_code,
      400)
check("...and the good logo is still there", client.get(campaign_url + "/logo").status_code, 200)
check("other file types are refused",
      client.post(campaign_url + "/logo",
                  files={"file": ("logo.exe", b"MZ", "application/octet-stream")},
                  headers=headers).status_code,
      400)

with ctx.as_user(owner.id):
    stored_creator = creators.get(creator["id"])
    extras = creators.clip_extras(stored_creator, campaign_key)
    check("a clip made for the campaign gets its logo and small text",
          (Path(extras["logo"]["path"]).name, extras["logo"]["pos"],
           extras["logo"]["size"], extras["note"]),
          (f"logo-{campaign_key}.png", "tr", "s", "@faze flank"))
    check("each campaign has its own logo: the other one has none, nor has a clip of no campaign",
          (creators.clip_extras(stored_creator, second_key),
           creators.clip_extras(stored_creator, "")),
          ({}, {}))
    check("each campaign gets its own colour",
          (creators.campaign(stored_creator, campaign_key)["color"],
           creators.campaign(stored_creator, second_key)["color"]),
          (0, 1))

stranger, _ = auth._create("other@example.com", "other", password_hash="x")
stranger_client = TestClient(server.app, base_url=ORIGIN, follow_redirects=False)
stranger_client.cookies.set(auth.COOKIE, auth.start_session(stranger.id))
check("someone else can't see or change it",
      (stranger_client.get(campaign_url + "/logo").status_code,
       stranger_client.delete(campaign_url + "/logo", headers=headers).status_code),
      (404, 404))

# --- One real render, with and without the branding -----------------------------
render_dir = Path(os.environ["CLIPVAULT_STUDIO_DATA"]) / "render"
render_dir.mkdir()
source_file = render_dir / "src.mp4"
subprocess.run(
    ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
     "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=44100", "-t", "3",
     "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
     str(source_file)],
    check=True)
spoken = [{"w": word, "s": 0.2 + i * 0.4, "e": 0.5 + i * 0.4}
          for i, word in enumerate("he gave up on it".split())]

branded = render.render_clip(
    source_file, render_dir, "c1",
    {"start": 0.0, "end": 2.5, "hook": "bro gave up on his own race 😭",
     "style": "bounce", "layout": "blur"},
    spoken, 640, 360, extras=extras)
check("the clip renders with the logo, the line and the emoji",
      (render_dir / branded["file"]).stat().st_size > 20000)
check("no helper pictures are left behind", list(render_dir.glob("*.e*.png")), [])

branded_cover = Image.open(render_dir / branded["cover"]).convert("RGB")
unbranded = render.render_clip(
    source_file, render_dir, "c2",
    {"start": 0.0, "end": 2.5, "hook": "bro gave up on his own race",
     "style": "bounce", "layout": "blur"},
    spoken, 640, 360)
unbranded_cover = Image.open(render_dir / unbranded["cover"]).convert("RGB")
cover_width = branded_cover.width


def corner_average(image):
    return image.crop((cover_width - 300, 40, cover_width - 60, 110)).resize((1, 1)).getpixel((0, 0))


check("the logo is in the top right corner of the picture",
      sum(abs(a - b) for a, b in zip(corner_average(branded_cover),
                                     corner_average(unbranded_cover))) > 40)

client.delete(campaign_url + "/logo", headers=headers)
with ctx.as_user(owner.id):
    check("removing the logo takes it off new clips",
          "logo" in creators.clip_extras(creators.get(creator["id"]), campaign_key), False)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
