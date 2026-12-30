"""Videos in, clips out: the queue, the job records, and everything around the making.

A job is one video (or one live recording) and the clips made from it. This
module owns the fair queue videos wait in, the on-disk record of every job
(``job.json`` in the job's own folder), the settings a job is created with,
and the small operations the page asks for while a job exists: cancel,
re-make one clip, edit its text, tidy the source away afterwards.

The heavy making itself lives in ``_run_job`` and ``_render_one`` further
down; the workers at the bottom take work off the queue and call them.

Job states (``job["status"]``) are exactly: ``queued`` (waiting in line),
``running`` (being made), ``live`` (a recording in progress), ``done`` and
``error``. Clip states are ``queued``, ``rendering``, ``done``, ``error``
and ``dropped`` (deliberately left out, never shown). Nothing else may be
invented here: the page, the posting queue and the restart recovery all
switch on these words.
"""
import collections
import json
import math
import os
import queue
import re
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path

from . import (ai, brain, config, creators, ctx, facecam, fetch_model, games,
               hashtags, load, media, quality, render, roman, safe, templates,
               transcribe, usage)


# --------------------------------------------------------------------- the line
class _FairQueue:
    """Whose video starts next.

    Every person waits in their own line and the lines take turns, so one
    person adding ten videos does not park everyone else behind all ten.
    Small jobs (re-making a single clip, a cleanup) skip the lines entirely
    and go first: they are seconds of work, and making someone wait behind
    whole videos for one is how a queue starts to feel broken.

    A new video only starts when the machine has room for it (see
    ``load.busy``); the first one always starts, so the line can never
    deadlock on a busy machine. ``held`` says the line is stopped for that
    reason alone, which is what lets the page say "high demand" instead of
    leaving a spinner unexplained. ``epoch`` rises whenever anything about
    the line changes, so the page's polling can tell cheaply.
    """

    def __init__(self):
        self.cv = threading.Condition()
        self.quick = collections.deque()    # small tasks, first come first served
        self.lines = {}                     # user -> deque of their waiting videos
        self.turn = collections.deque()     # users with a video waiting, in serving order
        self.epoch = 0
        self.running = 0                    # videos being made right now
        self.last_start = 0.0
        self.held = False
        self._places = (0.0, {})            # cached ahead() answer and when it was worked out

    # -- admission ------------------------------------------------------
    def _room(self) -> bool:
        """May one more video start? The first always may. Later ones only
        under the worker ceiling, a few seconds after the previous start
        (so its weight is already in the load measurements), and while the
        machine is not near full."""
        if self.running == 0:
            return True
        return (self.running < config.JOB_WORKERS
                and time.time() - self.last_start > 6
                and not load.busy())

    def _moved(self):
        self.epoch += 1

    # -- putting work in --------------------------------------------------
    def put(self, item, user=None):
        """``user=None`` is a small task; otherwise the item joins that
        person's line (at the back of the rotation if they had none)."""
        with self.cv:
            if user is None:
                self.quick.append(item)
            else:
                line = self.lines.get(user)
                if line is None:
                    line = self.lines[user] = collections.deque()
                    self.turn.append(user)
                line.append(item)
            self._moved()
            self.cv.notify()

    # -- taking work out --------------------------------------------------
    def get(self, quick_only=False):
        """Block until there is work this caller may take.

        Quick tasks are always takeable. A video is takeable only for a
        full worker (``quick_only=False``) and only when the machine has
        room; until then the caller re-checks every second, so the line
        moves the moment room appears rather than on some timer.
        """
        with self.cv:
            while True:
                if self.quick:
                    self._moved()
                    return self.quick.popleft()
                if not quick_only and self.turn and self._room():
                    break
                # Say plainly, once, that demand is what is holding the line.
                held_now = bool(not quick_only and self.turn)
                if held_now != self.held:
                    self.held = held_now
                    self._moved()
                self.cv.wait(1.0)
            user = self.turn.popleft()
            item = self.lines[user].popleft()
            if self.lines[user]:
                self.turn.append(user)      # back of the rotation, fairly
            else:
                del self.lines[user]
            self.running += 1
            self.last_start = time.time()
            self.held = False
            self._moved()
            return item

    def done(self, jid=None):
        """One running video finished (however it finished)."""
        with self.cv:
            self.running = max(0, self.running - 1)
            self.cv.notify_all()

    def remove(self, jid) -> bool:
        """Take a waiting video out of the line (it was cancelled), so a
        worker never picks it up and a later re-ask cannot run it twice.
        False when it was not waiting (already running, or never queued)."""
        with self.cv:
            for user, line in list(self.lines.items()):
                kept = collections.deque(item for item in line if item[1] != jid)
                if len(kept) == len(line):
                    continue
                if kept:
                    self.lines[user] = kept
                else:
                    del self.lines[user]
                    self.turn = collections.deque(u for u in self.turn if u != user)
                self._moved()
                self.cv.notify_all()
                return True
            return False

    # -- telling people where they stand ---------------------------------
    def waiting(self) -> int:
        """How many videos are in line in total."""
        with self.cv:
            return sum(len(line) for line in self.lines.values())

    def ahead(self) -> dict:
        """job id -> how many videos will start before it.

        This is the serving order worked out in advance: round and round
        the rotation, one video per person per round. Recomputed at most
        once a second, because the page polls and the answer cannot change
        faster than videos start.
        """
        with self.cv:
            if time.time() - self._places[0] < 1:
                return self._places[1]
            lines = {u: list(q) for u, q in self.lines.items()}
            order = list(self.turn)
            places, depth, n = {}, 0, 0
            while order:
                still = []
                for u in order:
                    if depth < len(lines[u]):
                        places[lines[u][depth][1]] = n
                        n += 1
                        if depth + 1 < len(lines[u]):
                            still.append(u)
                order, depth = still, depth + 1
            self._places = (time.time(), places)
            return places


_q = _FairQueue()
_live_q: "queue.Queue" = queue.Queue()   # live clips never wait behind a long video
_jobs: dict = {}                         # job id -> job, every user (background work only)
_by_user: dict = {}                      # user -> {job id: job}, so listing never scans everyone
_lock = threading.RLock()                # guards the two dicts and job updates made under it
on_clip_ready: list = []                 # callbacks (job, clip), run once when a clip first finishes


# ------------------------------------------------------------------- settings
DEFAULTS = {"max_clips": 6, "min_len": 15, "max_len": 60, "style": "bounce", "layout": "blur", "quality": 720,
            "range_start": None, "range_end": None, "captions": True, "hook_text": "", "description_text": "",
            "lang": "en",                # the language spoken in the video
            "template": "", "cap_lang": "", "ask": "",   # cap_lang: the captions' language ("" = as spoken); ask: Tell AI
            "auto_count": False, "auto_len": False}      # left to the AI: how many clips, and how long each is
AUTO_LEN = (10, 90)                      # length on Auto: each clip as long as its moment, inside these

LIMITS = {"max_clips": (1, 50), "min_len": (5, 10800), "max_len": (10, 10800), "quality": (360, 2160)}


def _number(value, complaint):
    """A finite float, or ValueError with words a person can act on.

    JSON happily carries 1e999 (which parses to infinity) and integers with
    hundreds of digits; both used to blow up later as a 500 instead of the
    intended refusal. A number that cannot be counted is a bad value.
    """
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(complaint) from None
    if not math.isfinite(num):
        raise ValueError(complaint)
    return num


def clean_options(options) -> dict:
    """Only known settings, each inside its allowed range.

    Unknown keys and empty values are dropped (they mean "not chosen");
    nonsense in a known setting raises ValueError. The two text settings
    are the exception: kept even when empty, because empty is how a video
    clears its creator's own text.
    """
    cleaned = {}
    given = options if isinstance(options, dict) else {}
    for key, value in given.items():
        if key == "captions":
            if not isinstance(value, bool):
                raise ValueError("Captions must be on or off.")
            cleaned[key] = value
        elif key in ("auto_count", "auto_len"):
            cleaned[key] = value is True
        elif key == "hook_text":
            cleaned[key] = creators.clean_hook(value)
        elif key == "description_text":
            cleaned[key] = creators.clean_description(value)
        elif key not in DEFAULTS or value in ("", None):
            continue
        elif key in LIMITS:
            lo, hi = LIMITS[key]
            cleaned[key] = max(lo, min(hi, int(_number(value, "That setting isn't a number."))))
        elif key == "style":
            cleaned[key] = value if value in render.STYLES else DEFAULTS["style"]
        elif key == "layout":
            cleaned[key] = value if value in render.LAYOUTS else DEFAULTS["layout"]
        elif key == "lang":
            cleaned[key] = value if fetch_model.known(value) else DEFAULTS["lang"]
        elif key == "template":
            cleaned[key] = str(value)[:12]           # checked for real when the video is created
        elif key == "ask":                           # Tell AI, in their own words
            asked = " ".join(str(value).split())[:300]
            if asked:
                cleaned[key] = asked
        elif key == "cap_lang":
            cleaned[key] = value if value in brain.CAP_LANGS else ""
        else:                                        # range_start / range_end, seconds into the video
            seconds = _number(value, "That part of the video isn't valid.")
            if seconds < 0:
                raise ValueError("That part of the video isn't valid.")
            cleaned[key] = seconds
    if cleaned.get("range_end") is not None and cleaned["range_end"] <= cleaned.get("range_start", 0):
        raise ValueError("The end of the chosen part must be after its start.")
    return cleaned


# -------------------------------------------------------------- the job record
def job_dir(jid) -> Path:
    return Path(_jobs[jid]["dir"])


HIDDEN = ("dir", "user", "source_path", "recover", "live_state")
_CLIP_HIDDEN = ("src", "fixed_words", "fixed_for", "heard", "trans_words", "trans_for", "layers",
                "given_up", "tighten_words")


def _queue_words(ahead, held):
    """What a waiting person is told. A place in line and a reason beat a
    bare "processing": unknown waits are the ones people abandon, and an
    invented time estimate would be worse than none, so none is offered."""
    if ahead:
        noun = "video" if ahead == 1 else "videos"
        lead = "High demand right now" if held else "Waiting in line"
        return f"{lead}: {ahead} {noun} ahead of yours"
    return "High demand right now: yours is next" if held else "You're next in line"


def public(job) -> dict:
    """What the browser may see: no server paths, no owner id, no AI model.

    A queued job also carries its place in line (``queue.ahead``, how many
    videos start before it; ``queue.held``, whether demand is what is
    holding it; ``queue.running`` / ``queue.waiting`` for scale) and the
    same news in plain words as its stage. A job that is merely created
    but not yet in line (an upload still arriving) gets neither: it is
    not waiting on the queue, and saying so would be a lie.
    """
    out = {k: v for k, v in job.items() if k not in HIDDEN}
    out["source"] = {k: v for k, v in job["source"].items() if k != "path"}
    by_id = {c["id"]: c for c in job["clips"]}
    clips = []
    for clip in job["clips"]:
        if clip.get("status") == "dropped":
            continue
        shown = {k: v for k, v in clip.items() if k not in _CLIP_HIDDEN}
        layers = by_id[clip["id"]].get("layers")
        if layers:      # the Studio's layer: only whether it is there (its words come separately)
            shown["layers"] = {"file": layers.get("file"), "ok": layers_ready(job, clip)}
        clips.append(shown)
    out["clips"] = clips
    if job.get("kind") != "live" and job.get("status") == "done":
        out["kept"] = kept(job)
    ai_info = job.get("ai") or {}
    out["ai"] = {"tokens": ai_info.get("tokens", 0), "note": ai_info.get("note", ""),
                 "used": bool(ai_info.get("model"))}
    if job.get("status") == "queued":
        ahead = _q.ahead().get(job["id"])
        if ahead is not None:
            out["queue"] = {"ahead": ahead, "held": bool(_q.held),
                            "running": _q.running, "waiting": _q.waiting()}
            out["stage"] = _queue_words(ahead, _q.held)
    return out


def save(job):
    """Write the job's record to its folder, and tell its owner's page.

    Another thread may be changing the job while it is being written out;
    that is retried a few times, and if it never settles this save is
    skipped, because the next one carries the same news.
    """
    ctx.bump(job.get("user"))
    job["updated_at"] = time.time()      # heartbeat: a job whose record stops moving is stuck, and says so by its age
    with _lock:
        folder = Path(job["dir"])
        text = None
        for _ in range(5):
            try:
                text = json.dumps(job, indent=1)
                break
            except RuntimeError:                     # changed mid-dump by another thread
                time.sleep(0.05)
        if text is None:
            return
        tmp = folder / "job.json.tmp"
        tmp.write_text(text, encoding="utf-8")
        _put_in_place(tmp, folder / "job.json")


def _put_in_place(tmp: Path, target: Path):
    """Move the freshly written job.json over the old one.

    Windows refuses this for a moment whenever anything else has the old
    file open (a virus scanner, the search indexer, another part of the
    app reading it), and a download saves many times a second, so it
    happens. Retried a few times, then written in place, then given up
    on: a skipped save must never stop the video.
    """
    for attempt in range(8):
        try:
            tmp.replace(target)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    try:
        target.write_text(tmp.read_text(encoding="utf-8"), encoding="utf-8")
        tmp.unlink(missing_ok=True)
    except OSError:
        pass


class Cancelled(Exception):
    """The owner cancelled this video: its work stops at the next step."""


def _set(job, **kw):
    """Update a job and save it. Once cancellation is asked for, the next
    update raises Cancelled instead, which is how work in flight learns
    to stop; only the final word (``_final``, the cancellation itself)
    goes through. Status changes are not exempt: a worker finishing a
    moment after the cancel must not overwrite "Cancelled" with "Done"."""
    if job.get("cancel_asked") and not kw.get("_final"):
        raise Cancelled()
    kw.pop("_final", None)
    with _lock:
        job.update(kw)
    save(job)


CANCELLED = "Cancelled by you."


def cancel(job) -> dict:
    """Stop a video that is waiting or being made. Clips already finished
    are kept; the rest are dropped, not shown as failures."""
    if job.get("kind") == "live" or job.get("status") not in ("queued", "running"):
        raise ValueError("Only a video that is still being made can be cancelled.")
    job["cancel_asked"] = True
    _q.remove(job["id"])      # waiting in line? out of the line, never started
    for clip in job["clips"]:
        if clip.get("status") in ("queued", "rendering"):
            clip.update(status="dropped", error=None)
    _set(job, status="error", error=CANCELLED, stage="Cancelled", _final=True)
    return job


# ------------------------------------------------------------- loading at start
def _remap(path, folder: Path):
    """A path saved before data moved (or on another machine): find the
    file by name in the folder it should be in now."""
    if path and not Path(path).exists():
        candidate = folder / Path(str(path).replace("\\", "/")).name
        if candidate.exists():
            return str(candidate)
    return path


def _load_file(f: Path, uid: str):
    """One saved job back into memory, repaired for whatever interrupted it.

    Work that was mid-flight when the server stopped is queued again from
    the last finished part; a clip that cannot be finished from what is
    on disk says so, with the way to re-make it, instead of sitting in a
    state that never moves.
    """
    try:
        job = json.loads(f.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - one unreadable record must not stop the rest loading
        return
    for clip in job.get("clips") or []:
        # Cancelled before that was handled properly: unfinished clips were
        # left as errors; they are simply not shown.
        if clip.get("status") == "error" and clip.get("error") == "Cancelled.":
            clip.update(status="dropped", error=None)
    job.update(dir=str(f.parent), user=uid)
    job.setdefault("kind", "video")
    job.setdefault("creator", None)
    job.setdefault("options", {}).setdefault("captions", True)
    if job.get("source_path"):
        job["source_path"] = _remap(job["source_path"], f.parent)
    if (job.get("source") or {}).get("path"):
        job["source"]["path"] = _remap(job["source"]["path"], f.parent)
    if job.get("status") in ("queued", "running") and job.get("kind") != "live":
        job.update(status="queued", stage="Picking up where it stopped", error=None, resume=True)
    if job.get("status") == "live":
        from . import capture
        if capture.running(job["id"]):
            job["attach"] = True        # the recorder kept going through the update
        else:
            job.update(status="done", stage="Recording paused by a server update", was_live=True)
    buffered = job.get("kind") == "live" and any((f.parent / "buffer").glob("*.ts"))
    for clip in job.get("clips", []):
        clip.setdefault("captions", job["options"]["captions"])
        if clip.get("src"):
            clip["src"] = _remap(clip["src"], f.parent / "clips")
        if clip.get("status") not in ("rendering", "queued"):
            continue
        if job.get("attach") or job.get("resume"):
            clip["status"] = "queued"   # the recording / video carries on and finishes it
        elif buffered and not clip.get("src"):
            clip["status"] = "queued"   # the stream is still on disk: live recovery finishes it
            job["recover"] = True
        elif job.get("kind") != "live" and (f.parent / "words.json").is_file():
            clip["status"] = "queued"   # a single clip being re-made: start() makes it again
            job.setdefault("remake", []).append(clip["id"])
        else:
            clip.update(status="error",
                        error="Interrupted by a restart. Open it and press Save and re-make.")
    _jobs[job["id"]] = job
    _by_user.setdefault(uid, {})[job["id"]] = job


def load_user(uid: str):
    folder = config.USERS_DIR / uid
    for f in list((folder / "jobs").glob("*/job.json")) + list((folder / "creators").glob("*/*/*/job.json")):
        _load_file(f, uid)


def load_all():
    for folder in config.USERS_DIR.iterdir():
        if folder.is_dir():
            load_user(folder.name)


# ------------------------------------------------------------------- looking up
def all_jobs() -> list:
    """Every user's jobs. Only for background work; never send to a browser."""
    with _lock:
        return list(_jobs.values())


def list_jobs():
    """The current user's jobs, newest first (copies: the page reads them)."""
    mine = _by_user.get(ctx.uid(), {})
    with _lock:
        return sorted((dict(j) for j in mine.values()), key=lambda j: -j["created"])


def get(jid):
    """The job, only if it belongs to whoever this code is running for."""
    job = _jobs.get(jid)
    return job if job and job["user"] == ctx.uid() else None


def busy_count() -> int:
    """How many of the current user's videos are waiting or being made."""
    mine = list(_by_user.get(ctx.uid(), {}).values())
    return sum(1 for j in mine if j["kind"] == "video" and j["status"] in ("queued", "running"))


def waiting_total() -> int:
    return sum(1 for j in list(_jobs.values()) if j["kind"] == "video" and j["status"] == "queued")


def queue_epoch() -> int:
    return _q.epoch


def running_now() -> int:
    return _q.running


# --------------------------------------------------------------------- creating
def _base_options(creator_row, campaign_row, camp):
    """The settings a new job starts from, before its own choices: the
    campaign's result rules where there are any, else the creator's, else
    the plain defaults."""
    shared = ("max_clips", "min_len", "max_len", "style", "layout")
    if creator_row:
        settings = creators.settings_for(creator_row, camp)
        base = dict(DEFAULTS)
        base.update({k: settings[k] for k in shared + ("captions", "lang") if k in settings})
        base["hook_text"] = creators.clean_hook(settings.get("hook_text"))
        base["description_text"] = creators.clean_description(settings.get("description_text"))
        if settings.get("focus"):
            base["focus"] = settings["focus"]
        return base
    base = dict(DEFAULTS)
    if camp and campaign_row:               # no streamer: the campaign's own rules still apply
        rules = campaign_row["rules"]
        base.update({k: rules[k] for k in shared if k in rules})
        if rules.get("focus"):
            base["focus"] = rules["focus"]
    return base


def create(source: dict, options: dict, enqueue=True, creator=None, kind="video") -> dict:
    """A new job: its folder, its settings settled, and (unless the caller
    still has a file to put in place) its place in line."""
    jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:10]
    creator_row = creators.get(creator) if creator else None
    asked = creators.campaign(creator_row, (options or {}).get("campaign"))
    # The campaign this video is clipped for: one named and ready, else the
    # creator's campaign in use, else none.
    if asked and asked.get("ready", True):
        camp = (options or {}).get("campaign") or ""
    else:
        camp = (creator_row or {}).get("campaign_use", "") or ""
    if creator_row:
        folder = creators.root(creator_row["id"]) / ("live" if kind == "live" else "videos") / jid
    else:
        folder, creator = config.user_dir(ctx.uid()) / "jobs" / jid, None
    base = _base_options(creator_row, asked, camp)
    if creator_row:                          # the streamer's caption language, unless overridden below
        base["cap_lang"] = creator_row.get("cap_lang") or ""
    # Options are checked before the folder is made: a refused video
    # must not leave an empty folder behind each time it is refused.
    picked = clean_options(options)
    opts = {**base, **picked}
    # The look of its clips: the template picked for this video, else the
    # streamer's, else the account's default. On Auto the AI picks a
    # ready-made look from a picture of the video when it starts; until
    # then (and if that fails) the usual look stands.
    auto = opts.get("template") == templates.AUTO_ID
    opts["template"], opts["look"] = templates.pick(None if auto else opts.get("template"), creator_row)
    if auto:
        opts.update(template=templates.AUTO_ID, auto_style=True, auto_q="quality" not in picked)
    if picked.get("layout") and not picked.get("template"):
        opts["look"] = {**opts["look"], "layout": picked["layout"]}   # a layout chosen for this video wins
    opts["layout"] = opts["look"]["layout"]
    if "quality" not in picked:              # as sharp as what the style shows needs
        opts["quality"] = render.needed_height(opts["look"], (creator_row or {}).get("cam"))
    if opts.get("auto_len"):
        opts["min_len"], opts["max_len"] = AUTO_LEN
    if opts["min_len"] >= opts["max_len"]:
        opts["min_len"] = max(5, opts["max_len"] - 5)
    job = {"id": jid, "user": ctx.uid(), "kind": kind, "creator": creator, "dir": str(folder),
           "created": time.time(), "source": source, "options": opts,
           "status": "queued", "stage": "Waiting", "progress": 0.0,
           "title": source.get("name", ""), "uploader": "", "duration": 0,
           "clips": [], "error": None, "ai": {}, "campaign": camp}
    folder.mkdir(parents=True)
    with _lock:
        _jobs[jid] = job
        _by_user.setdefault(job["user"], {})[jid] = job
    save(job)
    if enqueue:
        _q.put(("job", jid, None), user=job["user"])
    return job


def enqueue(job):
    """Put a created (or re-asked) job in line, saving it first. A re-ask
    ("Clip anyway" after a cancel) is a fresh ask, so an old cancellation
    no longer applies to it."""
    job.pop("cancel_asked", None)
    save(job)
    _q.put(("job", job["id"], None), user=job["user"])


def submit(fn):
    """Run a heavy small task (a render, a cleanup) on a worker, in order,
    ahead of waiting videos."""
    _q.put(("fn", ctx.bind(fn), None))


def submit_live(fn):
    """Live-stream renders and cleanups: their own workers, so a long
    video can never hold a live clip up."""
    _live_q.put(ctx.bind(fn))


def _live_worker():
    while True:
        fn = _live_q.get()
        try:
            fn()
        except Exception:  # noqa: BLE001 - one live task failing must not kill the worker
            traceback.print_exc()


def delete(jid):
    """Forget a job and remove its folder. True when there was one."""
    with _lock:
        job = _jobs.pop(jid, None)
        if job:
            _by_user.get(job["user"], {}).pop(jid, None)
    if job:
        ctx.bump(job["user"])
        shutil.rmtree(job["dir"], ignore_errors=True)
    return bool(job)


# ------------------------------------------------------------------ clip edits
def _tags(v) -> list:
    """Hashtags as plain words: no '#', no punctuation, no repeats, at most 30."""
    raw = v if isinstance(v, list) else str(v or "").replace(",", " ").split()
    out, seen = [], set()
    for tag in raw:
        tag = re.sub(r"[^\w]", "", str(tag).lstrip("#"))[:40]
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            out.append(tag)
    return out[:30]


def _clip(job, cid):
    return next(c for c in job["clips"] if c["id"] == cid)


def _sidecar(job, clip, fields):
    """The small JSON copy that sits next to a clip's video file."""
    folder = Path(job["dir"]) / "clips"
    if folder.is_dir():
        (folder / f"{clip['id']}.json").write_text(
            json.dumps({k: clip.get(k) for k in fields}, indent=1), encoding="utf-8")


def update_text(jid, cid, changes: dict):
    """The post text only (title, description, hashtags, and the editor's
    unsaved draft): saved straight away, the video is not made again."""
    job = _jobs[jid]
    clip = _clip(job, cid)
    for key, limit in (("title", 100), ("description", 2000)):
        if key in changes:
            clip[key] = str(changes[key] or "")[:limit]
    if "hashtags" in changes:
        clip["hashtags"] = _tags(changes["hashtags"])
    if "draft" in changes:
        draft = changes["draft"] if isinstance(changes["draft"], dict) else {}
        keep = {}
        for key in ("hook", "style", "layout", "template"):
            if key in draft:
                keep[key] = str(draft[key])[:60 if key == "hook" else 20]
        for key in ("start", "end"):
            if key in draft:
                try:
                    seconds = round(float(draft[key]), 2)
                except (TypeError, ValueError, OverflowError):
                    continue
                if math.isfinite(seconds) and seconds >= 0:
                    keep[key] = seconds
        if keep:
            clip["draft"] = keep
        else:
            clip.pop("draft", None)
    save(job)
    _sidecar(job, clip, ("title", "description", "hashtags", "hook", "start", "end", "score"))
    return clip


def copy_clip(jid, cid, changes: dict):
    """A new clip from this one, with the changes: the original and where
    it was posted stay as they are. If the copy cannot be queued, it is
    taken back out again rather than left half-made."""
    job = _jobs[jid]
    clip = _clip(job, cid)
    n = 2
    taken = {c["id"] for c in job["clips"]}
    while f"{cid}-{n}" in taken:
        n += 1
    new = {k: v for k, v in clip.items() if k not in ("posts", "file", "cover", "made_at")}
    # Its version carries on: no second listen, no auto-post.
    new.update(id=f"{cid}-{n}", status="queued", error=None, asked=True)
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
    """A style was changed, deleted or made the default: work still in
    progress makes its not-yet-made clips with the style as it is now
    (the clip's own template, else the streamer's or the default). Clips
    already made keep their look, and an Auto video keeps the look the
    AI picked for it."""
    for row in list_jobs():
        if row.get("status") not in ("queued", "running", "live"):
            continue
        job = _jobs.get(row["id"])
        if not job:
            continue
        creator_row = creators.get(job["creator"]) if job.get("creator") else None
        changed = False

        def refresh(holder):
            """Point one look-holder at the current style; True if it moved."""
            if not holder.get("look"):
                return False
            tid, look = templates.pick(
                holder.get("template") if templates.get(holder.get("template")) else None, creator_row)
            if look == holder["look"]:
                return False
            holder.update(template=tid, look=look, layout=look["layout"])
            return True

        opts = job.get("options") or {}
        if not opts.get("auto_style"):
            changed = refresh(opts) or changed
        for clip in job.get("clips") or []:
            if clip.get("status") == "queued":
                changed = refresh(clip) or changed
        if changed:
            save(job)


def request_render(jid, cid, changes: dict):
    """Re-make one clip with these changes. Everything is checked before
    anything is touched, so a refused change leaves the clip as it was;
    then it joins the quick line, ahead of whole videos."""
    job = _jobs[jid]
    clip = _clip(job, cid)
    new = dict(clip)
    if "captions" in changes:
        new.update(clean_options({"captions": changes["captions"]}))
    for key in ("start", "end"):
        if key in changes:
            new[key] = round(_number(changes[key], "Those times aren't valid."), 2)
    if "src_offset" in clip:
        # A live clip can only move inside the saved piece of stream.
        new["start"] = max(new["start"], clip["src_offset"])
        new["end"] = min(new["end"], clip["src_end"])
    if not (math.isfinite(new["start"]) and math.isfinite(new["end"])) or new["start"] < 0:
        raise ValueError("Those times aren't valid.")
    if "src_offset" in clip and new["end"] - new["start"] < 3 and "start" not in changes and "end" not in changes:
        raise ValueError("This moment was not in the saved part of the stream, so it can't be made again.")
    if not 3 <= new["end"] - new["start"] <= 10800:
        raise ValueError("A clip can be 3 seconds to 3 hours long.")
    for key in ("hook", "title", "description", "style", "layout"):
        if key in changes:
            new[key] = str(changes[key])[:{"hook": 60, "title": 100, "description": 2000}.get(key, 20)]
    if changes.get("template"):
        template = templates.get(str(changes["template"])[:12])
        if not template:
            raise ValueError("That style isn't there any more. Pick another one.")
        new.update(template=template["id"], look=templates.clean_look(template["look"]),
                   layout=template["look"]["layout"])
    elif "style" in changes or "layout" in changes:
        new.pop("look", None)               # the old caption-style/layout choices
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
        from . import clipstudio            # the Studio's work kept, moved for the new start
        clip["studio"] = clipstudio.shift(clip, clip["start"] - old_start, clip["end"] - clip["start"])
    studio = clip.get("studio") or {}
    if "hook" in changes and studio.get("over"):
        studio["hook"] = {**(studio.get("hook") or {}), "text": clip.get("hook") or ""}
    save(job)
    _q.put(("clip", jid, cid))


def clean_hashtags(v) -> list:
    """Hashtags typed by a person ("#funny gaming") or sent by the page as
    a list: plain words, at most 8."""
    if isinstance(v, str):
        v = v.split()
    if not isinstance(v, list):
        raise ValueError("Hashtags must be words separated by spaces.")
    tags = [re.sub(r"\W", "", str(h))[:30] for h in v[:50] if isinstance(h, (str, int))]
    return [t for t in tags if t][:8]


def save_post_text(job, clip, changes: dict):
    """Change a clip's title, description and hashtags without making it
    again. Posting reads them from the clip when it uploads, so the next
    post (or one still waiting) uses the new text."""
    text = {k: str(changes[k] or "")[:{"title": 100, "description": 2000}[k]]
            for k in ("title", "description") if k in changes}
    if "hashtags" in changes:
        text["hashtags"] = clean_hashtags(changes["hashtags"])
    if clip.get("hashtags_in_description") and not clip.get("fixed_description") and text:
        # This clip's description ends with its hashtags and posting does
        # not add them again, so it is put back together: the words, then
        # one line of tags.
        words = hashtags._TAG_IN_TEXT.sub("", text.get("description", clip.get("description") or "")).strip()
        line = " ".join("#" + t for t in text.get("hashtags", clip.get("hashtags") or []))
        text["description"] = ((words + "\n\n" + line).strip() if words else line)[:2000]
    with _lock:
        clip.update(text)
    save(job)
    side = Path(job["dir"]) / "clips" / f"{clip['id']}.json"
    try:
        if side.is_file():
            side.write_text(json.dumps({**json.loads(side.read_text(encoding="utf-8")), **text}, indent=1),
                            encoding="utf-8")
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


# ------------------------------------------------------- hearing a decided clip
# Seconds of sound the AI hears either side of a decided clip, to find where
# it really starts and ends. More after: what a moment builds up to (the
# lift, the reveal, the punchline) often comes just after the first cut.
HEAR_BEFORE, HEAR_AFTER = 8, 20


def _clip_sound(src: Path, a: float, b: float) -> tuple:
    """This stretch of a file's sound, two ways: small and compressed for
    the AI, and 16 kHz samples for finding quiet moments."""
    import tempfile
    a, b = max(0.0, float(a)), float(b)
    if b <= a:
        raise ValueError(f"Invalid clip audio range: start ({a:.2f}s) must be before end ({b:.2f}s).")
    with tempfile.TemporaryDirectory(prefix="pc-listen-") as tmp:
        wav, small = Path(tmp) / "a.wav", Path(tmp) / "a.ogg"
        media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.2f}", "-t", f"{b - a:.2f}", "-i", str(src),
                   "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])
        pcm = media.load_audio(wav)
        try:
            media.run(["ffmpeg", "-y", "-v", "error", "-i", str(wav), "-c:a", "libopus", "-b:a", "24k",
                       "-application", "voip", str(small)])
            return (small.read_bytes(), "audio/ogg"), pcm
        except Exception:  # noqa: BLE001 - no Opus in this ffmpeg: the plain sound, larger but the same
            return (wav.read_bytes(), "audio/wav"), pcm


def shows(job, clip) -> tuple:
    """(captions, heading): what this clip's style draws on it. Only these
    are asked of the AI, so a style without them costs nothing for them."""
    look = clip.get("look") if isinstance(clip.get("look"), dict) else (job.get("options") or {}).get("look")
    if not isinstance(look, dict):
        return True, True
    return ((look.get("cap") or {}).get("show", True) is not False,
            (look.get("hook") or {}).get("show", True) is not False)


def _listen(job, clip, src: Path, off: float, words: list):
    """A decided clip, heard by the AI once: it moves the start and end
    onto sentence boundaries and writes the captions from the sound.
    Sets ``clip["heard"]`` (its words on the video's clock) and the new
    start and end."""
    lo = clip.get("src_offset", 0.0) if clip.get("src") else 0.0
    hi = clip.get("src_end") or job.get("duration") or clip["end"]
    a = max(lo, clip["start"] - HEAR_BEFORE)
    b = min(hi, clip["end"] + HEAR_AFTER)
    if b - a < 3 or b - a > 240:
        return
    sound, pcm = _clip_sound(src, a - off, b - off)
    opts = job.get("options") or {}
    caps, head = shows(job, clip)
    caps = caps and clip.get("captions", True)       # captions off: no words asked for
    # The words' timing comes from the local model run on this very sound,
    # so it matches the video exactly; a recording's transcript can sit
    # seconds away when its clocks have slipped.
    try:
        local = transcribe.transcribe(pcm, lang=_speech(job))
    except Exception:  # noqa: BLE001 - fall back to the transcript the clip was found with
        local = [dict(w, s=w["s"] - a, e=w["e"] - a) for w in words if a <= w["s"] <= b]
    got = brain.listen(sound, pcm, b - a, clip["start"] - a, clip["end"] - a,
                       int(opts.get("min_len", 15)), int(opts.get("max_len", 60)), local,
                       near=bool(clip.get("asked")), title=job.get("title") or "",
                       why=clip.get("reason") or "", hook=clip.get("hook") or "",
                       retime=(lambda lang: brain.word_times(sound, lang)) if caps else None,
                       spoken=job.get("lang") or "", heading=head)
    if caps:
        try:        # last pass: misheard words fixed from what is being talked about
            talk = " ".join(w["w"] for w in words if clip["start"] - 150 <= w["s"] < clip["start"])
            got["words"] = brain.fix_heard(got["words"], talk, job.get("title") or "")
        except Exception:  # noqa: BLE001 - the words as heard
            pass
    if got.get("hook") and head and not opts.get("hook_text"):
        clip.update(hook=got["hook"], first_hook=clip.get("hook") or "")
    heard = {"a": round(a + got["start"], 2), "b": round(a + got["end"], 2), "lang": got["lang"],
             "words": [dict(w, s=round(w["s"] + a, 2), e=round(w["e"] + a, 2)) for w in got["words"]]}
    if not caps:
        heard["raw"] = True                  # not proofread: done if captions are turned on later
    clip.update(start=round(a + got["start"], 2), end=round(a + got["end"], 2), heard=heard)


def can_listen() -> bool:
    """May a decided clip be heard by the AI? That sends the clip's sound,
    which only Gemini takes; with any other provider the clip is made
    with the local speech-to-text words, as they are."""
    try:
        return bool(config.LISTEN and ai.ready() and ai.provider() == "gemini")
    except Exception:  # noqa: BLE001
        return False


def _speech(job) -> str:
    """The language spoken, for the local speech model: what the source
    says was spoken when its model is here, else the language chosen for
    the video (English unless another was chosen)."""
    said = str(job.get("lang") or "").lower().split("-")[0]
    if fetch_model.known(said) and (said == fetch_model.DEFAULT or fetch_model.ready(said)):
        return said
    chosen = str((job.get("options") or {}).get("lang") or "").lower()
    return chosen if fetch_model.known(chosen) else fetch_model.DEFAULT


def _cam_box(job, who, src):
    """Where the streamer's cam is in this video: their own (found once,
    or set by hand), else found here and kept on the job and the streamer.
    None when there is no separate cam to cut out."""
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
    """Files from this streamer's newest videos and recordings, to look
    for their cam in."""
    out = []
    for job in list_jobs():
        if job.get("creator") != creator_id:
            continue
        candidates = [job.get("source_path")] + [c.get("src") for c in reversed(job.get("clips") or [])]
        buffer = Path(job["dir"]) / "buffer"
        if buffer.is_dir():
            candidates += [str(p) for p in sorted(buffer.glob("*.ts"))[-limit:]]
        for path in candidates:
            if path and Path(path).is_file() and path not in out:
                out.append(path)
        if len(out) >= limit:
            break
    return out[:limit]


# ------------------------------------------------------------- quick re-trims
TRIM_ROOM = float(config.env("CLIPVAULT_STUDIO_TRIM_ROOM", "10"))   # seconds drawn either side of a clip


def _draw_key(job, clip) -> str:
    """Everything a clip's drawing depends on besides its start and end:
    while this is unchanged, a re-trim inside its wider drawing needs
    nothing drawn again."""
    opts = job.get("options") or {}
    who = creators.get(job["creator"]) if job.get("creator") else None
    extras = creators.clip_extras(who, job.get("campaign")) if (who or job.get("campaign")) else None
    cap_lang = ((who or {}).get("cap_lang") if job.get("kind") == "live" else opts.get("cap_lang")) or ""
    parts = [clip.get(k) for k in ("look", "style", "layout", "template", "hook", "captions", "highlight_words")]
    return json.dumps(parts + [cap_lang, extras], sort_keys=True, default=str)


def can_cut(job, clip) -> bool:
    """A re-trim that needs nothing drawn again: only the start or end
    moved, inside the clip's wider drawing."""
    full = clip.get("full") or {}
    return bool(full and clip.get("version") and full.get("key") == _draw_key(job, clip)
                and (Path(job["dir"]) / "clips" / full["file"]).is_file()
                and full["a"] - 0.05 <= clip["start"] < clip["end"] <= full["b"] + 0.05)


def _cut_from_full(job, clip):
    folder = Path(job["dir"]) / "clips"
    full = clip["full"]
    meta = {"title": clip.get("title") or "", "description": clip.get("description") or "",
            "comment": clip.get("description") or ""}
    out = render.cut_clip(folder / full["file"], folder, clip["id"],
                          clip["start"] - full["at"], clip["end"] - full["at"], meta)
    clip.update(out, status="done", version=clip.get("version", 0) + 1, error=None)
    _sidecar(job, clip, ("title", "description", "hashtags", "hook", "start", "end", "score"))


def render_one(job, clip, words):
    """Make the clip; then, when it was edited in the Studio, put that
    work back on it. A Studio failure never unmakes the clip."""
    try:
        _render_one(job, clip, words)
    finally:
        clip.pop("hook_y", None)
        clip.pop("cap_y", None)
    if clip.get("status") != "done":
        return
    from . import clipstudio
    try:
        if clipstudio.has_work(clip):
            _studio_layer(job, clip)
            clipstudio.apply(job, clip, fresh=True)
        else:
            clipstudio.base(job, clip).unlink(missing_ok=True)
    except Exception as e:  # noqa: BLE001 - the clip itself is made; Studio work can be saved again
        traceback.print_exc()
        clip["studio_error"] = safe.friendly(e, 300)
    save(job)


# ------------------------------------------------------------------ the Studio
_layering, _layer_lock = set(), threading.Lock()
_LAYER_SLOTS = threading.BoundedSemaphore(2)


def _clip_of(jid, cid):
    job = _jobs.get(jid)
    return job, next((c for c in (job or {}).get("clips", []) if c["id"] == cid), None)


def layer_key(clip):
    """What the Studio's raw layer depends on: the clip's moment and its
    picture (not its captions or heading)."""
    look = clip.get("look") if isinstance(clip.get("look"), dict) else {}
    picture = {k: look.get(k) for k in ("layout", "cam", "cam_src", "cam_style", "game_src", "video")}
    return [round(clip["start"], 2), round(clip["end"], 2), clip.get("template"),
            json.dumps(picture, sort_keys=True), "L2"]


def layers_ready(job, clip) -> bool:
    layers = clip.get("layers") or {}
    return bool(layers.get("file")) and layers.get("key") == layer_key(clip) \
        and (Path(job["dir"]) / "clips" / layers["file"]).is_file()


def _drawn_words(job, clip) -> list:
    """The caption words on a made clip, on the video's clock: translated,
    heard or tidied, wherever they were kept."""
    a, b = clip["start"], clip["end"]

    def inside(words):
        return [w for w in words if a - 0.3 <= w["s"] < b]

    span = [round(a, 2), round(b, 2), "en2"]
    trans_for = clip.get("trans_for") or []
    if clip.get("trans_words") and trans_for[:2] == span[:2]:
        return inside(clip["trans_words"])
    heard = clip.get("heard")
    if heard and heard["a"] - 0.5 <= a and b <= heard["b"] + 0.5:
        return inside(heard["words"])
    if clip.get("fixed_words") and clip.get("fixed_for") == span:
        return inside(clip["fixed_words"])
    words_file = Path(job["dir"]) / "words.json"
    return inside(json.loads(words_file.read_text(encoding="utf-8"))) if words_file.is_file() else []


def caption_words(job, clip) -> list:
    """The clip's caption words on the clip's own clock (0 = its first
    frame), as they were drawn: translated words as translated, Hindi or
    Urdu speech in Roman letters. For the captions (.srt) download.
    A damaged transcript gives no words, never an error."""
    try:
        words = _drawn_words(job, clip)
    except Exception:  # noqa: BLE001 - a broken words file means no captions to give
        return []
    trans_for = clip.get("trans_for") or []
    if trans_for[-1:] not in (["ur"], ["hi"]):
        try:
            words = roman.words(words)
        except Exception:  # noqa: BLE001 - the words as they are
            pass
    start = float(clip.get("start") or 0)
    out = []
    for w in words:
        try:
            text = str(w.get("w") or "").strip()
            s, e = float(w["s"]) - start, float(w["e"]) - start
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
        if text and e > 0:
            out.append({"w": text, "s": round(max(0.0, s), 3), "e": round(max(e, s + 0.05), 3)})
    out = sorted(out, key=lambda w: w["s"])
    # Cuts taken out of the finished clip (Tighten, or the Studio's own
    # cuts) move every later word earlier; the words follow, so the
    # .srt and the export pack stay with the speech. A tightened clip
    # carries its exact remapped words, used while its cuts are the
    # ones that were reviewed.
    from . import tighten
    meta = clip.get("tighten") or {}
    cuts = (clip.get("studio") or {}).get("cuts") or []
    if clip.get("tighten_words") and cuts == meta.get("cuts"):
        return [dict(w) for w in clip["tighten_words"]]
    return tighten.remap_words(out, cuts)


def _draw_layer(job, clip, progress=lambda p: None):
    """The clip's plain picture (no captions, heading or campaign extras),
    kept as ``<id>-raw.mp4`` for the Studio to draw over, with the words
    and the places the captions and heading go."""
    folder = Path(job["dir"]) / "clips"
    off = clip.get("src_offset", 0.0)
    src = Path(clip["src"]) if clip.get("src") else Path(job.get("source_path") or "")
    if not src.is_file():
        raise RuntimeError("The original video is no longer kept, so this clip's captions and heading can't be edited.")
    if isinstance(clip.get("look"), dict):
        look = templates.clean_look(clip["look"])
    else:
        look = templates.legacy(clip.get("style") if clip.get("style") in render.STYLES else "bounce",
                                clip.get("layout") if clip.get("layout") in render.LAYOUTS else "blur")
    plain = {**look, "cap": {**look["cap"], "show": False},
             "hook": {**look["hook"], "show": False}, "frame": None}
    a, b = max(0.0, clip["start"] - off), clip["end"] - off
    local = dict(clip, start=a, end=b, hook="", look=plain, title="", description="")
    extras = {}
    if look.get("cam"):
        who = creators.get(job["creator"]) if job.get("creator") else None
        box = look.get("cam_src") or _cam_box(job, who, src)
        if box:
            extras["cam"] = box
    info = media.probe(src)
    progress(0.15)
    name = f"{clip['id']}-rawdraw"
    out = render.render_clip(src, folder, name, local, [], info["width"], info["height"], extras)
    raw_file = folder / f"{clip['id']}-raw.mp4"
    (folder / out["file"]).replace(raw_file)
    for suffix in (".jpg", ".ass"):
        (folder / f"{name}{suffix}").unlink(missing_ok=True)
    words = _drawn_words(job, clip)
    text = " ".join(w["w"] for w in words)
    script = render.script_of(text) if text and hasattr(render, "script_of") else ""
    trans_for = clip.get("trans_for") or []
    if trans_for[-1:] in (["ur"], ["hi"]):
        script = trans_for[-1]
    else:
        words = roman.words(words)
        script = "" if script in ("hi", "ur") else script
    start = clip["start"]
    clip["layers"] = {"file": raw_file.name, "key": layer_key(clip),
                      "hook_y": out.get("hook_y"), "cap_y": out.get("cap_y"), "script": script,
                      "words": [{"w": w["w"], "s": round(max(0.0, w["s"] - start), 3),
                                 "e": round(w["e"] - start, 3)} for w in words]}


def request_layers(jid, cid) -> str:
    """The Studio's layers for a clip: "ready", "making" (in the
    background), or "no" (nothing to make them from). Asking twice while
    they are being made is the same ask, not a second job."""
    job, clip = _clip_of(jid, cid)
    if not clip or clip.get("status") != "done":
        return "no"
    if layers_ready(job, clip):
        return "ready"
    have_source = (clip.get("src") and Path(clip["src"]).is_file()) or \
        (job.get("source_path") and Path(job["source_path"]).is_file())
    if not have_source:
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
                _draw_layer(job, clip,
                            lambda p: clip.__setitem__("layer_prog", {"p": p, "step": "Drawing the video"}))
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
    """What the Studio draws its caption and heading layers from: the
    words, and where they and the heading go."""
    job, clip = _clip_of(jid, cid)
    layers = (clip or {}).get("layers") or {}
    extras = campaign_extras(job)
    logo = extras.get("logo") if extras.get("logo") and Path(extras["logo"].get("path", "")).is_file() else None
    campaign = {}
    if logo:
        campaign["logo"] = {"pos": logo.get("pos"), "size": logo.get("size"), "box": logo.get("box"),
                            "ext": Path(logo["path"]).suffix.lower()}
    if extras.get("note"):
        campaign.update(note=extras["note"], note_box=extras.get("note_box"))
    return {"file": layers.get("file"), "hook_y": layers.get("hook_y"), "cap_y": layers.get("cap_y"),
            "words": layers.get("words") or [], "words_made": layers.get("words") or [],
            "hook_edit": {}, "campaign": campaign}


def studio_look(clip, lay) -> bool:
    """The captions' and heading's look as set in the Studio, kept on the
    clip. True when it changed."""
    if not isinstance(clip.get("look"), dict) or not isinstance(lay, dict):
        return False
    if not any(k in lay for k in ("cap", "hook_style", "frame", "game_src")):
        return False
    current = templates.clean_look(clip["look"])
    merged = {**current,
              "cap": {**current["cap"], **(lay.get("cap") or {})},
              "hook": {**current["hook"], **(lay.get("hook_style") or {})}}
    for key in ("frame", "game_src"):
        if key in lay:
            merged[key] = lay[key]
    new_look = templates.clean_look(merged)
    if new_look == current:
        return False
    clip["look"] = new_look
    return True


def _studio_layer(job, clip):
    """The plain picture, made first when the Studio draws over it and it
    isn't there (or is out of date)."""
    if (clip.get("studio") or {}).get("over") and not layers_ready(job, clip):
        _draw_layer(job, clip)


def studio_export(jid, cid, settings):
    """The Studio's settings kept on the clip and drawn onto it, in the
    background; the clip says "rendering" until it is done again."""
    job, clip = _clip_of(jid, cid)
    if not clip:
        raise ValueError("That clip isn't there any more.")
    from . import clipstudio
    studio = {k: v for k, v in (clip.get("studio") or {}).items() if k not in clipstudio.SETTINGS}
    studio.update(clipstudio.clean(settings, clip))
    clip["studio"] = studio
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


# ------------------------------------------------- tighten: pauses & fillers
def _finished_file(job, clip) -> Path:
    """The made clip's file, or a plain refusal. Tighten works on the
    finished clip the person is looking at, never on the source."""
    if clip.get("status") != "done" or not clip.get("file"):
        raise ValueError("This clip is still being made. Try again when it has finished.")
    path = Path(job["dir"]) / "clips" / clip["file"]
    if not path.is_file():
        raise ValueError("This clip's file isn't there any more. Make it again first.")
    return path


def tighten_look(jid, cid, options) -> dict:
    """Proposed pause/filler cuts for one finished clip. Nothing is
    changed: the person reviews the list and ticks what to take."""
    from . import tighten
    job, clip = _clip_of(jid, cid)
    if not clip:
        raise ValueError("That clip isn't there any more.")
    path = _finished_file(job, clip)
    try:
        duration = float(media.probe(path)["duration"])
    except Exception:  # noqa: BLE001 - fall back to the clip's own span
        duration = float(clip.get("end", 0)) - float(clip.get("start", 0))
    if duration < 1:
        raise ValueError("This clip is too short to tighten.")
    return tighten.look(path, duration, caption_words(job, clip), options)


def tighten_clip(jid, cid, options, ids) -> dict:
    """Make a tightened copy of a clip from the cuts the person ticked.

    The cuts are looked for again here and matched by id, so only cuts
    the server itself proposed can be applied. The original clip and
    its file stay exactly as they are; the copy is rendered through
    the Studio's own cuts machinery (``clipstudio.apply``) from a copy
    of the finished clip, which is kept as its plain base -- so the
    cuts can be revised or taken off in the Studio afterwards, and
    the burned-in captions move with the frames they sit on.
    """
    from . import clipstudio, tighten
    job, clip = _clip_of(jid, cid)
    if not clip:
        raise ValueError("That clip isn't there any more.")
    path = _finished_file(job, clip)
    proposal = tighten_look(jid, cid, options)
    picked = tighten.chosen(proposal["cuts"], ids)
    if not picked:
        raise ValueError("Tick at least one cut to take, then press Make tightened clip.")
    duration = proposal["duration"]
    saved = round(sum(c["dur"] for c in picked), 3)
    if duration - saved < 1:
        raise ValueError("Those cuts would leave almost nothing of the clip. "
                         "Untick a few and try again.")
    pairs = [[c["start"], c["end"]] for c in picked]

    n = 2
    taken = {c["id"] for c in job["clips"]}
    while f"{cid}-{n}" in taken:
        n += 1
    new = json.loads(json.dumps(
        {k: v for k, v in clip.items()
         if k not in ("posts", "file", "cover", "made_at", "layers",
                      "layer_prog", "studio_error", "draft", "tighten",
                      "tighten_words")}))
    title = (clip.get("title") or "").strip()
    new.update(
        id=f"{cid}-{n}", status="rendering", error=None, asked=True,
        title=(title + " (tightened)")[:100] if title else title,
        file=f"{cid}-{n}.mp4", cover=f"{cid}-{n}.jpg",
        version=clip.get("version", 0) + 1,
        studio={"cuts": pairs},
        tighten={"from": cid, "saved": saved, "cuts": pairs},
        tighten_words=tighten.remap_words(caption_words(job, clip), picked),
    )
    job["clips"].insert(job["clips"].index(clip) + 1, new)
    save(job)

    def work():
        with ctx.as_user(job["user"]):
            try:
                with _LAYER_SLOTS:
                    # The finished clip becomes the copy's plain base;
                    # the original's file is only ever read.
                    shutil.copyfile(path, clipstudio.base(job, new))
                    clipstudio.apply(job, new)
                new.update(status="done", made_at=time.time())
            except Exception as e:  # noqa: BLE001 - the original is untouched either way
                traceback.print_exc()
                new.update(status="error",
                           error=safe.friendly(e, 300) or
                           "The tightened clip couldn't be made. The original is as it was.")
            save(job)

    threading.Thread(target=work, daemon=True, name=f"tighten-{new['id']}").start()
    return {"clip": new["id"], "saved": saved,
            "kept": round(duration - saved, 3), "cuts": len(picked)}


# ------------------------------------------------------------- making one clip
def _emoji_budget(job, clip):
    """Emoji on about one clip in three of a video or recording; the clips
    with the best scores keep theirs. The person's own big text is never
    touched, and a clip already made once keeps what it has."""
    if clip.get("version") or (job.get("options") or {}).get("hook_text"):
        return
    if not render.split_hook(clip.get("hook") or "")[1]:
        return
    others = [c for c in job["clips"] if c is not clip and c.get("status") != "dropped"]
    allowed = max(1, -(-(len(others) + 1) // 3))
    ahead = [c for c in others if render.split_hook(c.get("hook") or "")[1]
             and c.get("score", 0) >= clip.get("score", 0)]
    if len(ahead) >= allowed:
        clip["hook"] = render.split_hook(clip["hook"])[0]


def _listen_first(job, clip, src, off, words) -> bool:
    """The first making only: the AI hears the clip for its exact cut and
    captions. A clip someone has re-trimmed keeps their cut, so it is
    never re-heard. Returns True when the clip is left out because nobody
    talks in it (a break screen or music); a clip someone asked for is
    still made. Any other failure is noted and the clip is made with the
    local transcript."""
    if clip.get("heard") or clip.get("version") or clip.get("listen_error") or not can_listen():
        return False
    try:
        usage.set_context(job.get("creator"), job.get("title") or "")
        _listen(job, clip, src, off, words)
    except brain.NoSpeech as e:
        if clip.get("asked"):
            clip["listen_error"] = safe.friendly(e, 200)
            return False
        clip.update(status="dropped", error=None)
        if clip.get("src"):
            Path(clip["src"]).unlink(missing_ok=True)
        if job.get("creator"):
            creators.log(job["creator"], "A clip was left out: nobody talks in it")
        save(job)
        return True
    except Exception as e:  # noqa: BLE001 - the clip is still made, with the local transcript
        clip["listen_error"] = safe.friendly(e, 200)
    return False


def _render_one(job, clip, words):
    d = Path(job["dir"])
    clip.pop("given_up", None)      # a fresh making: an old timeout no longer applies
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
        if _listen_first(job, clip, src, off, words):
            return
        _emoji_budget(job, clip)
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
        if clip.get("given_up"):
            # It was already given up on for taking too long and the person
            # was told so: finishing late must not flip it to done or post it.
            clip.update(status="error",
                        error="This clip took too long and was stopped. "
                              "Open it and press Save and re-make to try again.")
            save(job)
            return
        if job.get("cancel_asked") and not clip.get("version"):
            # The video was cancelled while this clip was being made: it is
            # dropped like the rest, and never reaches auto-posting.
            clip.update(status="dropped", error=None)
            save(job)
            return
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


CLIP_MINUTES = float(config.env("CLIPVAULT_STUDIO_CLIP_MINUTES", "15"))   # the longest one clip may take


def _wait_for_clips(job, futures, began, workers):
    """Wait for a video's clips, but not for ever.

    A clip that hangs (a stalled download, a frozen encoder) used to keep
    the whole video "in progress" and block every re-make. Now a clip
    still running after CLIP_MINUTES is marked failed, with the way to
    try again, and the video finishes with the clips that did work.
    Clips that never even started are given up on only once as many have
    been abandoned as there are workers, so a slow start is not punished.
    """
    pending, given_up = list(futures), 0
    late = "This clip took too long and was stopped. Open it and press Save and re-make to try again."
    while pending:
        if job.get("cancel_asked"):
            # Cancelled while clips were being made: stop waiting here
            # (a render can run for minutes) and let the cancellation
            # land. Renders still in flight drop their clip at the end
            # instead of finishing it (see _render_one).
            return
        still = []
        for future, clip in pending:
            if future.done():
                try:
                    future.result()
                except Exception:  # noqa: BLE001 - one clip's escape must not sink the video
                    traceback.print_exc()
                    if clip.get("status") in ("queued", "rendering"):
                        clip.update(status="error",
                                    error="This clip could not be made. Open it and try again.")
                        save(job)
                continue
            started = began.get(clip["id"])
            too_long = started and time.time() - started > CLIP_MINUTES * 60
            never_started = not started and given_up >= workers
            if too_long or never_started:
                given_up += 1
                # Marked so the thread, if it ever finishes, cannot flip
                # this clip back to done or send it to auto-posting.
                clip.update(status="error", error=late, given_up=True)
                creators.log(job["creator"],
                             f"Clip stopped after {CLIP_MINUTES:g} minutes: "
                             f"{clip.get('title') or clip.get('hook') or clip['id']}")
                save(job)
                continue
            still.append((future, clip))
        pending = still
        if pending:
            time.sleep(1)


def _english_part(job, clip):
    """YouTube's English captions for just this clip, for a video in
    another language. Asked once per video, refused or not."""
    if (job.get("source") or {}).get("type") != "url":
        return None
    cache = Path(job["dir"]) / "words_en.json"
    if cache.is_file():
        english = json.loads(cache.read_text(encoding="utf-8"))
    else:
        try:
            english = media.youtube_english_words(job["source"]["url"]) or []
        except Exception:  # noqa: BLE001 - YouTube often refuses translations: the AI translates instead
            english = []
        cache.write_text(json.dumps(english), encoding="utf-8")
    return [w for w in english if clip["start"] - 0.5 <= w["s"] <= clip["end"] + 0.5]


# ------------------------------------------------------------ only clips kept
def _source_files(job) -> list:
    """The whole video (downloaded or uploaded) in this job's folder, if
    it is still there."""
    folder = Path(job["dir"])
    found = {p for p in folder.glob("source.*") if p.is_file()}
    for path in (job.get("source_path"), (job.get("source") or {}).get("path")):
        if path and Path(path).is_file() and Path(path).parent == folder:
            found.add(Path(path))
    return [p for p in found if p.suffix.lower() not in (".json", ".txt")]


def tidies_sources() -> bool:
    """May the app tidy people's files by itself? Only with
    CLIPVAULT_STUDIO_TIDY=1: whole videos deleted once their clips are
    made (each clip keeps its own stretch), sharper-than-1080p stretches
    made 1080p after a few days, leftover stream pieces removed. Off,
    nothing is ever deleted or re-encoded."""
    return bool(getattr(config, "TIDY", False))


def slim(job, audio=None, force=False) -> int:
    """Delete a finished video's source, keeping what each clip needs:
    its own stretch with a few seconds either side, so it can still be
    re-trimmed and re-made. Returns the bytes freed.

    A stretch is cut without re-encoding, which lands on a keyframe a
    little before the asked time; where it really starts is found by
    matching its sound against the whole video's. If any clip's stretch
    cannot be made, the whole video is left alone: tidying must never
    cost someone a clip. Only with tidying on, or ``force`` (the person
    asked, or the time they set in Storage is up).
    """
    if not (tidies_sources() or force) or job.get("kind") == "live":
        return 0
    if not job.get("clips") and time.time() - float(job.get("empty_since") or 0) < KEEP_EMPTY_DAYS * 86400:
        return 0                         # nothing clipped: kept a while, for "Clip anyway"
    if audio is None and job.get("status") in ("queued", "running", "live"):
        return 0                         # still being worked on (the pipeline calls with audio, at its end)
    files = _source_files(job)
    if not files:
        return 0
    folder = Path(job["dir"])
    src = Path(job["source_path"]) if job.get("source_path") and Path(job["source_path"]).is_file() else files[0]
    todo = [c for c in job.get("clips", []) if c.get("status") == "done" and not c.get("src")]
    if todo:
        if audio is None:
            wav = folder / "slim.wav"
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
                piece = folder / "clips" / f"{clip['id']}.src{src.suffix.lower() or '.mp4'}"
                media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{want:.2f}", "-t", f"{until - want:.2f}",
                           "-i", str(src), "-c", "copy", "-avoid_negative_ts", "make_zero", str(piece)],
                          timeout=900)
                wav = folder / "clips" / f"{clip['id']}.slim.wav"
                try:
                    media.extract_audio(piece, wav)
                    part = media.load_audio(wav)
                finally:
                    wav.unlink(missing_ok=True)
                meta = media.probe(piece)
                if meta["duration"] < (clip["end"] - clip["start"]) * 0.9:
                    raise RuntimeError("the kept stretch came out too short")
                offset = media.find_offset(audio, part, want)
                made.append((clip, piece, round(offset, 2), round(offset + meta["duration"], 2)))
        except Exception:
            for _clip, piece, _a, _b in made:    # all or nothing: no half-tidied video
                piece.unlink(missing_ok=True)
            raise
        for clip, piece, a, b in made:
            clip.update(src=str(piece), src_offset=a, src_end=b)
        save(job)
    freed = 0
    for path in files:
        try:
            freed += path.stat().st_size
            path.unlink()
        except OSError:
            pass
    for leftover in list(folder.glob("*.part")) + list(folder.glob("*.ytdl")):
        leftover.unlink(missing_ok=True)
    return freed


SHRINK_DAYS = 3


def shrink_stretches(job) -> int:
    """A finished video's clips keep their stretch of the source so they
    can be re-made. Fetched sharper than 1080p for a style that zooms
    in, after SHRINK_DAYS each stretch is made 1080p (same moments, same
    timing), so high quality rarely stays on disk for long. Bytes freed.
    Only with tidying on."""
    if not tidies_sources():
        return 0
    freed = 0
    for clip in job.get("clips") or []:
        src = Path(clip.get("src") or "")
        if not src.is_file() or clip.get("shrunk"):
            continue
        try:
            if media.probe(src)["height"] <= 1080:
                clip["shrunk"] = True
                continue
            tmp = src.with_name(src.stem + ".1080" + src.suffix)
            media.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-map", "0", "-vf", "scale=-2:1080",
                       "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "copy", str(tmp)],
                      timeout=1800)
            before = src.stat().st_size
            tmp.replace(src)
            freed += max(0, before - src.stat().st_size)
            clip["shrunk"] = True
        except Exception:  # noqa: BLE001 - left as it is
            pass
    if freed:
        save(job)
    return freed


def _as_owner(job, fn, *args, **kwargs):
    """Run background work on a job as its owner, whoever is asking."""
    token = ctx._uid.set(job["user"])
    try:
        return fn(*args, **kwargs)
    finally:
        ctx._uid.reset(token)


def housekeep() -> dict:
    """Free the space finished work no longer needs, for every account:
    whole videos whose clips are made, and stream pieces left by
    recordings a restart interrupted. Clips are never touched, work in
    progress is never touched, and with tidying off nothing is touched."""
    from . import live
    out = {"videos": 0, "recordings": 0, "bytes": 0}
    if not tidies_sources():
        return out
    for job in all_jobs():
        try:
            if job.get("status") in ("queued", "running", "live") or job["id"] in live.SESSIONS \
                    or job.get("recover") or job.get("resume") or job.get("remake"):
                continue
            if any(c.get("status") in ("queued", "rendering") for c in job.get("clips", [])):
                continue
            if job.get("kind") == "live":
                got = 0
                for path in (Path(job["dir"]) / "buffer").glob("*"):
                    try:
                        got += path.stat().st_size
                        path.unlink()
                    except OSError:
                        pass
                if got:
                    out["recordings"] += 1
                    out["bytes"] += got
            if time.time() - float(job.get("created") or 0) > SHRINK_DAYS * 86400:
                out["bytes"] += shrink_stretches(job)
            if job.get("kind") != "live" and _source_files(job):
                got = _as_owner(job, slim, job)
                if got:
                    out["videos"] += 1
                    out["bytes"] += got
        except Exception:  # noqa: BLE001 - one video that cannot be tidied is left as it is
            pass
    return out


# --------------------------------------- full videos deleted after a set time
# Settings -> Storage: off unless the owner picks a time. The clips stay,
# each with its own stretch, so they can still be re-trimmed.
KEEP_CHOICES = (0, 24, 72, 168)


def _keep_file() -> Path:
    return config.DATA_DIR / "keep.json"


def keep_hours() -> int:
    """How many hours a finished video is kept whole once its clips are
    made (0: for good)."""
    try:
        hours = int(json.loads(_keep_file().read_text(encoding="utf-8")).get("hours") or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return 0
    return hours if hours in KEEP_CHOICES else 0


def set_keep_hours(hours) -> int:
    hours = int(hours or 0)
    if hours not in KEEP_CHOICES:
        raise ValueError("Pick one of the choices.")
    _keep_file().write_text(json.dumps({"hours": hours}), encoding="utf-8")
    ctx.bump()
    return hours


def gone_at(job):
    """When this video's full file is deleted (epoch seconds), or None:
    only with a time set, for a finished video still here with clips
    (one with none is left for "Clip anyway")."""
    hours = keep_hours()
    if not hours or job.get("kind") == "live" or job.get("status") != "done" \
            or not job.get("clips") or not _source_files(job):
        return None
    base = float(job.get("done_at") or (float(job.get("created") or 0) + float(job.get("took") or 0)))
    return base + hours * 3600


def expire_videos() -> int:
    """Delete the full videos whose time is up, keeping each clip's
    stretch. Returns how many. One that fails is tried again next pass."""
    done = 0
    for row in all_jobs():
        job = _jobs.get(row["id"])
        when = gone_at(job) if job else None
        if when is None or when > time.time():
            continue
        if any(c.get("status") in ("queued", "rendering") for c in job.get("clips", [])):
            continue
        try:
            if _as_owner(job, slim, job, force=True):
                done += 1
        except Exception:  # noqa: BLE001
            traceback.print_exc()
    return done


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
                print(f"[ClipVault Studio] housekeeping freed {got['bytes'] / 1e9:.1f} GB: "
                      f"{got['videos']} finished videos, {got['recordings']} old recordings", flush=True)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        time.sleep(6 * 3600)


LONG_VIDEO = 40 * 60        # above this, fetch only the pieces that become clips
KEEP_EMPTY_DAYS = 3         # a video with no clips keeps its source this long, for "Clip anyway"
PAD = 14                    # seconds kept either side of a fetched piece, so clips can be re-trimmed


# ------------------------------------------------- fetching pieces, the pipeline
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


# ------------------------------------------------------------ making helpers
def _game_for(job, src) -> str:
    """Which game this is: what the creator set, or what the title says. It
    decides the extra rules the AI reads and the tags every post carries."""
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
    return game


def _saved_words(folder: Path) -> list:
    """The transcript kept on disk, or [] when it is missing or unreadable."""
    try:
        return json.loads((folder / "words.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _shifted(words, lo_s, hi_s, delta) -> list:
    """The words inside [lo_s, hi_s), copied with their times moved by delta."""
    return [dict(w, s=round(w["s"] + delta, 2), e=round(w["e"] + delta, 2))
            for w in words if lo_s <= w["s"] < hi_s]


def _stamp_clip(job, o, clip, *, full, words=()):
    """Give a newly found clip its identity and the job's choices.

    ``full`` clips (the AI's picks) also get the person's own heading and
    description or fitting hashtags, and the webcam box on the gameplay
    layout. Fallback picks (``full=False``) keep exactly what they had:
    only the heading override, as before. Returns the webcam box found
    (False = not looked for yet, None = none there)."""
    clip.update(id=f"clip{len(job['clips']) + 1:02d}", style=o["style"], layout=o["layout"],
                captions=o.get("captions", True), status="queued", version=0)
    if o.get("look"):
        clip.update(look=o["look"], template=o.get("template", "") if o.get("template") != templates.AUTO_ID else "")
    if o.get("hook_text"):        # the person's own big text, on every clip, in place of the AI's
        clip["hook"] = o["hook_text"]
    if not full:
        return False
    if o.get("description_text"):  # ...and their own description, exactly as written
        clip["description"], clip["fixed_description"] = o["description_text"], True
    else:                          # no description of their own: 3 to 5 fitting hashtags go at the end of the AI's
        hashtags.apply(clip, list(words), job["title"], job["uploader"], job.get("game") or "")
    return None


def _outcome(job, words) -> dict:
    """How the making ended, in counts a person (and the page) can read:
    clips ready, clips that failed, clips left out, words heard. Paid
    clippers lose people when a job ends in a bare 'failed' or 'no clips'
    with no reason; the counts plus the log notes say what happened."""
    clips = job["clips"]
    return {"ready": sum(1 for c in clips if c.get("status") == "done"),
            "failed": sum(1 for c in clips if c.get("status") == "error"),
            "left_out": sum(1 for c in clips if c.get("status") == "dropped"),
            "words": len(words)}



def _run_job(job):
    from concurrent.futures import ThreadPoolExecutor
    d = Path(job["dir"])
    o = job["options"]
    src = job["source"]
    game = _game_for(job, src)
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
        if job.get("cancel_asked"):
            clip.update(status="dropped", error=None)
            return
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
    if forcing or resuming:
        words = _saved_words(d)
    if resuming:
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
            bw = _shifted(words, a / 16000, b / 16000, -shift)
        elif yt:
            _set(job, stage="Reading the transcript" + where)
            bw = _shifted(yt[0], a / 16000, b / 16000, -shift)
        else:
            _set(job, stage="Writing the transcript" + where)
            now_on[0] = bi
            hear(bi)
            hear(bi + 1)
            bw = heard.pop(bi).result()
        _set(job, progress=max(job["progress"], 0.14 + 0.78 * (b - lo) / max(1, hi - lo)))
        if not forcing:
            words += _shifted(bw, -1e18, 1e18, shift)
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
            c.update(start=round(c["start"] + shift, 2), end=round(c["end"] + shift, 2))
            _stamp_clip(job, o, c, full=True, words=words)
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
            _stamp_clip(job, o, c, full=False)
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
    outcome = _outcome(job, words)
    job["outcome"] = outcome
    if outcome["failed"] and outcome["ready"]:
        notes.append(f"{outcome['failed']} clip{'s' if outcome['failed'] != 1 else ''} couldn't be made; "
                     "the rest are ready. Open a failed clip to try it again.")
    if not clips and outcome["words"] < 30:
        notes.append(f"Only {outcome['words']} spoken words were heard in the part clipped, and clips are "
                     "picked from speech. A talk-heavy stretch, or the right spoken language in Options, "
                     "usually fixes this.")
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


# --------------------------------------------------------------------- workers
def _worker(quick_only=False):
    """Take work off the line for ever. A full worker makes whole videos
    and single clips; the quick-only worker only re-makes single clips
    and runs small tasks, so those never wait behind a whole video.

    Whatever happens to one job, the worker survives it: a cancelled job
    ends as cancelled with its unfinished clips dropped, a failed job
    ends as an error in plain words with the detail kept in error.log,
    and the queue is told the slot is free either way.
    """
    while True:
        kind, arg, cid = _q.get(quick_only)
        if kind == "fn":
            try:
                arg()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            continue
        job = _jobs.get(arg)
        if not job:
            if kind == "job":
                _q.done(arg)
            continue
        token = ctx._uid.set(job["user"])    # everything this job does runs as its owner
        try:
            if kind == "job":
                _run_job(job)
            else:
                _remake_clip(job, cid)
        except Cancelled:
            # Even the tidying-up can fail (a full disk): the worker itself
            # must survive it, or the queue stalls silently until a restart.
            try:
                for clip in job["clips"]:
                    if clip.get("status") in ("queued", "rendering"):
                        clip.update(status="dropped", error=None)
                _set(job, status="error", error=CANCELLED, stage="Cancelled", _final=True)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        except Exception as e:  # noqa: BLE001
            try:
                (Path(job["dir"]) / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
            except Exception:  # noqa: BLE001 - the log is a nicety; the worker is not
                traceback.print_exc()
            try:
                if kind == "job" and job.get("cancel_asked"):
                    # It failed after the owner cancelled it: the
                    # cancellation is the final word, not the failure.
                    for clip in job["clips"]:
                        if clip.get("status") in ("queued", "rendering"):
                            clip.update(status="dropped", error=None)
                    _set(job, status="error", error=CANCELLED, stage="Cancelled", _final=True)
                elif kind == "job":
                    for clip in job["clips"]:
                        if clip.get("status") in ("queued", "rendering"):
                            clip.update(status="error", error="The video stopped before this clip was made.")
                    _set(job, status="error", error=safe.friendly(e), stage="Stopped")
                    creators.log(job["creator"], f"Video failed: {safe.friendly(e)[:200]}")
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        finally:
            ctx._uid.reset(token)
            if kind == "job":
                _q.done(arg)


def _remake_clip(job, cid):
    """One clip made again, from its kept stretch where there is one,
    else by fetching its piece of the video again, cut at exactly the
    asked time."""
    clip = next(c for c in job["clips"] if c["id"] == cid)
    try:
        words = json.loads((Path(job["dir"]) / "words.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        words = []                           # no transcript kept: made without one
    source_file = clip.get("src") or job.get("source_path") or ""
    if (job.get("source") or {}).get("type") == "url" and not (source_file and Path(source_file).is_file()):
        import numpy as np
        clip.pop("src", None)
        _fetch_piece(job, clip, np.zeros(0, dtype=np.int16))
        if clip.get("status") == "error":
            save(job)
            return
    render_one(job, clip, words)


def _pick_up_after_restart():
    """Videos and single clips that were being made when the server
    stopped: queued again, oldest first, so a restart is a pause rather
    than a loss."""
    waiting = sorted((j for j in all_jobs() if j.get("status") == "queued" and j.get("resume")),
                     key=lambda j: j["created"])
    for job in waiting:
        _q.put(("job", job["id"], None), user=job["user"])
    for job in all_jobs():
        for cid in job.pop("remake", []):
            _q.put(("clip", job["id"], cid))
        if job.get("status") == "done":
            save(job)


def start():
    """Load every saved job, pick up interrupted work, and start the
    workers: full workers for videos, one quick worker, the live
    workers, and the two tidying loops."""
    load.start()
    load_all()
    _pick_up_after_restart()
    for _ in range(max(1, config.JOB_WORKERS)):
        threading.Thread(target=_worker, daemon=True).start()
    threading.Thread(target=_worker, args=(True,), daemon=True).start()
    for _ in range(max(1, config.LIVE_RENDER_WORKERS)):
        threading.Thread(target=_live_worker, daemon=True).start()
    threading.Thread(target=_housekeeping_loop, daemon=True).start()
    threading.Thread(target=_expire_loop, daemon=True).start()


# ------------------------------------------------------------ live ask, by hand
LIVE_ASK_MAX = 120     # a live recording's note to the AI: short, since it goes with every check


def set_live_ask(jid, text):
    """Tell AI on a live recording: what to look for from its next check
    on ("" for nothing in particular)."""
    job = _jobs.get(jid)
    if not job or job.get("kind") != "live":
        raise ValueError("That's not a live recording.")
    job.setdefault("options", {})["ask"] = " ".join(str(text or "").split())[:LIVE_ASK_MAX]
    save(job)
    return job


def add_range(jid, a, b, hook=""):
    """A clip of a..b seconds of a finished video, marked by hand on its
    timeline: made like the AI's clips, with the heading typed there or
    the first words said. Returns the new clip's id; ValueError with a
    message for the person when it can't be made."""
    job = _jobs.get(jid)
    if not job or job.get("kind") == "live":
        raise ValueError("This isn't a video that can be clipped by hand here.")
    if job.get("status") != "done":
        raise ValueError("Wait until this video is ready, then mark your clip.")
    duration = float(job.get("duration") or 0)
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Those times aren't valid.") from None
    if not (math.isfinite(a) and math.isfinite(b)):
        raise ValueError("Those times aren't valid.")
    a, b = max(0.0, min(a, b)), min(duration or max(a, b), max(a, b))
    if b - a < 3:
        raise ValueError("Mark at least 3 seconds.")
    if b - a > 10800:
        raise ValueError("A clip can be 3 hours at most.")
    piece = None
    if not _source_files(job) and (job.get("source") or {}).get("type") != "url":
        # An uploaded video that is no longer here: only each clip's own
        # stretch is kept, so the mark has to fall inside one of them.
        piece = next((c for c in job["clips"]
                      if c.get("src") and Path(c["src"]).is_file() and c.get("src_offset") is not None
                      and float(c["src_offset"]) - 0.5 <= a
                      and b <= float(c.get("src_end") or c["end"]) + 0.5), None)
        if not piece:
            raise ValueError("This part can't be clipped: the original video is no longer here. "
                             "Mark inside one of your clips.")
        a = max(a, float(piece["src_offset"]))
        b = min(b, float(piece.get("src_end") or piece["end"]))
        if b - a < 3:
            raise ValueError("Mark at least 3 seconds.")
    if sum(1 for c in job["clips"] if c.get("status") in ("queued", "rendering")) >= 5:
        raise ValueError("5 clips of this video are being made already. Wait for one to finish.")
    opts = job.get("options") or {}
    try:
        words = json.loads((Path(job["dir"]) / "words.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        words = []
    text = " ".join(w["w"] for w in words if a <= w["s"] <= b)
    name = (" ".join(text.split()[:8]) + "…") if text.strip() else (job.get("title") or "Hand-made clip")
    heading = " ".join(str(hook or "").split())[:80]
    n = len(job["clips"]) + 1
    taken = {c["id"] for c in job["clips"]}
    while f"clip{n:02d}" in taken:
        n += 1
    clip = {"id": f"clip{n:02d}", "start": round(a, 2), "end": round(b, 2), "score": 0,
            "category": "other", "hook": (heading or name)[:80], "title": name[:100],
            "description": "", "hashtags": [], "highlight_words": [],
            "reason": "Clipped by hand.", "asked": True, "hand": True,
            "style": opts.get("style") or DEFAULTS["style"],
            "layout": opts.get("layout") or DEFAULTS["layout"],
            "captions": opts.get("captions", True),
            "status": "queued", "version": 0, "made_at": time.time()}
    if opts.get("look"):
        clip.update(look=opts["look"],
                    template=opts.get("template", "") if opts.get("template") != templates.AUTO_ID else "")
    if opts.get("hook_text") and not heading:
        clip["hook"] = opts["hook_text"]
    if piece:                                # made from that clip's kept stretch (the same file)
        clip.update(src=piece["src"], src_offset=piece["src_offset"],
                    src_end=piece.get("src_end") or piece["end"])
    with _lock:
        job["clips"].append(clip)
    save(job)

    def write():
        """Its title and post text, written while the clip is being made."""
        try:
            usage.set_context(job.get("creator"), job.get("title") or "")
            got = brain.describe(text, job.get("title") or "", job.get("uploader") or "")
            for key in ("title", "description", "hashtags", "category"):
                if got.get(key):
                    clip[key] = got[key]
            if not heading and not opts.get("hook_text") and got.get("hook"):
                clip["hook"] = got["hook"]
            save(job)
        except Exception:  # noqa: BLE001 - named by its first words then
            traceback.print_exc()

    if text.strip():
        threading.Thread(target=ctx.bind(write), daemon=True).start()
    _q.put(("clip", jid, clip["id"]))
    return clip["id"]


def storyboard(job) -> dict:
    """The pictures on a finished video's timeline, made once from the
    video while it is here. {} when the video is not here."""
    if job.get("sb") or job.get("kind") == "live" or job.get("status") != "done":
        return job.get("sb") or {}
    files = _source_files(job)
    if not files or job.get("sb_tried"):
        return {}
    job["sb_tried"] = True
    try:
        job["sb"] = media.mosaics(files[0], Path(job["dir"]) / "sb",
                                  float(job.get("duration") or media.probe(files[0])["duration"]))
    except Exception:  # noqa: BLE001 - no pictures on its timeline
        traceback.print_exc()
    save(job)
    return job.get("sb") or {}


def kept(job) -> dict:
    """What of a finished video can still be clipped, for its timeline:
    all of it ("whole": the video is here, or it is a link a clip can
    fetch its own part of), else only the stretches kept around its
    clips ("parts", seconds). "tidy" says whole videos are deleted by
    themselves once their clips are made."""
    here = bool(_source_files(job))
    whole = here or ((job.get("source") or {}).get("type") == "url" and not job.get("video_deleted"))
    parts = sorted([round(float(c["src_offset"]), 2), round(float(c.get("src_end") or c["end"]), 2)]
                   for c in job.get("clips", [])
                   if c.get("src") and Path(c["src"]).is_file() and c.get("src_offset") is not None)
    when = gone_at(job)
    return {"whole": whole, "parts": parts, "here": here, "tidy": tidies_sources(),
            "until": round(when) if when else None}
