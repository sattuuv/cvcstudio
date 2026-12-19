"""Job pipeline: get video -> audio -> transcript -> AI picks -> rendered clips. One heavy task at a time."""
import collections
import json
import os
import math
import queue
import re
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path

from . import ai, brain, config, creators, ctx, facecam, fetch_model, games, hashtags, load, media, quality, render, roman, safe, templates, transcribe, usage

class _FairQueue:
    """Whose video is next. Each person has their own line and the lines take turns, so someone who adds ten
    videos does not make everyone else wait behind all ten. Small tasks (re-making one clip) go first."""

    def __init__(self):
        self.cv = threading.Condition()
        self.quick = collections.deque()
        self.lines = {}                       # user -> their waiting videos, oldest first
        self.turn = collections.deque()       # users with something waiting, in the order they will be served
        self.epoch = 0                        # goes up whenever the line moves
        self._pos = (0.0, {})
        self.running = 0                      # videos being worked on right now
        self.last_start = 0.0
        self.held = False                     # videos are waiting only because the machine is near full

    def _room(self) -> bool:
        """May one more video start? One always may. More only while the machine has room, and a few seconds
        after the last one started, so its weight is already showing in the measurements."""
        if self.running == 0:
            return True
        return self.running < config.JOB_WORKERS and time.time() - self.last_start > 6 and not load.busy()

    def done(self, jid=None):
        with self.cv:
            self.running = max(0, self.running - 1)
            self.cv.notify_all()

    def put(self, item, user=None):
        with self.cv:
            if user is None:
                self.quick.append(item)
            else:
                if user not in self.lines:
                    self.lines[user] = collections.deque()
                    self.turn.append(user)
                self.lines[user].append(item)
            self.epoch += 1
            self.cv.notify()

    def get(self, quick_only=False):
        with self.cv:
            while True:
                if self.quick:
                    self.epoch += 1
                    return self.quick.popleft()
                if not quick_only and self.turn:
                    if self._room():
                        break
                    if not self.held:
                        self.held = True
                        self.epoch += 1
                elif self.held:
                    self.held = False
                    self.epoch += 1
                self.cv.wait(1.0)             # looked at again every second: the line moves the moment there is room
            self.epoch += 1
            self.held = False
            self.running += 1
            self.last_start = time.time()
            user = self.turn.popleft()
            item = self.lines[user].popleft()
            if self.lines[user]:
                self.turn.append(user)
            else:
                del self.lines[user]
            return item

    def ahead(self) -> dict:
        """job id -> how many videos will start before it. Worked out at most once a second."""
        with self.cv:
            if time.time() - self._pos[0] < 1:
                return self._pos[1]
            out, lines, order, n = {}, {u: list(q) for u, q in self.lines.items()}, list(self.turn), 0
            depth = 0
            while order:
                nxt = []
                for u in order:
                    if depth < len(lines[u]):
                        out[lines[u][depth][1]] = n
                        n += 1
                        if depth + 1 < len(lines[u]):
                            nxt.append(u)
                order, depth = nxt, depth + 1
            self._pos = (time.time(), out)
            return out


_q = _FairQueue()
_live_q: "queue.Queue" = queue.Queue()   # live clips never wait behind a long video
_jobs: dict = {}
_by_user: dict = {}                       # user -> {job id: job}: listing one person's videos never scans everyone's
_lock = threading.RLock()
on_clip_ready: list = []   # callbacks (job, clip), run once when a clip first finishes

DEFAULTS = {"max_clips": 6, "min_len": 15, "max_len": 60, "style": "bounce", "layout": "blur", "quality": 720,
            "range_start": None, "range_end": None, "captions": True, "hook_text": "", "description_text": "",
            "lang": "en",        # lang: the language spoken
            "template": "", "cap_lang": "", "ask": "",   # ask: Tell AI. cap_lang: the captions' language ("" is the language spoken)
            "auto_count": False, "auto_len": False}      # left to the AI: how many clips, and how long each is
AUTO_LEN = (10, 90)      # Length on Auto: each clip as long as its moment, inside these


LIMITS = {"max_clips": (1, 50), "min_len": (5, 10800), "max_len": (10, 10800), "quality": (360, 2160)}


def clean_options(options) -> dict:
    """Only known settings, each inside its allowed range. Raises ValueError on nonsense."""
    out = {}
    for k, v in (options if isinstance(options, dict) else {}).items():
        if k == "captions":
            if not isinstance(v, bool):
                raise ValueError("Captions must be on or off.")
            out[k] = v
            continue
        if k in ("auto_count", "auto_len"):      # left to the AI: how many clips, how long each is
            out[k] = v is True
            continue
        if k in ("hook_text", "description_text"):     # kept even when empty: it clears the creator's own text for this video
            out[k] = creators.clean_hook(v) if k == "hook_text" else creators.clean_description(v)
            continue
        if k not in DEFAULTS or v in ("", None):
            continue
        if k in LIMITS:
            lo, hi = LIMITS[k]
            # 1e999 is valid JSON and parses to float inf, and a 400-digit integer is valid JSON too: both
            # used to raise OverflowError here, which no endpoint catches, so the upload answered 500
            # instead of the intended 400. A number that cannot be counted is refused like any bad value.
            try:
                num = float(v)
            except OverflowError:
                raise ValueError("That setting isn't a number.")
            if not math.isfinite(num):
                raise ValueError("That setting isn't a number.")
            v = max(lo, min(hi, int(num)))
        elif k == "style":
            v = v if v in render.STYLES else DEFAULTS["style"]
        elif k == "layout":
            v = v if v in render.LAYOUTS else DEFAULTS["layout"]
        elif k == "lang":
            v = v if fetch_model.known(v) else DEFAULTS["lang"]
        elif k == "template":
            v = str(v)[:12]                      # checked when the video is created (templates.pick)
        elif k == "ask":                         # Tell AI: what to look for in this video, in their own words
            v = " ".join(str(v).split())[:300]
            if not v:
                continue
        elif k == "cap_lang":                    # the captions' language: "" is the language spoken
            v = v if v in brain.CAP_LANGS else ""
        else:                                    # range_start, range_end: seconds into the video
            try:
                v = float(v)
            except OverflowError:
                raise ValueError("That part of the video isn't valid.")
            if not math.isfinite(v) or v < 0:
                raise ValueError("That part of the video isn't valid.")
        out[k] = v
    if out.get("range_end") is not None and out["range_end"] <= out.get("range_start", 0):
        raise ValueError("The end of the chosen part must be after its start.")
    return out


def job_dir(jid) -> Path:
    return Path(_jobs[jid]["dir"])


HIDDEN = ("dir", "user", "source_path", "recover", "live_state")


def public(job) -> dict:
    """What the browser may see: no server paths, no owner id."""
    out = {k: v for k, v in job.items() if k not in HIDDEN}
    out["source"] = {k: v for k, v in job["source"].items() if k != "path"}
    out["clips"] = [{k: v for k, v in c.items() if k not in ("src", "fixed_words", "fixed_for", "heard", "trans_words", "trans_for", "layers")}
                    for c in job["clips"] if c.get("status") != "dropped"]
    for o in out["clips"]:                  # the Studio's layer: only whether it's there (its words come with /studio/layers)
        c = next((x for x in job["clips"] if x["id"] == o["id"]), {})
        if c.get("layers"):
            o["layers"] = {"file": c["layers"].get("file"), "ok": layers_ready(job, c)}
    if job.get("kind") != "live" and job.get("status") == "done":
        out["kept"] = kept(job)
    ai = job.get("ai") or {}
    out["ai"] = {"tokens": ai.get("tokens", 0), "note": ai.get("note", ""), "used": bool(ai.get("model"))}   # never the model, never raw errors
    if job.get("status") == "queued":
        n = _q.ahead().get(job["id"])
        if n:
            out["stage"] = (f"High demand right now: {n} video{'s' if n != 1 else ''} ahead of yours" if _q.held else
                            f"Waiting in line: {n} video{'s' if n != 1 else ''} ahead of yours")
        elif n == 0 and _q.held:
            out["stage"] = "High demand right now: yours is next"
    return out


def save(job):
    ctx.bump(job.get("user"))
    with _lock:
        d = Path(job["dir"])
        for _ in range(5):
            try:
                text = json.dumps(job, indent=1)
                break
            except RuntimeError:  # changed mid-dump by another thread
                time.sleep(0.05)
        else:
            return
        tmp = d / "job.json.tmp"
        tmp.write_text(text, encoding="utf-8")
        _put_in_place(tmp, d / "job.json")


def _put_in_place(tmp: Path, target: Path):
    """Move the freshly written job.json over the old one.

    Windows refuses this ("Access is denied") for a moment whenever anything else has the old file open: a virus
    scanner, the search indexer, or another part of ClipVault Studio reading it. A download saves many times a second, so it
    happens, and it used to stop the whole video. So it is tried again a few times, and if the file is still busy
    it is written in place; as a last resort this save is skipped, because the next one carries the same news."""
    for i in range(8):
        try:
            tmp.replace(target)
            return
        except PermissionError:
            time.sleep(0.05 * (i + 1))
    try:
        target.write_text(tmp.read_text(encoding="utf-8"), encoding="utf-8")
        tmp.unlink(missing_ok=True)
    except OSError:
        pass


class Cancelled(Exception):
    """The owner cancelled this video: its work stops at the next step."""


def _set(job, **kw):
    if job.get("cancel_asked") and "status" not in kw and not kw.get("_final"):
        raise Cancelled()
    kw.pop("_final", None)
    with _lock:
        job.update(kw)
    save(job)


CANCELLED = "Cancelled by you."


def cancel(job) -> dict:
    """Stop a video that is waiting or being made. Clips already finished are kept; the rest are dropped."""
    if job.get("kind") == "live" or job.get("status") not in ("queued", "running"):
        raise ValueError("Only a video that is still being made can be cancelled.")
    job["cancel_asked"] = True
    for c in job["clips"]:
        if c.get("status") in ("queued", "rendering"):
            c.update(status="dropped", error=None)        # not made: gone, not shown as a failed clip
    _set(job, status="error", error=CANCELLED, stage="Cancelled", _final=True)
    return job


def _remap(path, folder: Path):
    """Paths saved before data moved into per-user folders (or on another machine): find the file by name."""
    if path and not Path(path).exists():
        cand = folder / Path(str(path).replace("\\", "/")).name
        if cand.exists():
            return str(cand)
    return path


def _load_file(f: Path, uid: str):
    try:
        job = json.loads(f.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    for c in job.get("clips") or []:          # cancelled before this fix: those unfinished clips were left as errors
        if c.get("status") == "error" and c.get("error") == "Cancelled.":
            c.update(status="dropped", error=None)
    job.update(dir=str(f.parent), user=uid)
    job.setdefault("kind", "video")
    job.setdefault("creator", None)
    job.setdefault("options", {}).setdefault("captions", True)
    if job.get("source_path"):
        job["source_path"] = _remap(job["source_path"], f.parent)
    if job.get("source", {}).get("path"):
        job["source"]["path"] = _remap(job["source"]["path"], f.parent)
    if job.get("status") in ("queued", "running") and job.get("kind") != "live":
        # Picked up again as soon as the server is back (jobs.start), from the last finished part of the transcript.
        job.update(status="queued", stage="Picking up where it stopped", error=None, resume=True)
    if job.get("status") == "live":
        from . import capture
        if capture.running(job["id"]):
            job["attach"] = True          # the recorder kept recording through the update: live.start picks it up
        else:
            job.update(status="done", stage="Recording paused by a server update", was_live=True)
    buffered = job.get("kind") == "live" and any((f.parent / "buffer").glob("*.ts"))
    for c in job.get("clips", []):
        c.setdefault("captions", job["options"]["captions"])
        if c.get("src"):
            c["src"] = _remap(c["src"], f.parent / "clips")
        if c.get("status") in ("rendering", "queued"):
            if job.get("attach"):
                c["status"] = "queued"  # the recording is still going: live.attach finishes these
            elif buffered and not c.get("src"):
                c["status"] = "queued"  # the stream is still on disk: live.recover() finishes these
                job["recover"] = True
            elif job.get("resume"):
                c["status"] = "queued"  # the video is being picked up again: this clip is made then
            elif job.get("kind") != "live" and (f.parent / "words.json").is_file():
                c["status"] = "queued"  # a single clip being re-made: jobs.start() makes it again
                job.setdefault("remake", []).append(c["id"])
            else:
                c.update(status="error", error="Interrupted by a restart. Open it and press Save and re-make.")
    _jobs[job["id"]] = job
    _by_user.setdefault(uid, {})[job["id"]] = job


def load_user(uid: str):
    d = config.USERS_DIR / uid
    for f in list((d / "jobs").glob("*/job.json")) + list((d / "creators").glob("*/*/*/job.json")):
        _load_file(f, uid)


def load_all():
    for d in config.USERS_DIR.iterdir():
        if d.is_dir():
            load_user(d.name)


def all_jobs() -> list:
    """Every user's jobs. Only for background work; never send this to a browser."""
    with _lock:
        return list(_jobs.values())


def list_jobs():
    u = ctx.uid()
    with _lock:
        return sorted((dict(j) for j in _by_user.get(u, {}).values()), key=lambda j: -j["created"])


def get(jid):
    """The job, only if it belongs to whoever this code is running for."""
    job = _jobs.get(jid)
    return job if job and job["user"] == ctx.uid() else None


def busy_count() -> int:
    u = ctx.uid()
    return sum(1 for j in list(_by_user.get(u, {}).values()) if j["kind"] == "video" and j["status"] in ("queued", "running"))


def waiting_total() -> int:
    return sum(1 for j in list(_jobs.values()) if j["kind"] == "video" and j["status"] == "queued")


def queue_epoch() -> int:
    return _q.epoch


def running_now() -> int:
    return _q.running


def create(source: dict, options: dict, enqueue=True, creator=None, kind="video") -> dict:
    jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:10]
    c = creators.get(creator) if creator else None
    asked = creators.campaign(c, (options or {}).get("campaign"))      # a video without a streamer can have one too
    camp = ((options or {}).get("campaign") if asked and asked.get("ready", True) else (c or {}).get("campaign_use", "")) or ""
    if c:
        d = creators.root(c["id"]) / ("live" if kind == "live" else "videos") / jid
        s = creators.settings_for(c, camp)          # a campaign's own result rules win over the creator's
        base = {**DEFAULTS, **{k: s[k] for k in ("max_clips", "min_len", "max_len", "style", "layout", "captions", "lang") if k in s},
                "hook_text": creators.clean_hook(s.get("hook_text")),
                "description_text": creators.clean_description(s.get("description_text"))}
        if s.get("focus"):
            base["focus"] = s["focus"]
    else:
        d, base, creator = config.user_dir(ctx.uid()) / "jobs" / jid, dict(DEFAULTS), None
        if camp and asked:                          # no streamer: the campaign's own result rules
            base.update({k: asked["rules"][k] for k in ("max_clips", "min_len", "max_len", "style", "layout") if k in asked["rules"]})
            if asked["rules"].get("focus"):
                base["focus"] = asked["rules"]["focus"]
    d.mkdir(parents=True)
    if c:                                           # the streamer's caption language, unless the video picks its own
        base.update(cap_lang=c.get("cap_lang") or "")
    picked = clean_options(options)
    opts = {**base, **picked}
    # the look of its clips: the template picked for this video, else the streamer's, else the account's default
    # Auto: the AI picks a ready-made look from a picture of the video when it starts (_auto_style); until then,
    # and if that fails, the usual look
    auto = opts.get("template") == templates.AUTO_ID
    opts["template"], opts["look"] = templates.pick(None if auto else opts.get("template"), c)
    if auto:
        opts.update(template=templates.AUTO_ID, auto_style=True, auto_q="quality" not in picked)
    if picked.get("layout") and not picked.get("template"):    # a layout chosen for this video (e.g. gameplay) wins
        opts["look"] = {**opts["look"], "layout": picked["layout"]}
    opts["layout"] = opts["look"]["layout"]
    if "quality" not in picked:                     # worked out from the style: as sharp as what it shows needs
        opts["quality"] = render.needed_height(opts["look"], (c or {}).get("cam"))
    if opts.get("auto_len"):
        opts["min_len"], opts["max_len"] = AUTO_LEN
    if opts["min_len"] >= opts["max_len"]:
        opts["min_len"] = max(5, opts["max_len"] - 5)
    job = {"id": jid, "user": ctx.uid(), "kind": kind, "creator": creator, "dir": str(d), "created": time.time(), "source": source,
           "options": opts, "status": "queued", "stage": "Waiting", "progress": 0.0,
           "title": source.get("name", ""), "uploader": "", "duration": 0, "clips": [], "error": None, "ai": {},
           # the campaign this video or recording is clipped for: the creator's campaign in use, unless one is named
           "campaign": camp}
    with _lock:
        _jobs[jid] = job
        _by_user.setdefault(job["user"], {})[jid] = job
    save(job)
    if enqueue:
        _q.put(("job", jid, None), user=job["user"])
    return job


def enqueue(job):
    save(job)
    _q.put(("job", job["id"], None), user=job["user"])


def submit(fn):
    """Run any heavy task (a render, a cleanup) on the single worker, in order."""
    _q.put(("fn", ctx.bind(fn), None))


def submit_live(fn):
    """Live-stream renders and cleanups: their own workers (config.LIVE_RENDER_WORKERS), so a long video can never
    hold them up."""
    _live_q.put(ctx.bind(fn))


def _live_worker():
    while True:
        fn = _live_q.get()
        try:
            fn()
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def delete(jid):
    with _lock:
        job = _jobs.pop(jid, None)
        if job:
            _by_user.get(job["user"], {}).pop(jid, None)
    if job:
        ctx.bump(job["user"])
        shutil.rmtree(job["dir"], ignore_errors=True)
    return bool(job)


def _tags(v) -> list:
    raw = v if isinstance(v, list) else str(v or "").replace(",", " ").split()
    out = []
    for t in raw:
        t = re.sub(r"[^\w]", "", str(t).lstrip("#"))[:40]
        if t and t.lower() not in (x.lower() for x in out):
            out.append(t)
    return out[:30]


def update_text(jid, cid, changes: dict):
    """The post text only (title, description, hashtags): saved straight away, the video is not made again."""
    job = _jobs[jid]
    clip = next(c for c in job["clips"] if c["id"] == cid)
    for k, n in (("title", 100), ("description", 2000)):
        if k in changes:
            clip[k] = str(changes[k] or "")[:n]
    if "hashtags" in changes:
        clip["hashtags"] = _tags(changes["hashtags"])
    if "draft" in changes:
        d = changes["draft"] if isinstance(changes["draft"], dict) else {}
        keep = {}
        for k in ("hook", "style", "layout", "template"):
            if k in d:
                keep[k] = str(d[k])[:60 if k == "hook" else 20]
        for k in ("start", "end"):
            if k in d:
                try:
                    v = round(float(d[k]), 2)
                    if math.isfinite(v) and v >= 0:
                        keep[k] = v
                except (TypeError, ValueError):
                    pass
        if keep:
            clip["draft"] = keep
        else:
            clip.pop("draft", None)
    save(job)
    f = Path(job["dir"]) / "clips" / f"{cid}.json"
    if f.parent.is_dir():
        f.write_text(json.dumps({k: clip.get(k) for k in ("title", "description", "hashtags", "hook", "start", "end", "score")}, indent=1), encoding="utf-8")
    return clip


def copy_clip(jid, cid, changes: dict):
    """A new clip from this one, with the changes: the original and where it was posted stay as they are."""
    job = _jobs[jid]
    clip = next(c for c in job["clips"] if c["id"] == cid)
    n = 2
    while any(c["id"] == f"{cid}-{n}" for c in job["clips"]):
        n += 1
    new = {k: v for k, v in clip.items() if k not in ("posts", "file", "cover", "made_at")}
    new.update(id=f"{cid}-{n}", status="queued", error=None, asked=True)   # its version carries on: no second listen, no auto-post
    job["clips"].insert(job["clips"].index(clip) + 1, new)
    save(job)
    try:
        request_render(jid, new["id"], changes)
    except Exception:
        job["clips"].remove(new)
        save(job)
        raise
    return new["id"]


def restyle():
    """A style was changed, deleted or made the default: videos and recordings still being worked on make their
    clips that haven't been made yet with it as it is now (the clip's own template, else the streamer's or the
    default). Clips already made keep their look."""
    for j in list_jobs():
        if j.get("status") not in ("queued", "running", "live"):
            continue
        job = _jobs.get(j["id"])
        if not job:
            continue
        o = job.get("options") or {}
        c = creators.get(job["creator"]) if job.get("creator") else None
        changed = False
        if o.get("look") and not o.get("auto_style"):     # an Auto video keeps the look the AI picked
            tid, look = templates.pick(o.get("template") if templates.get(o.get("template")) else None, c)
            if look != o["look"]:
                o.update(template=tid, look=look, layout=look["layout"])
                changed = True
        for clip in job.get("clips") or []:
            if clip.get("status") != "queued" or not clip.get("look"):
                continue
            tid, look = templates.pick(clip.get("template") if templates.get(clip.get("template")) else None, c)
            if look != clip["look"]:
                clip.update(template=tid, look=look, layout=look["layout"])
                changed = True
        if changed:
            save(job)


def request_render(jid, cid, changes: dict):
    job = _jobs[jid]
    clip = next(c for c in job["clips"] if c["id"] == cid)
    new = dict(clip)
    if "captions" in changes:
        new.update(clean_options({"captions": changes["captions"]}))
    for k in ("start", "end"):
        if k in changes:
            try:
                new[k] = round(float(changes[k]), 2)
            except OverflowError:
                raise ValueError("Those times aren't valid.")
    if "src_offset" in clip:  # live clip: can only move inside the saved piece of stream
        new["start"] = max(new["start"], clip["src_offset"])
        new["end"] = min(new["end"], clip["src_end"])
    if not (math.isfinite(new["start"]) and math.isfinite(new["end"])) or new["start"] < 0:
        raise ValueError("Those times aren't valid.")
    if "src_offset" in clip and new["end"] - new["start"] < 3 and "start" not in changes and "end" not in changes:
        raise ValueError("This moment was not in the saved part of the stream, so it can't be made again.")
    if not 3 <= new["end"] - new["start"] <= 10800:
        raise ValueError("A clip can be 3 seconds to 3 hours long.")
    for k in ("hook", "title", "description", "style", "layout"):
        if k in changes:
            new[k] = str(changes[k])[:{"hook": 60, "title": 100, "description": 2000}.get(k, 20)]
    if changes.get("template"):                      # made again with another template
        t = templates.get(str(changes["template"])[:12])
        if not t:
            raise ValueError("That style isn't there any more. Pick another one.")
        new.update(template=t["id"], look=templates.clean_look(t["look"]), layout=t["look"]["layout"])
    elif "style" in changes or "layout" in changes:  # the old caption style and layout choices
        new.pop("look", None)
        new["template"] = ""
    if "hashtags" in changes:
        new["hashtags"] = _tags(changes["hashtags"])
    if new.get("style") not in render.STYLES:
        new["style"] = DEFAULTS["style"]
    if new.get("layout") not in render.LAYOUTS:
        new["layout"] = DEFAULTS["layout"]
    new.pop("draft", None)
    old_start, old_end = clip["start"], clip["end"]
    clip.update(new, status="queued")
    clip.pop("draft", None)
    if clip.get("studio") and (old_start != clip["start"] or old_end != clip["end"]):
        from . import clipstudio                   # the Studio's work kept: everything moved for the new start
        clip["studio"] = clipstudio.shift(clip, clip["start"] - old_start, clip["end"] - clip["start"])
    st = clip.get("studio") or {}
    if "hook" in changes and st.get("over"):       # the big text changed here: the Studio's heading says it too
        st["hook"] = {**(st.get("hook") or {}), "text": clip.get("hook") or ""}
    save(job)
    _q.put(("clip", jid, cid))


def clean_hashtags(v) -> list:
    """Hashtags typed by a person ("#funny gaming") or sent by the page as a list: plain words, at most 8."""
    if isinstance(v, str):
        v = v.split()
    if not isinstance(v, list):
        raise ValueError("Hashtags must be words separated by spaces.")
    tags = [re.sub(r"\W", "", str(h))[:30] for h in v[:50] if isinstance(h, (str, int))]
    return [t for t in tags if t][:8]


def save_post_text(job, clip, changes: dict):
    """Change a clip's title, description and hashtags without making the clip again. Posting reads them
    from the clip when it uploads, so the next post (or one still waiting in the queue) uses the new text."""
    text = {k: str(changes[k] or "")[:{"title": 100, "description": 2000}[k]] for k in ("title", "description") if k in changes}
    if "hashtags" in changes:
        text["hashtags"] = clean_hashtags(changes["hashtags"])
    if clip.get("hashtags_in_description") and not clip.get("fixed_description") and text:
        # This clip's description ends with its hashtags, and posting does not add them again. So the
        # description is put back together from the Hashtags box: the words, then one line of tags.
        desc = hashtags._TAG_IN_TEXT.sub("", text.get("description", clip.get("description") or "")).strip()
        line = " ".join("#" + t for t in text.get("hashtags", clip.get("hashtags") or []))
        text["description"] = ((desc + "\n\n" + line).strip() if desc else line)[:2000]
    with _lock:
        clip.update(text)
    save(job)
    side = Path(job["dir"]) / "clips" / f"{clip['id']}.json"   # the copy that sits next to the video file
    try:
        if side.is_file():
            side.write_text(json.dumps({**json.loads(side.read_text(encoding="utf-8")), **text}, indent=1), encoding="utf-8")
    except (OSError, ValueError):
        pass


def spoken_in(job, clip) -> str:
    """What is said during a clip, from the video's transcript."""
    try:
        words = json.loads((Path(job["dir"]) / "words.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return " ".join(str(w.get("w", "")) for w in words
                    if isinstance(w, dict) and clip["start"] - 0.5 <= _f(w.get("s")) <= clip["end"] + 0.5)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return -1.0


# Seconds of sound the AI hears before and after a decided clip, to find where it really starts and ends. More after:
# what a moment builds up to (the lift, the reveal, the punchline) often comes just after where it was first cut.
HEAR_BEFORE, HEAR_AFTER = 8, 20


def _clip_sound(src: Path, a: float, b: float) -> tuple:
    """This stretch of a file's sound: small and compressed for the AI, and as 16 kHz samples to find quiet moments."""
    import tempfile
    a, b = max(0.0, float(a)), float(b)
    if b <= a:
        raise ValueError(f"Invalid clip audio range: start ({a:.2f}s) must be before end ({b:.2f}s).")
    with tempfile.TemporaryDirectory(prefix="pc-listen-") as tmp:
        wav, small = Path(tmp) / "a.wav", Path(tmp) / "a.ogg"
        media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.2f}", "-t", f"{b - a:.2f}", "-i", str(src), "-vn",
                   "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])
        pcm = media.load_audio(wav)
        try:
            media.run(["ffmpeg", "-y", "-v", "error", "-i", str(wav), "-c:a", "libopus", "-b:a", "24k", "-application", "voip", str(small)])
            return (small.read_bytes(), "audio/ogg"), pcm
        except Exception:  # noqa: BLE001 - no Opus in this ffmpeg: the plain sound, larger but the same to the AI
            return (wav.read_bytes(), "audio/wav"), pcm


def shows(job, clip) -> tuple:
    """(captions, heading): what this clip's style draws on it. Only these are asked of the AI, so a style without
    captions or without a heading costs nothing for them."""
    look = clip.get("look") if isinstance(clip.get("look"), dict) else (job.get("options") or {}).get("look")
    if not isinstance(look, dict):
        return True, True
    return (look.get("cap") or {}).get("show", True) is not False, (look.get("hook") or {}).get("show", True) is not False


def _listen(job, clip, src: Path, off: float, words: list):
    """A decided clip, heard by the AI once: it moves the start and end onto sentence boundaries and writes the
    captions from the sound. Sets clip["heard"] (its words on the video's clock) and the new start and end."""
    lo = clip.get("src_offset", 0.0) if clip.get("src") else 0.0
    hi = clip.get("src_end") or job.get("duration") or clip["end"]
    a, b = max(lo, clip["start"] - HEAR_BEFORE), min(hi, clip["end"] + HEAR_AFTER)
    if b - a < 3 or b - a > 240:
        return
    sound, pcm = _clip_sound(src, a - off, b - off)
    o = job.get("options") or {}
    caps, head = shows(job, clip)
    caps = caps and clip.get("captions", True)      # captions turned off for this clip: no words asked for
    # The words' timing comes from the local model run on this very sound, so it matches the video exactly: the
    # recording's transcript can sit seconds away from the video when its clocks have slipped.
    try:
        local = transcribe.transcribe(pcm, lang=_speech(job))
    except Exception:  # noqa: BLE001 - the transcript the clip was found with
        local = [dict(w, s=w["s"] - a, e=w["e"] - a) for w in words if a <= w["s"] <= b]
    got = brain.listen(sound, pcm, b - a, clip["start"] - a, clip["end"] - a, int(o.get("min_len", 15)), int(o.get("max_len", 60)),
                       local, near=bool(clip.get("asked")), title=job.get("title") or "", why=clip.get("reason") or "",
                       hook=clip.get("hook") or "", retime=(lambda lang: brain.word_times(sound, lang)) if caps else None,
                       spoken=job.get("lang") or "", heading=head)
    if caps:
        try:                             # the last pass: misheard words fixed from what is being talked about
            talk = " ".join(w["w"] for w in words if clip["start"] - 150 <= w["s"] < clip["start"])
            got["words"] = brain.fix_heard(got["words"], talk, job.get("title") or "")
        except Exception:  # noqa: BLE001 - the words as heard
            pass
    if got.get("hook") and head and not o.get("hook_text"):   # a heading written for the final cut (never over the person's own)
        clip.update(hook=got["hook"], first_hook=clip.get("hook") or "")
    clip.update(start=round(a + got["start"], 2), end=round(a + got["end"], 2),
                heard={"a": round(a + got["start"], 2), "b": round(a + got["end"], 2), "lang": got["lang"],
                       "words": [dict(w, s=round(w["s"] + a, 2), e=round(w["e"] + a, 2)) for w in got["words"]],
                **({} if caps else {"raw": True})})     # not proofread: done if the captions are turned on later


def can_listen() -> bool:
    """May a decided clip be heard by the AI (studio/brain.listen)? That sends the clip's sound, which only Gemini
    takes, so with any other provider the clip is made with the local speech-to-text words, as they are."""
    try:
        return config.LISTEN and ai.ready() and ai.provider() == "gemini"
    except Exception:  # noqa: BLE001
        return False


def _speech(job) -> str:
    """The language spoken in a video, for the local speech-to-text model: what YouTube says was spoken when its model
    is here, else the language chosen for the video (English unless another was chosen)."""
    said = str(job.get("lang") or "").lower().split("-")[0]
    if fetch_model.known(said) and (said == fetch_model.DEFAULT or fetch_model.ready(said)):
        return said
    lang = str((job.get("options") or {}).get("lang") or "").lower()
    return lang if fetch_model.known(lang) else fetch_model.DEFAULT


def _cam_box(job, who, src):
    """Where the streamer's cam is in this video: the streamer's own (found once, or set by hand), else found in this
    video and kept on it (and on the streamer). None when there's no separate cam to cut out."""
    from . import facecam
    if who and who.get("cam"):
        return who["cam"]
    if "cam_src" in job:
        return job["cam_src"]
    try:
        box = facecam.find([src], 12)
    except Exception:  # noqa: BLE001 - no cam: the clip is made with the style's other parts
        box = None
    job["cam_src"] = box
    if who and box:
        creators.update(who["id"], {"cam": box, "cam_auto": True})
        creators.log(who["id"], "Found the streamer's camera in the stream")
    save(job)
    return box


def sources_of(creator_id, limit=8) -> list:
    """Files of this streamer's newest videos and recordings, to look for their cam in."""
    out = []
    for j in list_jobs():
        if j.get("creator") != creator_id:
            continue
        cands = [j.get("source_path")] + [c.get("src") for c in reversed(j.get("clips") or [])]
        buf = Path(j["dir"]) / "buffer"
        if buf.is_dir():
            cands += [str(p) for p in sorted(buf.glob("*.ts"))[-limit:]]
        out += [p for p in cands if p and Path(p).is_file() and p not in out]
        if len(out) >= limit:
            break
    return out[:limit]


TRIM_ROOM = float(config.env("CLIPVAULT_STUDIO_TRIM_ROOM", "10"))   # seconds drawn either side of a clip: a re-trim inside them is a quick cut


def _draw_key(job, clip) -> str:
    """Everything a clip's drawing depends on besides its start and end: when this is unchanged, a re-trim inside
    its wider drawing needs nothing drawn again."""
    o = job.get("options") or {}
    who = creators.get(job["creator"]) if job.get("creator") else None
    extras = creators.clip_extras(who, job.get("campaign")) if (who or job.get("campaign")) else None
    tl = ((who or {}).get("cap_lang") if job.get("kind") == "live" else o.get("cap_lang")) or ""
    return json.dumps([clip.get(k) for k in ("look", "style", "layout", "template", "hook", "captions", "highlight_words")]
                      + [tl, extras], sort_keys=True, default=str)


def can_cut(job, clip) -> bool:
    """A re-trim that needs nothing drawn again: only the start or end moved, inside the clip's wider drawing."""
    full = clip.get("full") or {}
    return bool(full and clip.get("version") and full.get("key") == _draw_key(job, clip)
                and (Path(job["dir"]) / "clips" / full["file"]).is_file()
                and full["a"] - 0.05 <= clip["start"] < clip["end"] <= full["b"] + 0.05)


def _cut_from_full(job, clip):
    d = Path(job["dir"]) / "clips"
    full = clip["full"]
    meta = {"title": clip.get("title") or "", "description": clip.get("description") or "", "comment": clip.get("description") or ""}
    out = render.cut_clip(d / full["file"], d, clip["id"], clip["start"] - full["at"], clip["end"] - full["at"], meta)
    clip.update(out, status="done", version=clip.get("version", 0) + 1, error=None)
    post = {k: clip[k] for k in ("title", "description", "hashtags", "hook", "start", "end", "score")}
    (d / f"{clip['id']}.json").write_text(json.dumps(post, indent=1), encoding="utf-8")


def render_one(job, clip, words):
    """Make the clip; then, when it was edited in the Studio, put that work back on it."""
    try:
        _render_one(job, clip, words)
    finally:
        clip.pop("hook_y", None)
        clip.pop("cap_y", None)
    if clip.get("status") == "done":
        from . import clipstudio
        try:
            if clipstudio.has_work(clip):
                _studio_layer(job, clip)
                clipstudio.apply(job, clip, fresh=True)
            else:
                clipstudio.base(job, clip).unlink(missing_ok=True)
        except Exception as e:  # noqa: BLE001 - the clip itself is made; the Studio's work can be saved again
            traceback.print_exc()
            clip["studio_error"] = safe.friendly(e, 300)
        save(job)


# ---------------------------------------------------------------- the Studio (studio/clipstudio.py)
_layering, _layer_lock = set(), threading.Lock()
_LAYER_SLOTS = threading.BoundedSemaphore(2)


def _clip_of(jid, cid):
    job = _jobs.get(jid)
    return job, next((c for c in (job or {}).get("clips", []) if c["id"] == cid), None)


def layer_key(clip):
    """What the Studio's raw layer depends on: the clip's moment and its picture (not its captions or heading)."""
    look = clip.get("look") if isinstance(clip.get("look"), dict) else {}
    pic = {k: look.get(k) for k in ("layout", "cam", "cam_src", "cam_style", "game_src", "video")}
    return [round(clip["start"], 2), round(clip["end"], 2), clip.get("template"), json.dumps(pic, sort_keys=True), "L2"]


def layers_ready(job, clip) -> bool:
    lay = clip.get("layers") or {}
    return bool(lay.get("file")) and lay.get("key") == layer_key(clip) and (Path(job["dir"]) / "clips" / lay["file"]).is_file()


def _drawn_words(job, clip) -> list:
    """The caption words on a made clip, on the video's clock: translated, heard or tidied where they were kept."""
    a, b = clip["start"], clip["end"]
    inside = lambda ws: [w for w in ws if a - 0.3 <= w["s"] < b]                                  # noqa: E731
    span = [round(a, 2), round(b, 2), "en2"]
    tf = clip.get("trans_for") or []
    if clip.get("trans_words") and tf[:2] == span[:2]:
        return inside(clip["trans_words"])
    heard = clip.get("heard")
    if heard and heard["a"] - 0.5 <= a and b <= heard["b"] + 0.5:
        return inside(heard["words"])
    if clip.get("fixed_words") and clip.get("fixed_for") == span:
        return inside(clip["fixed_words"])
    f = Path(job["dir"]) / "words.json"
    return inside(json.loads(f.read_text(encoding="utf-8"))) if f.is_file() else []


def _draw_layer(job, clip, progress=lambda p: None):
    """The clip's plain picture (no captions, heading or campaign extras), kept as <id>-raw.mp4 for the Studio to
    draw over, with the words and the places the captions and heading go."""
    d = Path(job["dir"]) / "clips"
    off = clip.get("src_offset", 0.0)
    src = Path(clip["src"]) if clip.get("src") else Path(job.get("source_path") or "")
    if not src.is_file():
        raise RuntimeError("The original video is no longer kept, so this clip's captions and heading can't be edited.")
    lk = templates.clean_look(clip["look"]) if isinstance(clip.get("look"), dict) else \
        templates.legacy(clip.get("style") if clip.get("style") in render.STYLES else "bounce", clip.get("layout") if clip.get("layout") in render.LAYOUTS else "blur")
    plain = {**lk, "cap": {**lk["cap"], "show": False}, "hook": {**lk["hook"], "show": False}, "frame": None}
    a, b = max(0.0, clip["start"] - off), clip["end"] - off
    local = dict(clip, start=a, end=b, hook="", look=plain, title="", description="")
    who = creators.get(job["creator"]) if job.get("creator") else None
    extras = {}
    if lk.get("cam"):
        box = lk.get("cam_src") or _cam_box(job, who, src)
        if box:
            extras["cam"] = box
    info = media.probe(src)
    progress(0.15)
    name = f"{clip['id']}-rawdraw"
    out = render.render_clip(src, d, name, local, [], info["width"], info["height"], extras)
    raw_f = d / f"{clip['id']}-raw.mp4"
    (d / out["file"]).replace(raw_f)
    for x in (".jpg", ".ass"):
        (d / f"{name}{x}").unlink(missing_ok=True)
    ws = _drawn_words(job, clip)
    text = " ".join(w["w"] for w in ws)
    script = render.script_of(text) if text and hasattr(render, "script_of") else ""
    tf = clip.get("trans_for") or []
    if tf[-1:] in (["ur"], ["hi"]):
        script = tf[-1]
    else:
        ws = roman.words(ws)
        script = "" if script in ("hi", "ur") else script
    s0 = clip["start"]
    clip["layers"] = {"file": raw_f.name, "key": layer_key(clip), "hook_y": out.get("hook_y"), "cap_y": out.get("cap_y"), "script": script,
                      "words": [{"w": w["w"], "s": round(max(0.0, w["s"] - s0), 3), "e": round(w["e"] - s0, 3)} for w in ws]}


def request_layers(jid, cid) -> str:
    """The Studio's layers for a clip: "ready", "making" (in the background), or "no" (nothing to make them from)."""
    job, clip = _clip_of(jid, cid)
    if not clip or clip.get("status") != "done":
        return "no"
    if layers_ready(job, clip):
        return "ready"
    if not (clip.get("src") and Path(clip["src"]).is_file()) and not (job.get("source_path") and Path(job["source_path"]).is_file()):
        return "no"
    key = (jid, cid)
    with _layer_lock:
        if key in _layering:
            return "making"
        _layering.add(key)
    clip["layer_prog"] = {"p": 0.02, "step": "Drawing the video"}

    def work():
        try:
            with _LAYER_SLOTS, ctx.as_user(job["user"]):
                _draw_layer(job, clip, lambda p: clip.__setitem__("layer_prog", {"p": p, "step": "Drawing the video"}))
        except Exception:  # noqa: BLE001 - the Studio shows the clip as it is
            traceback.print_exc()
        finally:
            clip.pop("layer_prog", None)
            with _layer_lock:
                _layering.discard(key)
            save(job)
    threading.Thread(target=work, daemon=True, name=f"layers-{cid}").start()
    return "making"


def layer_prog(jid, cid) -> dict:
    _job, clip = _clip_of(jid, cid)
    return dict((clip or {}).get("layer_prog") or {"p": 0.02, "step": ""})


def campaign_extras(job) -> dict:
    if not job:
        return {}
    try:
        who = creators.get(job["creator"]) if job.get("creator") else None
        return creators.clip_extras(who, job.get("campaign")) if (who or job.get("campaign")) else {}
    except Exception:  # noqa: BLE001 - no campaign things
        return {}


def layers_info(jid, cid) -> dict:
    """What the Studio draws its caption and heading layers from: the words, and where they and the heading go."""
    job, clip = _clip_of(jid, cid)
    lay = (clip or {}).get("layers") or {}
    ex = campaign_extras(job)
    lg = ex.get("logo") if ex.get("logo") and Path(ex["logo"].get("path", "")).is_file() else None
    camp = {**({"logo": {"pos": lg.get("pos"), "size": lg.get("size"), "box": lg.get("box"), "ext": Path(lg["path"]).suffix.lower()}} if lg else {}),
            **({"note": ex["note"], "note_box": ex.get("note_box")} if ex.get("note") else {})}
    return {"file": lay.get("file"), "hook_y": lay.get("hook_y"), "cap_y": lay.get("cap_y"), "words": lay.get("words") or [],
            "words_made": lay.get("words") or [], "hook_edit": {}, "campaign": camp}


def studio_look(clip, lay) -> bool:
    """The captions' and heading's look as set in the Studio, kept on the clip. True when it changed."""
    lk = templates.clean_look(clip.get("look")) if isinstance(clip.get("look"), dict) else None
    if not lk or not isinstance(lay, dict) or not any(k in lay for k in ("cap", "hook_style", "frame", "game_src")):
        return False
    new_look = templates.clean_look({**lk, "cap": {**lk["cap"], **(lay.get("cap") or {})}, "hook": {**lk["hook"], **(lay.get("hook_style") or {})},
                                     **({"frame": lay["frame"]} if "frame" in lay else {}),
                                     **({"game_src": lay["game_src"]} if "game_src" in lay else {})})
    if new_look == lk:
        return False
    clip["look"] = new_look
    return True


def _studio_layer(job, clip):
    """The plain picture, made first when the Studio draws over it and it isn't there (or is old)."""
    if (clip.get("studio") or {}).get("over") and not layers_ready(job, clip):
        _draw_layer(job, clip)


def studio_export(jid, cid, settings):
    """The Studio's settings kept on the clip and drawn onto it."""
    job, clip = _clip_of(jid, cid)
    if not clip:
        raise ValueError("That clip isn't there any more.")
    from . import clipstudio
    st = dict(clip.get("studio") or {})
    for k in clipstudio.SETTINGS:
        st.pop(k, None)
    st.update(clipstudio.clean(settings, clip))
    clip["studio"] = st
    clip["status"] = "rendering"
    clip.pop("studio_error", None)
    save(job)

    def work():
        with ctx.as_user(job["user"]):
            try:
                with _LAYER_SLOTS:
                    _studio_layer(job, clip)
                    clipstudio.apply(job, clip)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                clip["studio_error"] = safe.friendly(e, 300)
            clip.update(status="done", version=clip.get("version", 0) + 1)
            save(job)
    threading.Thread(target=work, daemon=True, name=f"studio-{cid}").start()
    return job


def _render_one(job, clip, words):
    d = Path(job["dir"])
    clip["status"] = "rendering"
    save(job)
    if can_cut(job, clip):               # just a new start or end inside what was drawn: cut, nothing drawn again
        try:
            _cut_from_full(job, clip)
            save(job)
            return
        except Exception:  # noqa: BLE001 - drawn again the usual way
            traceback.print_exc()
            clip["status"] = "rendering"
    try:
        if not clip.get("src") and not job.get("source_path"):
            _piece_again(job, clip)
        off = clip.get("src_offset", 0.0)
        src = Path(clip["src"]) if clip.get("src") else Path(job["source_path"])
        if not src.is_file():
            raise RuntimeError("The original video is no longer kept, so this clip can't be made again. Add the video again to get new clips from it.")
        if not clip.get("src") and job.get("duration"):
            new_end = min(clip["end"], job["duration"])
            if new_end <= clip["start"]:
                raise RuntimeError(f"Invalid clip timestamps: start ({clip['start']:.2f}s) must be before end ({new_end:.2f}s).")
            clip["end"] = new_end
        if clip["end"] <= clip["start"]:
            raise RuntimeError(f"Invalid clip timestamps: start ({clip['start']:.2f}s) must be before end ({clip['end']:.2f}s).")
        if not clip.get("heard") and not clip.get("version") and not clip.get("listen_error") and can_listen():
            try:                         # the first time only: a clip someone has re-trimmed keeps their cut
                usage.set_context(job.get("creator"), job.get("title") or "")
                _listen(job, clip, src, off, words)
            except brain.NoSpeech as e:
                if not clip.get("asked"):        # a break screen or music: left out (a clip someone asked for is still made)
                    clip.update(status="dropped", error=None)
                    if clip.get("src"):
                        Path(clip["src"]).unlink(missing_ok=True)
                    if job.get("creator"):
                        creators.log(job["creator"], "A clip was left out: nobody talks in it")
                    save(job)
                    return
                clip["listen_error"] = safe.friendly(e, 200)
            except Exception as e:  # noqa: BLE001 - the clip is still made, with the local transcript
                clip["listen_error"] = safe.friendly(e, 200)
        if not clip.get("version") and not (job.get("options") or {}).get("hook_text") and render.split_hook(clip.get("hook") or "")[1]:
            # emoji on about one clip in three of a video or recording; the clips with the best scores keep theirs
            others = [c for c in job["clips"] if c is not clip and c.get("status") != "dropped"]
            allowed = max(1, -(-(len(others) + 1) // 3))
            ahead = [c for c in others if render.split_hook(c.get("hook") or "")[1] and c.get("score", 0) >= clip.get("score", 0)]
            if len(ahead) >= allowed:
                clip["hook"] = render.split_hook(clip["hook"])[0]
        heard = clip.get("heard")
        caps = shows(job, clip)[0] and clip.get("captions", True)     # the style shows captions, and they are not turned off
        local_start, local_end = max(0.0, clip["start"] - off), clip["end"] - off
        if local_end <= local_start:
            raise RuntimeError(f"Invalid clip timestamps: start ({clip['start']:.2f}s) must be before end ({clip['end']:.2f}s).")
        local = dict(clip, start=local_start, end=local_end, hook=roman.to_roman(clip.get("hook") or ""))
        span = [round(clip["start"], 2), round(clip["end"], 2), "en2"]      # "en2": captions made always-English
        if not caps:                           # a style without captions: no words, and no AI call for them
            raw = []
        elif heard and heard["a"] - 0.5 <= clip["start"] and clip["end"] <= heard["b"] + 0.5:
            raw = [w for w in heard["words"] if clip["start"] - 0.3 <= w["s"] < clip["end"]]   # what the AI heard
            if heard.get("raw") and raw:       # heard while the captions were off: proofread now, once
                try:
                    usage.set_context(job.get("creator"), job.get("title") or "")
                    talk = " ".join(w["w"] for w in words if clip["start"] - 150 <= w["s"] < clip["start"])
                    fixed = brain.fix_heard(raw, talk, job.get("title") or "")
                    keep = [w for w in heard["words"] if not (clip["start"] - 0.3 <= w["s"] < clip["end"])]
                    heard.update(words=sorted(keep + fixed, key=lambda w: w["s"]))
                    heard.pop("raw", None)
                    raw = fixed
                except Exception:  # noqa: BLE001 - the words as heard
                    pass
        elif clip.get("fixed_for") == span and clip.get("fixed_words") and not any(
                roman.needs_roman(w.get("w", "")) for w in clip["fixed_words"]):
            raw = clip["fixed_words"]          # already tidied for this exact span: no second AI call
        else:                                  # the AI couldn't listen, or the clip was moved past what it heard
            raw = [w for w in words if clip["start"] - 1 <= w["s"] <= clip["end"] + 1]
            try:
                usage.set_context(job.get("creator"), job.get("title") or "")
                raw = brain.english_captions(raw, job.get("lang") or "", job.get("title") or "",
                                             youtube_english=lambda: _english_part(job, clip))
                try:                       # then read as one passage and proofread, each word on its own moment
                    talk = " ".join(w["w"] for w in words if clip["start"] - 150 <= w["s"] < clip["start"])
                    raw = brain.fix_heard(raw, talk, job.get("title") or "")
                except Exception:  # noqa: BLE001 - the tidied words
                    pass
                clip.update(fixed_words=raw, fixed_for=span)
            except Exception:  # noqa: BLE001 - captions still render with the words as heard
                pass
        # the language picked for the captions (a recording: the streamer's, as it is now): translated by meaning,
        # each line on the moment its original line is said. Done once per span and language.
        who0 = creators.get(job["creator"]) if job.get("creator") else None
        tl = ((who0 or {}).get("cap_lang") if job.get("kind") == "live" else (job.get("options") or {}).get("cap_lang")) or ""
        spoken = ((heard or {}).get("lang") or job.get("lang") or "").split("-")[0]
        # Hindi or Urdu speech already comes out in Roman letters (Hinglish): nothing to do for Hinglish, and the
        # words are written again in their own script for Urdu or Hindi
        if tl and raw and not (tl == "rom" and spoken in ("hi", "ur")) and (spoken != tl or tl in ("hi", "ur")):
            tkey = span + [tl]
            if clip.get("trans_for") == tkey and clip.get("trans_words"):
                raw = clip["trans_words"]
            else:
                try:                              # the heading goes with them, into the same language
                    usage.set_context(job.get("creator"), job.get("title") or "")
                    own = bool((job.get("options") or {}).get("hook_text"))      # the person's own big text is never rewritten
                    todo = clip.get("hook") if clip.get("hook_lang") != tl and not own else ""
                    raw, hk = brain.translate_captions(raw, tl, job.get("title") or "", todo or "")
                    clip.update(trans_words=raw, trans_for=tkey)
                    if todo and hk and hk != todo:
                        clip.update(hook=hk[:80], hook_lang=tl)
                except Exception:  # noqa: BLE001 - the captions in the language spoken
                    pass
            # the heading follows the captions' language (once: a heading typed by hand afterwards is left as typed)
            if (clip.get("trans_for") == tkey and clip.get("hook") and clip.get("hook_lang") != tl
                    and not (job.get("options") or {}).get("hook_text")):
                try:
                    usage.set_context(job.get("creator"), job.get("title") or "")
                    clip.update(hook=brain.translate_heading(clip["hook"], tl, job.get("title") or "")[:80], hook_lang=tl)
                except Exception:  # noqa: BLE001
                    pass
        # the last word on it: whatever was said, nothing is drawn in Hindi or Urdu script
        # (Urdu or Hindi asked for in their own script: drawn in it; any other language: never Hindi or Urdu script)
        script = tl if tl in ("hi", "ur") and raw and clip.get("trans_for") == span + [tl] else ""
        local.update(script=script, cap_lang=tl)
        # a heading written in Urdu or Hindi letters is drawn in them; any other is kept to Latin letters as before
        local["hook"] = (clip.get("hook") or "") if script else roman.to_roman(clip.get("hook") or "")
        near = [dict(w, s=w["s"] - off, e=w["e"] - off) for w in (raw if script or not raw else roman.words(raw))]
        who = creators.get(job["creator"]) if job.get("creator") else None
        if who or job.get("campaign"):   # its campaign's hashtags first, the campaign's logo and small text on the video
            clip["hashtags"] = creators.with_tags(who, clip.get("hashtags"), job.get("campaign"))
        extras = creators.clip_extras(who, job.get("campaign")) if (who or job.get("campaign")) else None
        if isinstance(clip.get("look"), dict) and clip["look"].get("cam"):       # a style with the streamer's cam
            box = clip["look"].get("cam_src") or _cam_box(job, who, src)          # drawn on the style, else found
            if box:
                extras = {**(extras or {}), "cam": box}
        need, got_h = int((job.get("options") or {}).get("quality") or 1080), int(job.get("height") or 0)
        clip["soft"] = bool(got_h and need > 1080 and got_h < need / 2)     # e.g. a 720p video with a zoomed-in cam
        # Drawn with some seconds either side (where its captions are known), then the clip cut out of that: a later
        # re-trim inside those seconds is only a cut (can_cut). Translated captions are known for the clip only.
        lo = clip.get("src_offset", 0.0) if clip.get("src") else 0.0
        hi = clip.get("src_end") or job.get("duration") or clip["end"]
        fa, fb, wide = clip["start"], clip["end"], list(near)
        moving = templates.hook_moves(clip.get("look")) and ((clip.get("look") or {}).get("hook") or {}).get("show", True)
        if moving:                         # a heading that moves in plays from the clip's own start: drawn for the clip only
            pass
        elif TRIM_ROOM > 0 and not caps:
            fa, fb = max(lo, clip["start"] - TRIM_ROOM), min(hi, clip["end"] + TRIM_ROOM)
        elif TRIM_ROOM > 0 and not script and raw and heard and not clip.get("trans_for") == span + [tl] and (
                heard["a"] - 0.5 <= clip["start"] and clip["end"] <= heard["b"] + 0.5):
            fa = max(lo, clip["start"] - TRIM_ROOM, heard["a"])
            fb = min(hi, clip["end"] + TRIM_ROOM, heard["b"])
            more = [w for w in heard["words"] if fa - 0.3 <= w["s"] < fb and not (clip["start"] - 0.3 <= w["s"] < clip["end"])]
            wide = sorted(near + [dict(w, s=w["s"] - off, e=w["e"] - off) for w in roman.words(more)], key=lambda w: w["s"])
        fa, fb = round(min(fa, clip["start"]), 2), round(max(fb, clip["end"]), 2)
        if fb - fa > clip["end"] - clip["start"] + 0.5:
            fname = f"{clip['id']}-full"
            got = render.render_clip(src, d / "clips", fname, dict(local, start=max(0.0, fa - off), end=fb - off), wide,
                                     job["width"], job["height"], extras=extras)
            (d / "clips" / f"{fname}.jpg").unlink(missing_ok=True)
            clip["full"] = {"file": got["file"], "a": fa, "b": fb, "at": fa,
                            "key": _draw_key(job, clip)}
            out = render.cut_clip(d / "clips" / got["file"], d / "clips", clip["id"], clip["start"] - clip["full"]["at"],
                                  clip["end"] - clip["full"]["at"], {"title": clip.get("title") or "", "description": clip.get("description") or ""})
            out["layout"] = got.get("layout")
        else:
            out = render.render_clip(src, d / "clips", clip["id"], local, near, job["width"], job["height"], extras=extras)
            if clip.get("full"):           # an older wider drawing no longer matches: gone
                (d / "clips" / clip.pop("full")["file"]).unlink(missing_ok=True)
        clip.update(out, status="done", version=clip.get("version", 0) + 1, error=None)
        post = {k: clip[k] for k in ("title", "description", "hashtags", "hook", "start", "end", "score")}
        (d / "clips" / f"{clip['id']}.json").write_text(json.dumps(post, indent=1), encoding="utf-8")
        if clip["version"] == 1:
            clip.setdefault("made_at", time.time())
            creators.log(job["creator"], f"Clip ready (score {clip['score']}): {clip['title'] or clip['hook']}")
            save(job)
            for fn in on_clip_ready:
                try:
                    fn(job, clip)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
    except Exception as e:  # noqa: BLE001
        clip.update(status="error", error=safe.friendly(e, 400))
        creators.log(job["creator"], f"Clip failed: {safe.friendly(e, 200)}")
    save(job)


CLIP_MINUTES = float(config.env("CLIPVAULT_STUDIO_CLIP_MINUTES", "15"))     # the longest one clip may take to make


def _wait_for_clips(job, futures, began, workers):
    """Wait for a video's clips, but not for ever. A clip that hangs (a download that stalls, an encoder that
    freezes) used to keep the whole video "in progress", and no other clip could be re-made. Now it is marked as
    failed after CLIP_MINUTES and the video finishes with the clips that did work."""
    left, given_up = list(futures), 0
    late = "This clip took too long and was stopped. Open it and press Save and re-make to try again."
    while left:
        still = []
        for f, clip in left:
            if f.done():
                f.result()
                continue
            t = began.get(clip["id"])
            if (t and time.time() - t > CLIP_MINUTES * 60) or (not t and given_up >= workers):
                given_up += 1
                clip.update(status="error", error=late)
                creators.log(job["creator"], f"Clip stopped after {CLIP_MINUTES:g} minutes: {clip.get('title') or clip.get('hook') or clip['id']}")
                save(job)
                continue
            still.append((f, clip))
        left = still
        if left:
            time.sleep(1)


def _english_part(job, clip):
    """YouTube's English captions for just this clip, for a video in another language. Fetched once per video."""
    if (job.get("source") or {}).get("type") != "url":
        return None
    f = Path(job["dir"]) / "words_en.json"
    if f.is_file():
        en = json.loads(f.read_text(encoding="utf-8"))
    else:
        try:
            en = media.youtube_english_words(job["source"]["url"]) or []
        except Exception:  # noqa: BLE001 - YouTube often refuses its translations: the AI translates instead
            en = []
        f.write_text(json.dumps(en), encoding="utf-8")       # asked once per video, refused or not
    return [w for w in en if clip["start"] - 0.5 <= w["s"] <= clip["end"] + 0.5]


# ---------------------------------------------------------------- only the clips are kept
def _source_files(job) -> list:
    """The whole video (downloaded or uploaded) in this job's folder, if it is still there."""
    d = Path(job["dir"])
    found = {p for p in d.glob("source.*") if p.is_file()}
    for key in (job.get("source_path"), (job.get("source") or {}).get("path")):
        if key and Path(key).is_file() and Path(key).parent == d:
            found.add(Path(key))
    return [p for p in found if p.suffix.lower() not in (".json", ".txt")]


def tidies_sources() -> bool:
    """May ClipVault Studio tidy people's files by itself? Off unless CLIPVAULT_STUDIO_TIDY=1: then whole videos are deleted once their
    clips are made (each clip keeps its own stretch), clip stretches sharper than 1080p are made 1080p after a few
    days, and leftover stream pieces of finished recordings are deleted. Off, nothing is ever deleted or re-encoded."""
    return bool(getattr(config, "TIDY", False))


def slim(job, audio=None, force=False) -> int:
    """Delete a finished video's source, keeping what each clip needs: its own stretch of the video with a few
    seconds either side, so it can still be re-trimmed and re-made. Returns the bytes freed.

    A clip's stretch is cut without re-encoding, which lands on a keyframe a little before the asked time; where
    it really starts is found by matching its sound against the whole video's, as for long videos. If any clip's
    stretch cannot be made, the whole video is left alone. Only with CLIPVAULT_STUDIO_TIDY=1, or `force` (the person asked for
    it, or the time they set in Storage is up)."""
    if not (tidies_sources() or force) or job.get("kind") == "live":
        return 0
    if not job.get("clips") and time.time() - float(job.get("empty_since") or 0) < KEEP_EMPTY_DAYS * 86400:
        return 0                         # nothing was clipped: kept a while, in case they press "Clip anyway"
    if audio is None and job.get("status") in ("queued", "running", "live"):
        return 0                         # still being worked on (the pipeline itself calls with the audio, at its end)
    files = _source_files(job)
    if not files:
        return 0
    d = Path(job["dir"])
    src = Path(job["source_path"]) if job.get("source_path") and Path(job["source_path"]).is_file() else files[0]
    todo = [c for c in job.get("clips", []) if c.get("status") == "done" and not c.get("src")]
    if todo:
        if audio is None:
            wav = d / "slim.wav"
            try:
                media.extract_audio(src, wav)
                audio = media.load_audio(wav)
            finally:
                wav.unlink(missing_ok=True)
        made = []
        try:
            for clip in todo:
                want = max(0.0, clip["start"] - PAD)
                until = min(job.get("duration") or clip["end"] + PAD, clip["end"] + PAD)
                piece = d / "clips" / f"{clip['id']}.src{src.suffix.lower() or '.mp4'}"
                media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{want:.2f}", "-t", f"{until - want:.2f}", "-i", str(src),
                           "-c", "copy", "-avoid_negative_ts", "make_zero", str(piece)], timeout=900)
                wav = d / "clips" / f"{clip['id']}.slim.wav"
                try:
                    media.extract_audio(piece, wav)
                    part = media.load_audio(wav)
                finally:
                    wav.unlink(missing_ok=True)
                meta = media.probe(piece)
                if meta["duration"] < (clip["end"] - clip["start"]) * 0.9:
                    raise RuntimeError("the kept stretch came out too short")
                off = media.find_offset(audio, part, want)
                made.append((clip, piece, round(off, 2), round(off + meta["duration"], 2)))
        except Exception:
            for _c, piece, _a, _b in made:
                piece.unlink(missing_ok=True)
            raise
        for clip, piece, a, b in made:
            clip.update(src=str(piece), src_offset=a, src_end=b)
        save(job)
    freed = 0
    for f in files:
        try:
            freed += f.stat().st_size
            f.unlink()
        except OSError:
            pass
    for f in list(d.glob("*.part")) + list(d.glob("*.ytdl")):
        f.unlink(missing_ok=True)
    return freed


SHRINK_DAYS = 3


def shrink_stretches(job) -> int:
    """A finished video's clips keep their stretch of the source so they can be re-made. Fetched sharper than 1080p
    for a style that zooms in, after SHRINK_DAYS each is made 1080p (same moments, same timing), so high quality
    rarely stays on the disk for long. Bytes freed. Only with CLIPVAULT_STUDIO_TIDY=1."""
    if not tidies_sources():
        return 0
    freed = 0
    for c in job.get("clips") or []:
        src = Path(c.get("src") or "")
        if not src.is_file() or c.get("shrunk"):
            continue
        try:
            if media.probe(src)["height"] <= 1080:
                c["shrunk"] = True
                continue
            tmp = src.with_name(src.stem + ".1080" + src.suffix)
            media.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-map", "0", "-vf", "scale=-2:1080", "-c:v", "libx264",
                       "-preset", "veryfast", "-crf", "20", "-c:a", "copy", str(tmp)], timeout=1800)
            before = src.stat().st_size
            tmp.replace(src)
            freed += max(0, before - src.stat().st_size)
            c["shrunk"] = True
        except Exception:  # noqa: BLE001 - left as it is
            pass
    if freed:
        save(job)
    return freed


def housekeep() -> dict:
    """Free the space that finished work no longer needs, for every account: whole videos whose clips are made,
    and the stream pieces left behind by recordings that a restart interrupted. Clips are never touched."""
    from . import live
    out = {"videos": 0, "recordings": 0, "bytes": 0}
    if not tidies_sources():             # off unless CLIPVAULT_STUDIO_TIDY=1: nobody's files are touched
        return out
    for job in all_jobs():
        try:
            if job.get("status") in ("queued", "running", "live") or job["id"] in live.SESSIONS or job.get("recover") \
                    or job.get("resume") or job.get("remake"):
                continue
            if any(c.get("status") in ("queued", "rendering") for c in job.get("clips", [])):
                continue
            if job.get("kind") == "live":
                got = 0
                for f in (Path(job["dir"]) / "buffer").glob("*"):
                    try:
                        got += f.stat().st_size
                        f.unlink()
                    except OSError:
                        pass
                if got:
                    out["recordings"] += 1
                    out["bytes"] += got
            if time.time() - float(job.get("created") or 0) > SHRINK_DAYS * 86400:
                out["bytes"] += shrink_stretches(job)
            if job.get("kind") == "live":
                continue
            elif tidies_sources() and _source_files(job):
                token = ctx._uid.set(job["user"])
                try:
                    got = slim(job)
                finally:
                    ctx._uid.reset(token)
                if got:
                    out["videos"] += 1
                    out["bytes"] += got
        except Exception:  # noqa: BLE001 - one video that cannot be tidied is left as it is
            pass
    return out


# ---- Full videos deleted after a set time (Settings, Storage): off unless the owner picks one. The clips stay, each with
# its own stretch of the video and a few seconds either side, so they can still be re-trimmed.
KEEP_CHOICES = (0, 24, 72, 168)


def _keep_file() -> Path:
    return config.DATA_DIR / "keep.json"


def keep_hours() -> int:
    """How many hours a finished video is kept whole once its clips are made (0: for good)."""
    try:
        h = int(json.loads(_keep_file().read_text(encoding="utf-8")).get("hours") or 0)
        return h if h in KEEP_CHOICES else 0
    except (OSError, ValueError, AttributeError, TypeError):
        return 0


def set_keep_hours(hours) -> int:
    h = int(hours or 0)
    if h not in KEEP_CHOICES:
        raise ValueError("Pick one of the choices.")
    _keep_file().write_text(json.dumps({"hours": h}), encoding="utf-8")
    ctx.bump()
    return h


def gone_at(job):
    """When this video's full file is deleted (seconds), or None: only with a time set in Storage, for a finished
    video that is still here and has clips (a video with none is left for "Clip anyway")."""
    h = keep_hours()
    if not h or job.get("kind") == "live" or job.get("status") != "done" or not job.get("clips") or not _source_files(job):
        return None
    base = float(job.get("done_at") or (float(job.get("created") or 0) + float(job.get("took") or 0)))
    return base + h * 3600


def expire_videos() -> int:
    """Delete the full videos whose time is up (keeping each clip's stretch). Returns how many."""
    n = 0
    for j in all_jobs():
        job = _jobs.get(j["id"])
        g = gone_at(job) if job else None
        if g is None or g > time.time() or any(c.get("status") in ("queued", "rendering") for c in job.get("clips", [])):
            continue
        token = ctx._uid.set(job["user"])
        try:
            if slim(job, force=True):
                n += 1
        except Exception:  # noqa: BLE001 - tried again at the next pass
            traceback.print_exc()
        finally:
            ctx._uid.reset(token)
    return n


def _expire_loop():
    time.sleep(90)
    while True:
        try:
            expire_videos()
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        time.sleep(300)


def _housekeeping_loop():
    time.sleep(120)                      # after start-up has picked up interrupted work
    while True:
        try:
            got = housekeep()
            if got["bytes"]:
                print(f"[ClipVault Studio] housekeeping freed {got['bytes'] / 1e9:.1f} GB: {got['videos']} finished videos, "
                      f"{got['recordings']} old recordings", flush=True)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        time.sleep(6 * 3600)


LONG_VIDEO = 40 * 60   # above this, fetch only the pieces that become clips
KEEP_EMPTY_DAYS = 3    # a video with no clips keeps its source this long, for "Clip anyway"
PAD = 14               # seconds kept either side of a fetched piece, so clips can be re-trimmed


def _piece_again(job, clip):
    """Remaking a clip whose own piece of the video was never fetched (its first try failed) and whose whole video
    is not here: fetch the piece now, cut exactly at the asked time, so no sound matching is needed."""
    src = job.get("source") or {}
    if src.get("type") != "url" or not src.get("url"):
        raise RuntimeError("The original video is no longer here, so this clip can't be made again. Add the video again.")
    d = Path(job["dir"])
    want = max(0.0, clip["start"] - PAD)
    until = clip["end"] + PAD if not job.get("duration") else min(job["duration"], clip["end"] + PAD)
    for i, wait in enumerate(PIECE_TRIES):         # tried as often as the first time round
        if wait:
            time.sleep(wait)
        try:
            piece = media.download_section(src["url"], d / "clips", f"{clip['id']}.src", want, until,
                                           int(job["options"]["quality"]), exact=True)
            meta = media.probe(piece)
            break
        except Exception as e:  # noqa: BLE001
            if i == len(PIECE_TRIES) - 1 or job.get("cancel_asked"):
                raise RuntimeError(f"Could not fetch this part of the video. {safe.friendly(e, 400)}") from e
            media._yt_refused_until = 0.0
            media._ROUTE_REFUSED.clear()
    src_offset, src_end = round(want, 2), round(want + meta["duration"], 2)
    new_end = min(clip["end"], src_end)
    if new_end <= clip["start"]:
        piece.unlink(missing_ok=True)
        raise RuntimeError(f"The fetched video section ({src_offset:.2f}s-{src_end:.2f}s) does not cover this clip ({clip['start']:.2f}s-{clip['end']:.2f}s).")
    clip.update(src=str(piece), src_offset=src_offset, src_end=src_end, end=new_end)
    job.setdefault("width", meta["width"])
    job.setdefault("height", meta["height"])


PIECE_TRIES = (0, 20, 60)   # seconds waited before each try at a clip's stretch


def _fetch_piece(job, clip, full_audio):
    """Long videos: download just this clip's stretch and pin down exactly where it starts. Tried a few times, a
    little apart (YouTube now and then refuses one stretch, or every download for a few minutes)."""
    for i, wait in enumerate(PIECE_TRIES):
        if wait:
            time.sleep(wait)
            if job.get("cancel_asked"):
                break
        clip.update(status="rendering" if clip.get("status") == "error" else clip.get("status"), error=None)
        _fetch_piece_once(job, clip, full_audio)
        if clip.get("status") != "error":
            return
        if i < len(PIECE_TRIES) - 1:
            media._yt_refused_until = 0.0          # the next try asks YouTube again, every way
            media._ROUTE_REFUSED.clear()


def _fetch_piece_once(job, clip, full_audio):
    d = Path(job["dir"])
    o = job["options"]
    try:
        # enough either side for the AI to hear where the moment really starts and what it builds up to after
        want = max(0.0, clip["start"] - max(PAD, HEAR_BEFORE))
        until = min(job["duration"], clip["end"] + max(PAD, HEAR_AFTER + 2))
        stem = f"{clip['id']}.src"
        for old in (d / "clips").glob(f"{clip['id']}.src*.*"):   # an earlier try's file (often the kept copy itself)
            try:
                old.unlink(missing_ok=True)
            except OSError:                        # still open (being played): this try writes under a new name
                stem = f"{clip['id']}.src{int(time.time())}"
        # with no sound of the whole video to match against (a clip made again later), it is cut at exactly `want`
        exact = len(full_audio) == 0
        piece = media.download_section(job["source"]["url"], d / "clips", stem, want, until, int(o["quality"]), exact=exact)
        part = None
        if not exact:
            wav = d / "clips" / f"{clip['id']}.wav"
            media.extract_audio(piece, wav)
            part = media.load_audio(wav)
            wav.unlink(missing_ok=True)
        meta = media.probe(piece)
        off = want if exact else media.find_offset(full_audio, part, want)
        src_offset, src_end = round(off, 2), round(off + meta["duration"], 2)
        new_start, new_end = max(clip["start"], src_offset), min(clip["end"], src_end)
        if new_end <= new_start or src_offset > clip["start"] + 1 or src_end < clip["end"] - 1:
            # only a scrap came (a 2-second stub of a live recording, say): never cut a clip from it, never keep it.
            # The clip keeps its own start and end, and the fetch is tried again.
            piece.unlink(missing_ok=True)
            raise RuntimeError(f"only {round(meta['duration'])} s of this part came through "
                               f"({src_offset:.2f}s-{src_end:.2f}s for a clip at {clip['start']:.2f}s-{clip['end']:.2f}s)")
        clip.update(src=str(piece), src_offset=src_offset, src_end=src_end, start=new_start, end=new_end)
        job.setdefault("width", meta["width"])
        job.setdefault("height", meta["height"])
    except media.YouTubeBlocked:
        clip.update(status="error", error="YouTube didn't send this part of the video just now. Press Try again in a few minutes.")
    except Exception as e:  # noqa: BLE001
        clip.update(status="error", error=f"Could not fetch this part of the video. {safe.friendly(e, 400)}")


def _auto_style(job, o, d, video=None):
    """An Auto video: one small AI look at a picture of it picks the ready-made look all its clips get. Done once;
    whatever goes wrong, the usual look stays."""
    if not o.get("auto_style") or o.get("auto_picked"):
        return
    from . import autostyle
    c = creators.get(job["creator"]) if job.get("creator") else None
    thumb = Path(d) / "clips" / "thumb.jpg"
    usage.set_context(job.get("creator"), job.get("title") or "")
    got = autostyle.pick(job.get("title") or "", job.get("uploader") or "", video=video, thumb=thumb if thumb.is_file() else None)
    if got:
        tid, look = templates.pick(got, c)
        o.update(template=tid, look=look, layout=look["layout"])
        if o.get("auto_q"):                          # as sharp as what the picked look shows needs
            o["quality"] = render.needed_height(look, (c or {}).get("cam"))
    o["auto_picked"] = got or "default"
    save(job)


BLOCK = 10 * 60         # long videos are transcribed and clipped one block at a time
PROGRESSIVE_FROM = 20 * 60


def _covers(words: list, start: float, end: float) -> bool:
    """Is a borrowed transcript good enough to find clips with? It has to reach the end of the part being clipped
    and have a normal amount of talking in it; otherwise our own model writes the transcript."""
    inside = [w for w in words if start <= w["s"] <= end]
    minutes = max(0.5, (end - start) / 60)
    return len(inside) >= 25 * minutes and inside[-1]["s"] >= start + 0.85 * (end - start)


def _facecam(job) -> list | None:
    """Where the webcam is in the source: once for the whole video, for every clip of it.

    Only a sure answer is used. A box that is a scoreboard drawn over the game would
    put a picture of a scoreboard in the corner of the clip. One frame is also shown to
    the AI, which tells a person from a game character better than any measurement can;
    what it says is measured again on the picture, so it cannot do any harm."""
    path = job.get("source_path")
    if not path or not Path(path).is_file():
        return None
    try:
        box = facecam.detect(path, ask=brain.look_for_facecam)
    except Exception:  # noqa: BLE001 - a missing facecam is not a failure
        return None
    if not box or box.get("conf") != "high":
        return None
    job["facecam"] = [box["x"], box["y"], box["w"], box["h"]]
    return job["facecam"]


def _run_job(job):
    from concurrent.futures import ThreadPoolExecutor
    d = Path(job["dir"])
    o = job["options"]
    src = job["source"]
    # Which game this is: what the creator set, or what the title says. It decides the extra rules the AI
    # reads and the tags every post carries.
    game = job.get("game") or ""
    if not game and job.get("creator"):
        try:
            game = (creators.get(job["creator"]) or {}).get("game") or ""
        except Exception:  # noqa: BLE001
            game = ""
    if not game:
        game = games.detect(job["title"], src.get("name"))[0] or ""
    if game and job.get("game") != game:
        job["game"] = game
    t0 = time.time()
    job.setdefault("started_at", t0)
    notes = []
    face = False       # where the webcam is in the source, found once; False means not looked for yet
    usage.set_context(job["creator"], job["title"] or src.get("name"))
    resuming = bool(job.pop("resume", False)) and (d / "words.json").is_file()
    # "Clip anyway": the transcript is already written; only the moments are picked again, and the AI must return
    # the best there are instead of none
    forcing = bool(o.get("force")) and not resuming and (d / "words.json").is_file()
    if resuming:   # after a restart: keep the transcript parts, clips and AI answers already made, and carry on
        _set(job, status="running", stage="Picking up where it stopped", error=None)
    elif forcing:
        _set(job, status="running", stage="Getting the video again", progress=0.05, error=None, clips=[], done_blocks=0)
    else:
        _set(job, status="running", stage="Getting the audio", progress=0.03, error=None, clips=[], ai={}, done_blocks=0)
    speech = o.get("lang") if fetch_model.known(o.get("lang")) else fetch_model.DEFAULT   # the language spoken
    if not forcing:
        if speech == fetch_model.DEFAULT and not transcribe.model_ready() and not transcribe.REMOTE:
            _set(job, stage="Getting the speech model (one time, about 480 MB)")
            fetch_model.ensure()
            _set(job, stage="Getting the audio")
        could_borrow = src["type"] == "url" and config.YT_TRANSCRIPT and media.is_youtube(src["url"])
        if speech != fetch_model.DEFAULT and not transcribe.REMOTE and not could_borrow and fetch_model.status(speech) == "missing":
            fetch_model.ensure(speech, start=False)      # says what to do, before any time is spent on the download
    fetch = ThreadPoolExecutor(1)
    video = None
    if src["type"] == "url":
        meta = media.info(src["url"])
        if meta["kind"] != "video":
            raise RuntimeError("That link is a channel or playlist, not a single video. Paste the link of one video.")
        if ((o["range_end"] or meta["duration"]) - (o["range_start"] or 0)) > config.MAX_VIDEO_HOURS * 3600:
            raise RuntimeError(f"That is longer than {config.MAX_VIDEO_HOURS:g} hours. Choose a shorter part of it under Options.")
        if meta["is_live"]:
            raise RuntimeError("This link is a live stream, so it would never finish downloading. Open the creator, "
                               "put this link under Setup, and press Start recording instead.")
        _set(job, title=meta["title"], uploader=meta["uploader"], duration=meta["duration"])
        if not job.get("thumb") and media.save_thumb(d, url=src["url"]):
            _set(job, thumb=True)
        usage.set_context(job["creator"], meta["title"])
        _auto_style(job, o, d)                       # before the quality decides what is fetched
        span = (o["range_end"] or meta["duration"]) - (o["range_start"] or 0)
        # long videos, and styles that zoom in (they need more than 1080p): only each clip's stretch is fetched,
        # at that quality, never the whole video
        pieces = span > LONG_VIDEO or meta["duration"] <= 0 or int(o["quality"]) > 1080
        if not pieces:  # shorter video: fetch all of it in the background while the audio is worked on
            video = fetch.submit(media.download, src["url"], d, int(o["quality"]))
        seen = [-1.0]

        def got(p):                       # the bar moves in whole percents: no need to save the file a hundred times a second
            if p - seen[0] >= 0.01 or p >= 1:
                seen[0] = p
                _set(job, progress=0.03 + 0.1 * p)

        audio_file = media.download_audio(src["url"], d, got)
    else:
        pieces, audio_file = False, Path(src["path"])
        info = media.probe(audio_file)
        if info["duration"] > config.MAX_VIDEO_HOURS * 3600:
            raise RuntimeError(f"That video is longer than {config.MAX_VIDEO_HOURS:g} hours, which is the limit.")
        _set(job, source_path=str(audio_file), width=info["width"], height=info["height"], duration=info["duration"])
        if not job.get("thumb") and media.save_thumb(d, video=audio_file):
            _set(job, thumb=True)
        _auto_style(job, o, d, video=audio_file)
    wav = d / "audio.wav"
    media.extract_audio(audio_file, wav)
    audio = media.load_audio(wav)
    wav.unlink(missing_ok=True)
    if src["type"] == "url":
        audio_file.unlink(missing_ok=True)
    if not job["duration"]:
        job["duration"] = len(audio) / 16000
    lo = int((o["range_start"] or 0) * 16000)
    hi = min(len(audio), int(o["range_end"] * 16000)) if o["range_end"] else len(audio)
    span = (hi - lo) / 16000
    db = media.loudness_per_second(audio[lo:hi])

    vlock, vstate = threading.Lock(), {}

    def whole_video():
        """Wait for the background download once; retry it, or give up and use pieces."""
        with vlock:
            if "path" not in vstate:
                path = None
                try:
                    path = video.result()
                except Exception as e:  # noqa: BLE001 - sites sometimes refuse a download
                    notes.append(f"Video download refused once ({str(e)[-80:]}), retrying")
                    try:
                        path = media.download(src["url"], d, int(o["quality"]))
                    except Exception as e2:  # noqa: BLE001
                        notes.append(f"Whole-video download failed ({str(e2)[-80:]}), fetching clip parts instead")
                if path:
                    info = media.probe(path)
                    job.update(source_path=str(path), width=info["width"], height=info["height"])
                vstate["path"] = path
            return vstate["path"]

    exact = {}      # clip id -> (from, to, words): our own model's words for just that clip

    began = {}      # clip id -> when work on it started

    def make(clip, words_now):
        began[clip["id"]] = time.time()
        if src["type"] == "url" and (pieces or not whole_video()):
            _fetch_piece(job, clip, audio)
        if clip["status"] != "error" and clip.get("captions", True) and yt_model:
            # The clip was found with YouTube's transcript. What is shown on screen comes from our own model,
            # run on just this clip: full punctuation, nothing blanked out, timings to the word.
            a0, b0 = max(lo, int((clip["start"] - 1.5) * 16000)), min(hi, int((clip["end"] + 1.5) * 16000))
            try:
                tw = [dict(w, s=round(w["s"] + a0 / 16000, 2), e=round(w["e"] + a0 / 16000, 2))
                      for w in transcribe.transcribe(audio[a0:b0], lang=yt_model)]
            except Exception:  # noqa: BLE001 - the clip is still made, with YouTube's words
                tw = []
            if len(tw) >= 3:
                exact[clip["id"]] = (a0 / 16000, b0 / 16000, tw)
                words_now = tw
        if clip["status"] != "error":
            render_one(job, clip, words_now)

    cpus = os.cpu_count() or 4
    # clips are made side by side: most of a clip's time is waiting (its piece downloading, the AI listening), not CPU.
    renders = ThreadPoolExecutor(max(2, min(6, cpus // 3)))
    futures = []
    step = BLOCK * 16000 if span > PROGRESSIVE_FROM else hi - lo
    blocks = [(x, min(hi, x + step)) for x in range(lo, hi, step)] or [(lo, hi)]
    words, tokens, model = [], 0, None
    done_blocks = 0
    yt = None
    if src["type"] == "url" and config.YT_TRANSCRIPT and media.is_youtube(src["url"]) and not forcing:
        try:
            yt = media.youtube_words(src["url"])
        except Exception:  # noqa: BLE001 - no transcript to borrow: ours is written as usual
            yt = None
        if yt and not _covers(yt[0], lo / 16000, hi / 16000):
            yt = None
        job["transcript_from"] = "youtube" if yt else "own"
    # The language spoken decides the captions: YouTube's word for it when its transcript is used, else the choice
    # made. ("Clip anyway" keeps what the first run found.)
    if not forcing:
        job["lang"] = yt[1] if yt else speech
    # A clip found with YouTube's transcript gets its on-screen words from our own model, when there is one here
    # for the language YouTube says was spoken (English always; others once they are downloaded).
    yt_code = (yt[1].lower().split("-")[0] if yt else "")
    yt_model = yt_code if fetch_model.known(yt_code) and (yt_code == fetch_model.DEFAULT or fetch_model.ready(yt_code)) else ""
    if not yt and not forcing and speech != fetch_model.DEFAULT and not transcribe.REMOTE and not fetch_model.ready(speech):
        if fetch_model.state[speech]["doing"]:
            _set(job, stage=f"Waiting for the {fetch_model.label(speech)} speech model to finish downloading")
        fetch_model.ensure(speech, start=False)      # waits for a download already running, else says what to do
    if forcing:
        try:
            words = json.loads((d / "words.json").read_text(encoding="utf-8"))
        except ValueError:
            words = []
    if resuming:
        try:
            words = json.loads((d / "words.json").read_text(encoding="utf-8"))
        except ValueError:
            words = []
        done_blocks = min(int(job.get("done_blocks", 0)), len(blocks)) if words else 0
        tokens, model = int((job.get("ai") or {}).get("tokens", 0)), (job.get("ai") or {}).get("model")
        if done_blocks < len(blocks):     # words past the last finished part are transcribed again
            cut = blocks[done_blocks][0] / 16000
            words = [w for w in words if w["s"] < cut]
        for c in job["clips"]:            # clips found before the restart that were not finished yet
            if c.get("status") not in ("done", "error", "dropped"):
                c["status"] = "queued"
                futures.append((renders.submit(ctx.bind(make), c, list(words)), c))
        save(job)
    # The transcript of the next part is written while the AI is still reading this one (the AI is a wait on the
    # network, the transcript is work on this machine), so neither waits for the other.
    ahead = ThreadPoolExecutor(2, thread_name_prefix="ahead")
    heard, now_on = {}, [done_blocks]

    def hear(i):
        if i < len(blocks) and i >= done_blocks and i not in heard:
            a_, b_ = blocks[i]
            last = [0.0]

            def tp(p, i=i, a_=a_, b_=b_):
                if now_on[0] == i and p - last[0] > 0.05:      # only the part being shown moves the bar
                    last[0] = p
                    _set(job, progress=max(job["progress"], 0.14 + 0.78 * ((a_ - lo) + p * (b_ - a_)) / max(1, hi - lo)))
            heard[i] = ahead.submit(ctx.bind(transcribe.transcribe), audio[a_:b_], tp, speech)

    # The ad breaks and static screens of the whole video, found once. It reads the video end to end,
    # so it is done here rather than for each clip, and only when asked for.
    statics = quality.static_ranges(job.get("source_path") or "") if config.SKIP_STATIC else []
    spare = []                            # Tell AI: the best moments that didn't match what was asked, to fall back on
    if o.get("auto_count") and not job.get("auto_n"):
        # How many on Auto: room for about one clip per four minutes of what is clipped (3 to 20)
        job["auto_n"] = max(3, min(20, round(sum(b - a for a, b in blocks) / 16000 / 240)))
        o["max_clips"] = job["auto_n"]
        save(job)
    if o.get("ask") and "ask_count" not in job:          # "make a clip of the moment..." is one clip, "3 clips of..." three
        try:
            usage.set_context(job.get("creator"), job.get("title") or "")
            job["ask_count"] = brain.ask_count(o["ask"])
        except Exception:  # noqa: BLE001 - the usual number then
            job["ask_count"] = None
        if job["ask_count"]:
            o["max_clips"] = min(int(o["max_clips"]), job["ask_count"])
        save(job)
    for bi, (a, b) in enumerate(blocks):
        if bi < done_blocks:
            continue                      # transcribed and checked by the AI before the restart
        shift = a / 16000
        where = f" (minute {round((a - lo) / 16000 / 60)} of {round(span / 60)})" if len(blocks) > 1 else ""
        if forcing:
            _set(job, stage="Looking closely for the best moments" + where)
            bw = [dict(w, s=round(w["s"] - shift, 2), e=round(w["e"] - shift, 2)) for w in words if a / 16000 <= w["s"] < b / 16000]
        elif yt:
            _set(job, stage="Reading the transcript" + where)
            bw = [dict(w, s=round(w["s"] - shift, 2), e=round(w["e"] - shift, 2)) for w in yt[0] if a / 16000 <= w["s"] < b / 16000]
        else:
            _set(job, stage="Writing the transcript" + where)
            now_on[0] = bi
            hear(bi)
            hear(bi + 1)
            bw = heard.pop(bi).result()
        _set(job, progress=max(job["progress"], 0.14 + 0.78 * (b - lo) / max(1, hi - lo)))
        if not forcing:
            words += [dict(w, s=round(w["s"] + shift, 2), e=round(w["e"] + shift, 2)) for w in bw]
            (d / "words.json").write_text(json.dumps(words), encoding="utf-8")
        _set(job, stage=("Looking closely for the best moments" if forcing else "Finding the best moments") + where, word_count=len(words))
        left = int(o["max_clips"]) - len(job["clips"])
        if left <= 0 or len(bw) < 8:
            job["done_blocks"] = bi + 1
            save(job)
            continue
        quota = max(1, math.ceil(left / (len(blocks) - bi)))
        s0 = int((a - lo) / 16000)
        try:
            found, ai = brain.find_clips(bw, db[s0: s0 + int((b - a) / 16000) + 1], (b - a) / 16000, job["title"],
                                         job["uploader"], quota, int(o["min_len"]), int(o["max_len"]), notes.append,
                                         game=game, force=bool(o.get("force")), focus=o.get("focus", ""), ask=o.get("ask", ""))
        except brain.NoAI as e:
            if not job["clips"]:
                raise RuntimeError(f"No clips were made. {e}") from e
            notes.append("Part of the video was skipped because the AI stopped answering.")
            found, ai = [], {}
        tokens += ai.get("tokens", 0)
        model = ai.get("model") or model
        spare += [dict(c, start=round(c["start"] + shift, 2), end=round(c["end"] + shift, 2)) for c in ai.get("spare") or []]
        if ai.get("note"):
            notes.append(ai["note"])
        if found and statics:
            # A commercial or a "be right back" slate is not a clip. Any clip that sits mostly inside one
            # is dropped.
            keep = []
            for c in found:
                a_s, b_s = c["start"] + shift, c["end"] + shift
                inside = quality.static_overlap(a_s, b_s, statics)
                if inside > 0.5 * max(1.0, b_s - a_s):
                    notes.append(f"A clip from {round(a_s)}s was left out: it sat in an ad break or a static screen.")
                else:
                    keep.append(c)
            found = keep
        for c in found:
            c.update(id=f"clip{len(job['clips']) + 1:02d}", start=round(c["start"] + shift, 2),
                     end=round(c["end"] + shift, 2), style=o["style"], layout=o["layout"],
                     captions=o.get("captions", True), status="queued", version=0)
            if o.get("look"):
                c.update(look=o["look"], template=o.get("template", "") if o.get("template") != templates.AUTO_ID else "")
            if o.get("hook_text"):        # the person's own big text, on every clip, in place of the AI's
                c["hook"] = o["hook_text"]
            if o.get("description_text"):  # ...and their own description, exactly as written
                c["description"], c["fixed_description"] = o["description_text"], True
            else:                          # no description of their own: 3 to 5 fitting hashtags go at the end of the AI's
                hashtags.apply(c, words, job["title"], job["uploader"], game)
            # Only the gameplay layout uses a webcam, so it is only looked for then, and only once: a
            # stream with no webcam is not looked for again on every clip of it.
            if o["layout"] == "gameplay" and face is False:
                face = _facecam(job)
            if face:
                c["facecam"] = face
            job["clips"].append(c)
            futures.append((renders.submit(ctx.bind(make), c, list(words)), c))
        job["ai"] = {"model": model, "tokens": tokens, "note": "", "log": notes[-5:]}
        job["done_blocks"] = bi + 1       # a restart from here on carries on with the next part
        save(job)
    if o.get("ask") and not job["clips"] and spare:
        # nothing in the whole video matched what they asked for: the best other moments, and it says so
        job["ask_result"] = "none"
        taken = []
        for c in sorted(spare, key=lambda c: -c.get("score", 0)):
            if len(taken) >= int(o["max_clips"]) or any(c["start"] < t["end"] and t["start"] < c["end"] for t in taken):
                continue
            taken.append(c)
        for c in sorted(taken, key=lambda c: c["start"]):
            c.update(id=f"clip{len(job['clips']) + 1:02d}", style=o["style"], layout=o["layout"],
                     captions=o.get("captions", True), status="queued", version=0)
            if o.get("look"):
                c.update(look=o["look"], template=o.get("template", "") if o.get("template") != templates.AUTO_ID else "")
            if o.get("hook_text"):
                c["hook"] = o["hook_text"]
            job["clips"].append(c)
            futures.append((renders.submit(ctx.bind(make), c, list(words)), c))
        save(job)
    elif o.get("ask") and job["clips"]:
        job["ask_result"] = "matched"
    if futures:
        _set(job, stage="Finishing the clips", progress=max(job["progress"], 0.92))
    _wait_for_clips(job, futures, began, renders._max_workers)
    if exact:           # keep our own words for the clips in the saved transcript, so editing a clip later uses them
        for a_s, b_s, tw in exact.values():
            words = [w for w in words if not a_s <= w["s"] < b_s] + tw
        words.sort(key=lambda w: w["s"])
        (d / "words.json").write_text(json.dumps(words), encoding="utf-8")
    renders.shutdown(wait=False)
    ahead.shutdown(wait=False)
    fetch.shutdown(wait=False)
    o.pop("force", None)
    clips = [c for c in job["clips"] if c.get("status") != "dropped"]
    if not clips:
        job["empty_since"] = time.time()     # its source is kept a few days, for "Clip anyway"
    job["ai"] = {"model": model, "tokens": tokens, "log": notes[-5:], "note": ""}
    stage = "Done" if clips else "Done, but nothing clip-worthy was found"
    if forcing and not clips:
        stage = "Done, but there was no speech to clip"
    _set(job, status="done", stage=stage, progress=1.0, took=round(time.time() - t0), done_at=round(time.time()))
    try:
        from . import notices
        name = job.get("title") or job["source"].get("name") or "your video"
        notices.add(job.get("user"), "clips", f"{len(clips)} clip{'s' if len(clips) != 1 else ''} ready" if clips else "Nothing clip-worthy found",
                    name, f"/app/creators/{job['creator']}" if job.get("creator") else "/app/videos")
    except Exception:  # noqa: BLE001
        pass
    creators.log(job["creator"], f"Video finished with {len(clips)} clips in {round(time.time() - t0)}s: {job['title']}")
    # Tidying up comes after "ready": the clips are done and announced the moment the last one is made, and only
    # then is the whole video cut down to each clip's own stretch (which can take a while on a long video).
    try:
        slim(job, audio)                 # only the clips are kept from here on (only with CLIPVAULT_STUDIO_TIDY=1)
    except Exception:  # noqa: BLE001 - the video is done either way; housekeeping tries again later
        traceback.print_exc()
    del audio


def _worker(quick_only=False):
    while True:
        kind, a, cid = _q.get(quick_only)
        if kind == "fn":
            try:
                a()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            continue
        job = _jobs.get(a)
        if not job:
            if kind == "job":
                _q.done(a)
            continue
        token = ctx._uid.set(job["user"])  # everything this job does runs as its owner
        try:
            if kind == "job":
                _run_job(job)
            else:
                clip = next(c for c in job["clips"] if c["id"] == cid)
                try:
                    words = json.loads((Path(job["dir"]) / "words.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    words = []          # no transcript kept: the clip is made without one
                srcf = clip.get("src") or job.get("source_path") or ""
                if (job.get("source") or {}).get("type") == "url" and not (srcf and Path(srcf).is_file()):
                    # its stretch of the video is not here (its first try failed, or the video was tidied away):
                    # fetched again, cut at exactly the asked time
                    import numpy as np
                    clip.pop("src", None)
                    _fetch_piece(job, clip, np.zeros(0, dtype=np.int16))
                    if clip.get("status") == "error":
                        save(job)
                        continue
                render_one(job, clip, words)
        except Cancelled:
            for c in job["clips"]:
                if c.get("status") in ("queued", "rendering"):
                    c.update(status="dropped", error=None)        # not made: gone, not shown as a failed clip
            _set(job, status="error", error=CANCELLED, stage="Cancelled", _final=True)
        except Exception as e:  # noqa: BLE001
            (Path(job["dir"]) / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
            if kind == "job":
                for c in job["clips"]:
                    if c.get("status") in ("queued", "rendering"):
                        c.update(status="error", error="The video stopped before this clip was made.")
                _set(job, status="error", error=safe.friendly(e), stage="Stopped")
                creators.log(job["creator"], f"Video failed: {safe.friendly(e)[:200]}")
        finally:
            ctx._uid.reset(token)
            if kind == "job":
                _q.done(a)


def _pick_up_after_restart():
    """Videos and single clips that were being made when the server stopped: queued again, oldest first."""
    waiting = sorted((j for j in all_jobs() if j.get("status") == "queued" and j.get("resume")), key=lambda j: j["created"])
    for j in waiting:
        _q.put(("job", j["id"], None), user=j["user"])
    for j in all_jobs():
        for cid in j.pop("remake", []):
            _q.put(("clip", j["id"], cid))
        if j.get("status") == "done":
            save(j)


def start():
    load.start()
    load_all()
    _pick_up_after_restart()
    for _ in range(max(1, config.JOB_WORKERS)):
        threading.Thread(target=_worker, daemon=True).start()
    threading.Thread(target=_worker, args=(True,), daemon=True).start()   # re-making a single clip never waits behind whole videos
    for _ in range(max(1, config.LIVE_RENDER_WORKERS)):
        threading.Thread(target=_live_worker, daemon=True).start()
    threading.Thread(target=_housekeeping_loop, daemon=True).start()
    threading.Thread(target=_expire_loop, daemon=True).start()


LIVE_ASK_MAX = 120     # a live recording's note to the AI: short, since it goes with every check


def set_live_ask(jid, text):
    """Tell AI on a live recording: what the AI looks for from its next check on ("" for nothing in particular)."""
    job = _jobs.get(jid)
    if not job or job.get("kind") != "live":
        raise ValueError("That's not a live recording.")
    job.setdefault("options", {})["ask"] = " ".join(str(text or "").split())[:LIVE_ASK_MAX]
    save(job)
    return job


def add_range(jid, a, b, hook=""):
    """A clip of a..b (seconds) of a finished video, marked by hand on its timeline: made like the AI's clips (its
    own captions; the AI writes its title and post text from what is said), with the heading typed there or the
    first words said. Returns the new clip's id. ValueError with a message for the person when it can't be made."""
    job = _jobs.get(jid)
    if not job or job.get("kind") == "live":
        raise ValueError("This isn't a video that can be clipped by hand here.")
    if job.get("status") != "done":
        raise ValueError("Wait until this video is ready, then mark your clip.")
    dur = float(job.get("duration") or 0)
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        raise ValueError("Those times aren't valid.")
    if not (math.isfinite(a) and math.isfinite(b)):
        raise ValueError("Those times aren't valid.")
    a, b = max(0.0, min(a, b)), min(dur or max(a, b), max(a, b))
    if b - a < 3:
        raise ValueError("Mark at least 3 seconds.")
    if b - a > 10800:
        raise ValueError("A clip can be 3 hours at most.")
    d = Path(job["dir"])
    piece = None
    if not _source_files(job) and (job.get("source") or {}).get("type") != "url":
        # an uploaded video that is no longer here: only each clip's own stretch is kept, the mark has to be inside one
        piece = next((c for c in job["clips"] if c.get("src") and Path(c["src"]).is_file() and c.get("src_offset") is not None
                      and float(c["src_offset"]) - 0.5 <= a and b <= float(c.get("src_end") or c["end"]) + 0.5), None)
        if not piece:
            raise ValueError("This part can't be clipped: the original video is no longer here. Mark inside one of your clips.")
        a, b = max(a, float(piece["src_offset"])), min(b, float(piece.get("src_end") or piece["end"]))
        if b - a < 3:
            raise ValueError("Mark at least 3 seconds.")
    if sum(1 for c in job["clips"] if c.get("status") in ("queued", "rendering")) >= 5:
        raise ValueError("5 clips of this video are being made already. Wait for one to finish.")
    o = job.get("options") or {}
    try:
        words = json.loads((d / "words.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        words = []
    text = " ".join(w["w"] for w in words if a <= w["s"] <= b)
    name = (" ".join(text.split()[:8]) + "…") if text.strip() else (job.get("title") or "Hand-made clip")
    heading = " ".join(str(hook or "").split())[:80]
    n = len(job["clips"]) + 1
    while any(c["id"] == f"clip{n:02d}" for c in job["clips"]):
        n += 1
    clip = {"id": f"clip{n:02d}", "start": round(a, 2), "end": round(b, 2), "score": 0, "category": "other",
            "hook": (heading or name)[:80], "title": name[:100], "description": "", "hashtags": [], "highlight_words": [],
            "reason": "Clipped by hand.", "asked": True, "hand": True, "style": o.get("style") or DEFAULTS["style"],
            "layout": o.get("layout") or DEFAULTS["layout"], "captions": o.get("captions", True),
            "status": "queued", "version": 0, "made_at": time.time()}
    if o.get("look"):
        clip.update(look=o["look"], template=o.get("template", "") if o.get("template") != templates.AUTO_ID else "")
    if o.get("hook_text") and not heading:
        clip["hook"] = o["hook_text"]
    if piece:                        # made from that clip's kept stretch (the same file)
        clip.update(src=piece["src"], src_offset=piece["src_offset"], src_end=piece.get("src_end") or piece["end"])
    with _lock:
        job["clips"].append(clip)
    save(job)

    def write():                     # its title and post text, while it is being made
        try:
            usage.set_context(job.get("creator"), job.get("title") or "")
            got = brain.describe(text, job.get("title") or "", job.get("uploader") or "")
            for k in ("title", "description", "hashtags", "category"):
                if got.get(k):
                    clip[k] = got[k]
            if not heading and not o.get("hook_text") and got.get("hook"):
                clip["hook"] = got["hook"]
            save(job)
        except Exception:  # noqa: BLE001 - named by its first words then
            traceback.print_exc()
    if text.strip():
        threading.Thread(target=ctx.bind(write), daemon=True).start()
    _q.put(("clip", jid, clip["id"]))
    return clip["id"]


def storyboard(job) -> dict:
    """The pictures on a finished video's timeline, made once from the video while it is here: mosaics of small
    frames (see media.mosaics). {} when the video is not here."""
    if job.get("sb") or job.get("kind") == "live" or job.get("status") != "done":
        return job.get("sb") or {}
    files = _source_files(job)
    if not files or job.get("sb_tried"):
        return {}
    job["sb_tried"] = True
    try:
        job["sb"] = media.mosaics(files[0], Path(job["dir"]) / "sb", float(job.get("duration") or media.probe(files[0])["duration"]))
    except Exception:  # noqa: BLE001 - no pictures on its timeline
        traceback.print_exc()
    save(job)
    return job.get("sb") or {}


def kept(job) -> dict:
    """What of a finished video can still be clipped, for its timeline: all of it ("whole": the video is here, or it
    is a link a clip can fetch its own part of), else only the stretches kept around its clips ("parts", seconds).
    "tidy": whole videos are deleted by themselves once their clips are made (CLIPVAULT_STUDIO_TIDY=1)."""
    whole = bool(_source_files(job)) or ((job.get("source") or {}).get("type") == "url" and not job.get("video_deleted"))
    parts = sorted([round(float(c["src_offset"]), 2), round(float(c.get("src_end") or c["end"]), 2)]
                   for c in job.get("clips", []) if c.get("src") and Path(c["src"]).is_file() and c.get("src_offset") is not None)
    g = gone_at(job)
    return {"whole": whole, "parts": parts, "here": bool(_source_files(job)), "tidy": tidies_sources(),
            "until": round(g) if g else None}
