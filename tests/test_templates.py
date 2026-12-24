"""Clip templates: built-ins, personal ones, and how a video picks.

Built-in templates are read-only; an account's own can be created,
edited, made the default and removed. A new video uses its own pick,
else its streamer's, else the default, and each clip keeps a snapshot
of the look so later edits leave it untouched. Streamers predating
templates retain their old appearance, and every built-in must draw."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-tpl-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import auth, creators, ctx, db, jobs, render, templates  # noqa: E402

db.init()
failures = []


def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(label)


def raises(error_type, call):
    try:
        call()
    except error_type:
        return True
    return False


def new_video(**options):
    creator_id = options.pop("creator", None)
    return jobs.create(
        {"type": "file", "path": "", "name": "v.mp4"},
        options, enqueue=False, creator=creator_id,
    )


def caption_ass(words, cap_look, hook="hi", **kwargs):
    return render.build_ass(words, 0, 4, hook, cap_look, [], 400, 1400, **kwargs)


account, _ = auth._create("tpl@example.com", "T", password_hash="x")
with ctx.as_user(account.id):
    catalogue = templates.all_templates()
    verify("there are ready-made templates", len(catalogue["builtin"]) >= 6 and not catalogue["own"])
    verify("Bounce is the default to start with", catalogue["default"] == "b-bounce")
    verify(
        "a ready-made template can't be changed",
        raises(KeyError, lambda: templates.edit("b-bounce", {"name": "x"})),
    )

    mine = templates.add({
        "name": "  My <b>look</b> ",
        "look": {
            "cap": {
                "font": "Bangers", "color": "#ff0000", "size": 999,
                "y": 120, "anim": "nope",
            },
            "layout": "zoom",
        },
    })
    caption = mine["look"]["cap"]
    verify(
        "a new template's values are tidied",
        (
            mine["name"], caption["font"], caption["color"], caption["size"],
            caption["y"], caption["anim"], mine["look"]["layout"],
        ) == ("My b look /b", "Bangers", "FF0000", 200, 95.0, "pop", "zoom"),
        str(mine),
    )
    verify(
        "a made-up font is not kept",
        templates.clean_look({"cap": {"font": "Comic Sans"}})["cap"]["font"]
        == "Poppins ExtraBold",
    )

    plain = new_video()
    verify(
        "a video with nothing picked uses the default",
        plain["options"]["template"] == "b-bounce"
        and plain["options"]["look"]["cap"]["font"] == "Poppins ExtraBold",
    )
    picked = new_video(template=mine["id"])
    verify(
        "a video uses the template picked for it",
        picked["options"]["template"] == mine["id"]
        and picked["options"]["look"]["layout"] == "zoom",
    )
    verify("its layout follows the template", picked["options"]["layout"] == "zoom")

    templates.set_default(mine["id"])
    verify(
        "an own template can be the default",
        templates.all_templates()["default"] == mine["id"]
        and new_video()["options"]["template"] == mine["id"],
    )

    streamer = creators.create(
        {"name": "Streamer", "channel": "https://www.twitch.tv/somebody"}
    )
    creators.update(streamer["id"], {"template": "b-hype"})
    verify(
        "a streamer's video uses the streamer's template",
        new_video(creator=streamer["id"])["options"]["template"] == "b-hype",
    )
    verify(
        "picking one for the video wins over the streamer's",
        new_video(creator=streamer["id"], template="b-box")["options"]["template"] == "b-box",
    )
    verify(
        "a streamer can't be given a template that isn't there",
        raises(
            ValueError,
            lambda: creators.update(streamer["id"], {"template": "t-00000000"}),
        ),
    )
    live_settings = creators.settings_for(creators.get(streamer["id"]))
    verify(
        "live recordings get the streamer's look",
        live_settings["template"] == "b-hype"
        and live_settings["look"]["cap"]["font"] == "Anton",
    )

    # Clips snapshot their look; editing or deleting changes nothing.
    finished = new_video(template=mine["id"])
    finished["clips"].append({
        "id": "clip01", "status": "done", "start": 0, "end": 10,
        "look": finished["options"]["look"], "template": mine["id"],
    })
    jobs.save(finished)
    templates.edit(mine["id"], {"look": {"cap": {"font": "Anton"}}})
    verify(
        "changing a template leaves clips already made alone",
        finished["clips"][0]["look"]["cap"]["font"] == "Bangers",
    )
    templates.drop(mine["id"])
    verify(
        "deleting the default template falls back to Bounce",
        templates.all_templates()["default"] == "b-bounce",
    )

    # Pre-template streamers are migrated onto a matching look, once.
    veteran = creators.create(
        {"name": "Old one", "channel": "https://www.twitch.tv/oldone"}
    )
    legacy_record = creators.get(veteran["id"])
    legacy_record.update(style="hype", layout="zoom", template="", template_v=0)
    creators._fix(legacy_record)
    migrated = templates.get(legacy_record["template"])
    verify(
        "an old streamer with Hype and Zoomed in gets a matching template",
        migrated
        and migrated["look"] == templates.clean_look(templates.legacy("hype", "zoom")),
        str(migrated),
    )
    again = dict(legacy_record, template="", template_v=0)
    creators._fix(again)
    verify(
        "that template is made only once",
        again["template"] == legacy_record["template"]
        and len(templates.all_templates()["own"]) == 1,
    )
    clean_record = dict(legacy_record, style="clean", layout="blur", template="", template_v=0)
    creators._fix(clean_record)
    verify(
        "an old streamer with Clean gets the ready-made Clean",
        clean_record["template"] == "b-clean",
    )

    # Caption drawing: legacy styles, every built-in, hidden headings.
    words = [
        {"w": word, "s": i * 0.4, "e": i * 0.4 + 0.35}
        for i, word in enumerate("this is the craziest thing I have ever seen".split())
    ]
    verify(
        "an old caption style and its template draw the same",
        all(
            caption_ass(words, style) == caption_ass(words, templates.legacy(style)["cap"])
            for style in ("bounce", "hype", "clean")
        ),
    )
    verify(
        "every ready-made template draws captions",
        all("Dialogue" in caption_ass(words, builtin["look"]["cap"]) for builtin in templates.BUILTIN),
    )
    heading_hidden = caption_ass(
        words, templates.legacy("bounce")["cap"],
        hook="hello there", show_hook=False,
    )
    verify(
        "a template can hide the heading",
        "Style: Hook" in heading_hidden and ",Hook,," not in heading_hidden,
    )

    # Heading typography and caption backing boxes.
    styled = templates.clean_look({
        "hook": {"font": "Bangers", "color": "#ff0000", "bg": False},
        "cap": {"bg": True, "bgc": "112233"},
    })
    ass = caption_ass(words, styled["cap"], hook="hello there", hook_look=styled["hook"])
    verify("a heading can have its own font and colour", "\\fnBangers\\c&H0000FF&" in ass)
    verify(
        "a heading without its box gets an outline instead",
        "\\bord6" in ass and ",Hook,,0,0,0,,{\\an7" not in ass,
    )
    verify("captions can sit on a box", "\\c&H332211&\\p1" in ass)
    verify("the classic heading is unchanged", "\\fn" not in caption_ass(words, "bounce"))
    preview_mp4, preview_jpg = templates.sample()
    verify(
        "with no videos yet, previews play moving colours",
        preview_mp4.is_file() and preview_jpg.is_file()
        and preview_mp4.stat().st_size > 1000,
    )

    # Cam placement: stacked full-width versus a corner overlay.
    cam_template = templates.get("b-cam")
    verify(
        "there's a ready-made style with the cam on top",
        cam_template and cam_template["look"]["cam"] == {"x": 0, "y": 0, "w": 100, "h": 40},
    )
    verify(
        "a cam box is kept inside the frame",
        templates.clean_look({"cam": {"x": 90, "y": -5, "w": 30, "h": 200}})["cam"]
        == {"x": 70.0, "y": 0.0, "w": 30.0, "h": 100.0},
    )
    stacked = render.cam_plan(
        cam_template["look"]["cam"], {"x": 0, "y": 0.4, "w": 0.2, "h": 0.25}, 1280, 720
    )
    verify(
        "a full-width cam at the top is stacked over the game",
        stacked["stack"] and stacked["bh"] == 768
        and stacked["seam"] == 768 and stacked["sw"] == 256,
    )
    stacked_filter = render.cam_filter(stacked, "crop", 1920)
    verify(
        "the game fills the rest under a stacked cam",
        "pad=1080:1920:0:768" in stacked_filter
        and "overlay=0:0:shortest=1[v0]" in stacked_filter,
    )
    corner = render.cam_plan(
        {"x": 4, "y": 4, "w": 44, "h": 17},
        {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2},
        1920, 1080,
    )
    verify(
        "a corner cam sits over the game",
        not corner["stack"]
        and "[s0]setpts=PTS-STARTPTS,fps" in render.cam_filter(corner, "blur", 608),
    )
    verify(
        "no cam found: no cam in the clip",
        render.cam_plan(cam_template["look"]["cam"], None, 1280, 720) is None,
    )
    creators.update(streamer["id"], {"cam": {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.3}})
    verify(
        "a streamer keeps where their cam is",
        creators.get(streamer["id"])["cam"] == {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.3},
    )
    creators.update(streamer["id"], {"cam": None, "cam_none": True})
    verify("and it can be cleared", creators.get(streamer["id"])["cam"] is None)

    # Heading outline width, including none at all.
    no_outline = templates.clean_look({"hook": {"bg": False, "outline": 0}})
    verify(
        "a heading without a box can have no outline",
        "\\bord" not in caption_ass(
            words, no_outline["cap"], hook="hello", hook_look=no_outline["hook"]
        ),
    )
    boxed_outline = templates.clean_look({"hook": {"bg": True, "outline": 4}})
    verify(
        "a boxed heading can have an outline too",
        "\\bord4" in caption_ass(
            words, boxed_outline["cap"], hook="hello", hook_look=boxed_outline["hook"]
        ),
    )
    verify(
        "a heading without a box gets an outline by default",
        templates.clean_look({"hook": {"bg": False}})["hook"]["outline"] == 6,
    )

    # Hand-drawn source boxes for the cam and the shown game area.
    drawn = templates.clean_look({
        "cam": {"x": 0, "y": 0, "w": 100, "h": 40},
        "cam_src": {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.3},
        "game_src": {"x": 0.25, "y": 0, "w": 0.5, "h": 1},
    })
    verify(
        "a style keeps a drawn cam box and part of the video",
        drawn["cam_src"] == {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.3}
        and drawn["game_src"]["w"] == 0.5,
    )
    defaults = templates.clean_look({})
    verify(
        "no drawn boxes by default",
        defaults["cam_src"] is None and defaults["game_src"] is None,
    )

    data_root = Path(os.environ["CLIPVAULT_STUDIO_DATA"])
    game_video = data_root / "game.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=3:r=30",
            "-f", "lavfi", "-i", "sine=d=3",
            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(game_video),
        ],
        check=True,
    )
    render.install_fonts()
    output_dir = data_root / "out"
    rendered = render.render_clip(
        game_video, output_dir, "g1",
        {"start": 0, "end": 2, "hook": "hi", "look": drawn},
        words, 1280, 720,
    )
    verify(
        "a clip with a drawn cam and part of the video is made",
        (output_dir / "g1.mp4").stat().st_size > 10000,
        str(rendered),
    )
    drawn_plan = render.cam_plan(drawn["cam"], drawn["cam_src"], 1280, 720)
    verify("the drawn cam box is what's cut out", (drawn_plan["sx"], drawn_plan["sw"]) == (128, 384))

    # Previews can play one of the account's own videos.
    own_video = new_video()
    own_video["source_path"] = str(game_video)
    jobs.save(own_video)
    candidates = templates.sample_videos()
    verify(
        "your videos can be picked for previews",
        any(candidate["id"] == own_video["id"] for candidate in candidates),
        str(candidates)[:200],
    )
    templates.pick_sample(own_video["id"])
    _preview_mp4, preview_jpg = templates.sample()
    verify(
        "previews then play that video",
        (preview_jpg.parent / "style-sample.txt").read_text(encoding="utf-8") == str(game_video)
        and (preview_jpg.parent / "style-sample-blur.jpg").is_file(),
    )

    # Rounded cam corners and a coloured border.
    framed = templates.clean_look({
        "cam": {"x": 0, "y": 0, "w": 100, "h": 40},
        "cam_style": {"r": 999, "bw": 6, "bc": "#ff8b33"},
    })
    verify(
        "a cam's corners and border are kept, tidied (corners at most fully round)",
        framed["cam_style"] == {"r": 50, "bw": 6, "bc": "FF8B33"},
        str(framed["cam_style"]),
    )
    verify(
        "no corners or border by default",
        templates.clean_look({})["cam_style"] == {"r": 0, "bw": 0, "bc": "FFFFFF"},
    )
    framed_plan = render.cam_plan(
        framed["cam"], {"x": 0, "y": 0.4, "w": 0.2, "h": 0.25}, 1280, 720
    )
    frame_images = render.cam_frame(framed_plan, framed["cam_style"], output_dir, "cf")
    verify(
        "the shape and the border are made for the cam's box",
        set(frame_images) == {"mask", "border"}
        and all(image.is_file() for image in frame_images.values()),
    )
    framed_filter = render.cam_filter(framed_plan, "crop", 1920, "", {"mask": 1, "border": 2})
    verify(
        "the clip rounds the cam and draws its border over it",
        "alphamerge" in framed_filter and "[2:v]overlay" in framed_filter,
    )
    verify(
        "a plain cam needs neither",
        render.cam_frame(framed_plan, {"r": 0, "bw": 0}, output_dir, "cf2") == {},
    )
    render.render_clip(
        game_video, output_dir, "g2",
        {"start": 0, "end": 2, "hook": "hi", "look": framed},
        words, 1280, 720,
        extras={"cam": {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.3}},
    )
    verify(
        "a clip with a rounded, bordered cam is made, and its pictures are cleared",
        (output_dir / "g2.mp4").stat().st_size > 10000
        and not list(output_dir.glob("g2.cam*")),
    )

print("\nALL PASS" if not failures else f"\n{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
