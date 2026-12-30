"""The export pack and the submit-ready checks, plus the queue fixes of
the same night: a claimed YouTube post parked by the daily allowance goes
back to scheduled (never stuck in "posting"), a clip given up on for
taking too long is marked so it cannot flip back to done, campaign links
from the ClipVault API cannot be javascript:, and endless numbers
(1e999) are refused cleanly instead of crashing."""
import os
import sys
import tempfile
import time
import zipfile
from concurrent.futures import Future
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-export-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import account, auth, clipvault, creators, ctx, db, jobs, posting, safe, templates  # noqa: E402

db.init()
failures = []


def verify(label, condition, extra=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {extra}" if extra and not condition else ""))
    if not condition:
        failures.append(label)


owner, _ = auth._create("export@example.com", "E", password_hash="x")

with ctx.as_user(owner.id):
    job = jobs.create({"type": "file", "path": "", "name": "v.mp4"}, {},
                      enqueue=False, creator=None)
    job["title"] = "Big Stream Highlights"
    clips_dir = Path(job["dir"]) / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    (clips_dir / "clip01.mp4").write_bytes(b"x" * 500)
    clip = {"id": "clip01", "status": "done", "file": "clip01.mp4",
            "title": "He said the line", "hook": "WAIT FOR IT",
            "description": "The moment everyone clipped", "hashtags": ["gaming", "ad"],
            "score": 87, "reason": "A clear payoff in the first seconds.",
            "start": 100.0, "end": 130.0, "version": 1}
    job["clips"].append(clip)
    job["status"] = "done"
    words = [{"w": w, "s": 100.0 + i * 0.4, "e": 100.35 + i * 0.4}
             for i, w in enumerate("wait for it he really said the line".split())]
    words.append({"w": "again.", "s": 104.0, "e": 104.4})
    (Path(job["dir"]) / "words.json").write_text(
        __import__("json").dumps(words), encoding="utf-8")
    jobs.save(job)

    srt = account.caption_srt(job, clip)
    verify("captions come out as .srt on the clip's own clock",
           srt.startswith("1\n00:00:00,000 --> ") and "wait for it" in srt
           and "again." in srt, srt[:120])
    verify("a clip with no caption words gives an empty .srt, not an error",
           account.caption_srt(job, {**clip, "start": 900.0, "end": 930.0}) == "")

    text = account.post_text(job, clip)
    verify("post text carries title, hashtags, score and why",
           "Title: He said the line" in text and "#gaming #ad" in text
           and "Why this moment: A clear payoff" in text
           and "100.0s to 130.0s" in text, text)

    bundle = account.zip_clips([(job["id"], "clip01")])
    with zipfile.ZipFile(bundle) as z:
        names = z.namelist()
        manifest = z.read("manifest.csv").decode("utf-8")
        packed_srt = z.read("He said the line.srt").decode("utf-8")
        packed_txt = z.read("He said the line.txt").decode("utf-8")
    verify("the zip is an export pack: video, captions, post text, manifest",
           names == ["He said the line.mp4", "He said the line.srt",
                     "He said the line.txt", "manifest.csv"], str(names))
    verify("the manifest names the clip, its score and its moment",
           "He said the line.mp4" in manifest and "87" in manifest
           and "Big Stream Highlights" in manifest, manifest)
    verify("packed captions and post text are the real ones",
           "wait for it" in packed_srt and "#ad" in packed_txt)
    again = account.zip_clips([(job["id"], "clip01")])
    verify("two downloads never share one zip file name", again != bundle)

# A YouTube post claimed ("posting") while the daily allowance is used up
# must go back to scheduled, or it is stuck for ever.
posting._mirror = lambda entry: None
posting._save = lambda: None
posting._yt_pause[0] = time.time() + 3600
claimed = {"id": "p1", "user": "u", "job": "j", "clip": "c", "creator": None,
           "account": "a", "account_name": "Ch", "platform": "youtube",
           "status": "posting", "due_at": time.time(), "title": "t", "tries": 0}
posting._post(claimed)
verify("a claimed YouTube post waits out the allowance as scheduled, not stuck",
       claimed["status"] == "scheduled" and claimed["due_at"] > time.time()
       and claimed["tries"] == 0, str(claimed))
posting._yt_pause[0] = 0

# A clip given up on for taking too long is marked, and a clip whose
# making escaped with an error does not sink the whole video.
slow = {"id": "clip09", "status": "rendering", "title": "Slow", "hook": ""}
never = Future()
jobs.CLIP_MINUTES = 0.0001
jobs._wait_for_clips({"dir": tempfile.gettempdir(), "creator": None, "clips": [slow]},
                     [(never, slow)], {"clip09": time.time() - 60}, 1)
verify("a clip stopped for taking too long is marked given up",
       slow["status"] == "error" and slow.get("given_up") is True, str(slow))
boom = Future()
boom.set_exception(RuntimeError("escaped"))
hurt = {"id": "clip10", "status": "rendering", "title": "Hurt", "hook": ""}
jobs._wait_for_clips({"dir": tempfile.gettempdir(), "creator": None, "clips": [hurt]},
                     [(boom, hurt)], {}, 1)
verify("one clip's escaped error marks that clip, not the video",
       hurt["status"] == "error" and "could not be made" in hurt["error"], str(hurt))

# Campaign data from the API: links and pictures are https-only, and
# pictures come through this server (the page blocks hotlinked ones).
row = clipvault._normalise({
    "id": "x1", "name": "Camp", "url": "javascript:alert(1)",
    "logo_url": "https://www.clipvaultclippings.com/logo.png",
    "thumbnail_url": "https://evil.example/thumb.png"})
verify("a javascript: campaign link never reaches the page",
       row["url"].startswith("https://www.clipvaultclippings.com/dashboard/"), row["url"])
verify("campaign pictures come through this server, unknown hosts dropped",
       row["logo_url"].startswith("/api/discover/img?") and row["thumbnail_url"] is None,
       str(row))
odd = clipvault._normalise({"id": "../../admin", "name": "Odd",
                            "min_views": "abc", "minViews": 5000, "rpm": -3})
verify("a campaign id cannot climb out of its own address",
       odd["url"].endswith("/dashboard/campaigns/..%2F..%2Fadmin"), odd["url"])
verify("a broken min_views falls back to the other spelling, pay never negative",
       odd["min_views"] == 5000 and odd["rpm"] == 0.0, str(odd))
verify("a manifest cell a spreadsheet would run as a formula is defused",
       account._csv_cell("=2+5") == "'=2+5" and account._csv_cell("He said") == "He said")
verify("a server path with spaces in it is hidden whole",
       safe.friendly(Exception("failed /srv/users/alice smith/clip.mp4"))
       == "failed [file]",
       safe.friendly(Exception("failed /srv/users/alice smith/clip.mp4")))
verify("a score of 0 is shown, not blanked",
       "Score: 0" in account.post_text({"title": "v"},
                                       {"title": "t", "score": 0, "start": 0, "end": 5}))

# Endless numbers from JSON (1e999) fall back instead of crashing.
verify("an endless template number falls back",
       templates._num(float("inf"), 1, 100, 42) == 42)
verify("an endless creator number falls back",
       creators._clamped_int(float("inf"), 1, 100, 7) == 7)
cleaned = creators._clean({"min_len": float("inf"), "rate_per_1k": float("nan")})
verify("endless creator fields clean to sane values",
       cleaned["min_len"] == 5 and cleaned["rate_per_1k"] == 0.0, str(cleaned))
rules = creators._rules({"min_len": float("inf"), "style": ["x"]}, creators.DEFAULTS)
verify("endless campaign-rule numbers and odd styles fall back, never crash",
       rules["min_len"] == creators.DEFAULTS["min_len"]
       and rules["style"] == creators.DEFAULTS["style"], str(rules))
verify("a not-a-number campaign rate is 0, not the maximum",
       creators._campaign({"name": "x", "rate": float("nan"),
                           "color": float("inf")})["rate"] == 0.0)

# The page itself: why-line, campaign check and captions download exist.
page = Path("web/index.html").read_text(encoding="utf-8")
verify("the clip window shows why the moment was picked",
       "Why this moment:" in page and "c.reason" in page)
verify("the clip window checks campaign brief details",
       "campCheck(j, c, cp, cr)" in page and "Missing campaign hashtag" in page)
verify("the clip window offers its captions as a file",
       "/captions.srt" in page)

print(f"\n{len(failures)} FAILED: {failures}" if failures else "\nALL PASS")
sys.exit(1 if failures else 0)
