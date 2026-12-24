"""The large on-video text and the post description: either can be set per video, or kept as a
creator's standing wording for campaigns that demand a fixed line. Runs in-process in an isolated
data folder."""
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-bigtext-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import auth, creators, ctx, db, jobs, posting, render  # noqa: E402

db.init()
problems = []
NEWLINE = chr(10)


def verify(label, condition, extra=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {extra}" if extra and not condition else ""))
    if not condition:
        problems.append(label)


# Cleaning the overlay line: spacing tidied, one line only, capped, empties stay empty.
verify("the text is kept as typed, links and names included",
       creators.clean_hook("  Clipped from  @kai #ad  ") == "Clipped from @kai #ad")
verify("it is one line", creators.clean_hook("a\nb\x00c") == "a b c")
verify("it is short enough for the box", len(creators.clean_hook("x" * 200)) == 60)
verify("nothing typed is nothing",
       creators.clean_hook(None) == "" and creators.clean_hook("   ") == "")
verify("what is typed reaches the picture whole",
       "@kai #ad" in "\n".join(render._hook_events(render._clean("Clipped from @kai #ad"), 10, 300)))

person, _ = auth._create("bt@example.com", "Bt", password_hash="x")


def make_video(options=None, creator=None):
    return jobs.create({"type": "file", "path": "", "name": "v.mp4"}, options or {},
                       enqueue=False, creator=creator)


with ctx.as_user(person.id):
    verify("a video with no text asks the AI for one, as before",
           jobs.clean_options({}).get("hook_text") is None)
    verify("the text given for a video is kept",
           jobs.clean_options({"hook_text": " SUBSCRIBE "})["hook_text"] == "SUBSCRIBE")
    verify("an empty text is kept too, so it can clear a creator's",
           jobs.clean_options({"hook_text": ""}) == {"hook_text": ""})

    verify("by default there is no custom text", make_video()["options"]["hook_text"] == "")
    verify("a video can carry its own text",
           make_video({"hook_text": "WATCH THIS"})["options"]["hook_text"] == "WATCH THIS")

    streamer = creators.create({"name": "Streamer", "hook_text": "Clipped from @streamer"})
    verify("a creator keeps a standing text",
           creators.get(streamer["id"])["hook_text"] == "Clipped from @streamer")
    verify("a video of that creator uses it",
           make_video(creator=streamer["id"])["options"]["hook_text"] == "Clipped from @streamer")
    verify("a video can use another text than the creator's",
           make_video({"hook_text": "ONLY THIS ONE"}, streamer["id"])["options"]["hook_text"]
           == "ONLY THIS ONE")
    verify("...or none, and the AI writes them",
           make_video({"hook_text": ""}, streamer["id"])["options"]["hook_text"] == "")
    creators.update(streamer["id"], {"hook_text": ""})
    verify("a creator's text can be removed", creators.get(streamer["id"])["hook_text"] == "")

# The description is written once and reused for every clip.
verify("a description keeps its line breaks and its links",
       creators.clean_description("Follow @kai" + chr(13) + chr(10) + "https://example.com #ad  ")
       == "Follow @kai" + NEWLINE + "https://example.com #ad")
verify("it is cut at 2000 characters", len(creators.clean_description("x" * 5000)) == 2000)
verify("nothing typed is nothing",
       creators.clean_description(None) == "" and creators.clean_description(" " + NEWLINE + " ") == "")

with ctx.as_user(person.id):
    verify("a video can carry its own description",
           make_video({"description_text": "Set text"})["options"]["description_text"] == "Set text")
    verify("by default there is none", make_video()["options"]["description_text"] == "")
    other = creators.create({"name": "Other", "description_text": "Line 1" + NEWLINE + "Line 2"})
    inherited = make_video(creator=other["id"])["options"]["description_text"]
    verify("a creator's description is the start of each of their videos",
           inherited == "Line 1" + NEWLINE + "Line 2", repr(inherited))
    verify("...and one video can use another, or none",
           (make_video({"description_text": "Mine"}, other["id"])["options"]["description_text"],
            make_video({"description_text": ""}, other["id"])["options"]["description_text"])
           == ("Mine", ""))

clip = {"description": "My set text", "hashtags": ["gta", "clip"]}
verify("the AI's hashtags are added to the AI's description",
       posting._caption(clip, {"post_footer": ""}) == "My set text" + NEWLINE * 2 + "#gta #clip")
verify("a description the person wrote is posted as it is",
       posting._caption(dict(clip, fixed_description=True), {"post_footer": "Clipped from @x"})
       == "My set text" + NEWLINE * 2 + "Clipped from @x")

# Title and description are also embedded in the rendered file's metadata.
with patch.object(render, "_render_in", return_value={"file": "a.mp4"}) as encode:
    render.render_clip(Path("x.mp4"), Path(os.environ["CLIPVAULT_STUDIO_DATA"]) / "out", "a",
                       {"start": 0, "end": 5, "title": "T", "description": "D text"}, [], 1920, 1080)
    metadata = encode.call_args.kwargs.get("meta") or encode.call_args.args[-1]
    verify("the title and description are written into the file as well",
           metadata["description"] == "D text" and metadata["title"] == "T")

print("ALL PASSED" if not problems else f"{len(problems)} failed")
db.engine.dispose()
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if problems else 0)
