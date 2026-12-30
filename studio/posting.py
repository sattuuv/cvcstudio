"""The post queue: when each finished clip goes to which account, sending it,
and keeping track of what the platforms did with it afterwards.

One record per (clip, account) pair lives in ``posts.json`` in the data
folder. A record moves through a small set of states::

    scheduled -> posting -> posted
                      \\-> failed      (after retries, or the platform said no)
    scheduled -> cancelled           (the person changed their mind)

YouTube is the one platform where "uploaded" is not "posted": the file
arrives, then YouTube processes it, and only then is it watchable. Those
records stay in ``posting`` with ``processing`` set until YouTube reports
back (see :func:`check_processing`).

Platform limits are not failures, and this module treats them that way.
Research notes (December 2026) behind the parking rules in
:func:`_parked_for_limit`:

* YouTube has two different daily walls. ``quotaExceeded`` /
  ``dailyLimitExceeded`` is the app's own Google allowance (shared by every
  channel the app posts for); it resets at midnight Pacific time, so every
  queued YouTube post waits for the reset instead of burning retries.
  ``uploadLimitExceeded`` is one channel's own daily upload cap — only that
  post waits, until tomorrow. ``rateLimitExceeded`` is a short-term
  throttle and clears in minutes.
* TikTok's Content Posting API allows at most 5 unfinished inbox drafts
  ("pending shares") per creator in 24 hours
  (``spam_risk_too_many_pending_share``), a separate daily cap on direct
  posts (``spam_risk_too_many_posts``, typically around 15 a day), and
  6 init requests a minute per token (``rate_limit_exceeded``). All three
  clear with time, so the post waits rather than failing.
* Instagram's publishing API allows a rolling-24-hour number of API posts
  per account; hitting it returns error subcode 2207042 at publish time.
  Again: wait, don't fail.

Anything else is retried a few times ten minutes apart, then marked failed
with the platform's own words kept on the record so the person can see why.
"""
import json
import secrets
import threading
import time
import traceback
from pathlib import Path

from . import accounts, alerts, config, creators, ctx, jobs, live

_lock = threading.RLock()
_FILE = config.DATA_DIR / "posts.json"


def _load() -> list:
    """The saved queue, or an empty one. A damaged file must never stop the
    studio from starting; worst case the queue starts again from nothing."""
    try:
        saved = json.loads(_FILE.read_text(encoding="utf-8")) if _FILE.exists() else []
    except (ValueError, OSError):
        return []
    return saved if isinstance(saved, list) else []


_posts: list = _load()

OPEN = ("scheduled", "posting")      # states that still owe the person a post
MAX_AHEAD = 366 * 86400              # a post can be planned up to a year ahead
PROCESSING_MAX = 3 * 3600            # YouTube busy longer than this: counted as posted (the video is there)
GONE_CHECK, _gone_at = 6 * 3600, [0.0]

# Why YouTube turned a video down, in words a person can act on.
REASONS = {"duplicate": "YouTube found it's the same as a video already on the channel.",
           "length": "YouTube says the video is too long.", "copyright": "YouTube rejected it for copyright.",
           "uploadAborted": "The upload stopped before it finished.", "tooSmall": "YouTube says the file is too small.",
           "codec": "YouTube couldn't read the video."}

_yt_pause = [0.0]          # YouTube posts wait until this time (the app's daily allowance from Google is used up)

# What the clip card shows of a post, copied onto the clip by _mirror.
_MIRRORED = ("account", "account_name", "platform", "status", "url", "due_at", "error", "processing", "draft")
_HIDDEN = ("user", "remote_id", "tries", "waited")   # never sent to the schedule page


def _mine() -> list:
    """The signed-in user's posts. Every public entry point works on these
    only, so one user can never see or move another's queue."""
    me = ctx.uid()
    return [p for p in _posts if p.get("user") == me]


def _save():
    """Write the whole queue out, via a temporary file so a crash mid-write
    leaves the previous queue intact rather than half a JSON document."""
    with _lock:
        _FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_posts, indent=1), encoding="utf-8")
        tmp.replace(_FILE)


def forget(uid: str):
    """Drop everything queued or recorded for a deleted account, so nothing
    is posted or retried for it any more."""
    with _lock:
        for p in _posts:
            if p.get("user") == uid:
                # The posting loop may already be holding this one; marking it
                # first means that thread sees a state it must skip.
                p["status"] = "deleted"
        _posts[:] = [p for p in _posts if p.get("user") != uid]
        _save()


def _day(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _clip_of(job, clip_id):
    """The clip record inside a job, or None when either is gone."""
    if not job:
        return None
    return next((c for c in job["clips"] if c["id"] == clip_id), None)


def _mirror(p):
    """Copy the post's state onto its clip so the clip card can show it."""
    job = jobs.get(p["job"])
    clip = _clip_of(job, p["clip"])
    if clip is not None:
        clip.setdefault("posts", {})[p["id"]] = {k: p.get(k) for k in _MIRRORED}
        jobs.save(job)


def _next_morning(after):
    """9:00 local time on the day after ``after`` — when a post that ran into
    a daily cap tries again, at an hour people are awake to notice it."""
    lt = time.localtime(after + 86400)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 9, 0, 0, 0, 0, -1))


def _next_slot(account_id, gap_min, cap):
    """Earliest time that respects the gap between posts and the daily cap
    for this account."""
    theirs = [p for p in _mine() if p["account"] == account_id and p["status"] in OPEN + ("posted",)]
    if gap_min:
        last = max((p.get("posted_at") or p["due_at"] for p in theirs), default=0)
        when = max(time.time(), last + gap_min * 60)
    else:
        when = time.time()      # no gap asked for: as soon as it's made
    for _ in range(30):
        same_day = sum(1 for p in theirs if _day(p.get("posted_at") or p["due_at"]) == _day(when))
        if same_day < cap:
            break
        when = _next_morning(when)
    return when


def _when(at) -> float:
    """A time picked by hand on the schedule: a Unix time, now or later (a
    minute's slack for a slow click)."""
    try:
        t = float(at)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Pick a date and time for this post.")
    if t != t or t < time.time() - 60:
        raise ValueError("That time has already passed. Pick a time from now on.")
    if t > time.time() + MAX_AHEAD:
        raise ValueError("Posts can be planned up to a year ahead.")
    return max(t, time.time())


def _check_day_limit(account_ids, day):
    """A post added from a day on the calendar counts against that day's
    limit, which is per platform: three a day means three on YouTube, three
    on Instagram and three on TikTok, not three between them."""
    start = float(day)
    limit = int(accounts.settings().get("day_limit", 3))
    wanted = {}
    for aid in account_ids:
        acc = accounts.get(aid)
        if acc:
            wanted[acc["platform"]] = wanted.get(acc["platform"], 0) + 1
    for platform, count in wanted.items():
        used = sum(1 for p in _mine()
                   if p["status"] in OPEN + ("posted",) and p.get("platform") == platform
                   and start <= (p.get("posted_at") or p["due_at"]) < start + 86400)
        if used + count > limit:
            name = accounts.PLATFORM_NAMES.get(platform, platform)
            raise ValueError(f"{name} already has {used} of {limit} posts on this day. Pick another day for {name}.")


def enqueue(job, clip, account_ids, now=False, at=None, day=None, gap_min=None, cap=None, tiktok=None) -> list:
    """Queue one clip for each of these accounts, skipping any account it is
    already queued for or posted to. Returns the records made."""
    creator = creators.get(job["creator"]) or creators.DEFAULTS
    # A campaign's auto-post brings its own spacing; a person's own Post
    # button uses their creator settings.
    gap_min = creator["post_gap_min"] if gap_min is None else gap_min
    cap = creator["daily_cap"] if cap is None else cap
    at = None if now or at is None else _when(at)
    # Chosen on the posting screen: drafts, or the person's own TikTok
    # choices. None means post the way this account always has.
    tt = accounts.tiktok_choices(tiktok)
    made = []
    with _lock:
        if day is not None and at is not None:
            _check_day_limit(account_ids, day)
        for aid in account_ids:
            acc = accounts.get(aid)
            if not acc:
                continue
            already = any(p["job"] == job["id"] and p["clip"] == clip["id"] and p["account"] == aid
                          and p["status"] in OPEN + ("posted",) for p in _mine())
            if already:
                continue        # never post the same clip to the same account twice
            due = time.time() if now else at if at is not None else _next_slot(aid, gap_min, cap)
            record = {"id": secrets.token_hex(8), "user": ctx.uid(), "job": job["id"], "clip": clip["id"],
                      "creator": job["creator"], "account": aid, "account_name": acc["name"],
                      "platform": acc["platform"], "status": "scheduled", "due_at": due,
                      "created": time.time(), "title": clip.get("title") or clip.get("hook") or "Clip",
                      "score": clip.get("score", 0), "tries": 0, "url": "", "remote_id": "", "error": None,
                      "views": None, "now": bool(now)}
            # "Post now" was pressed: it goes out even while posting is paused.
            if tt and acc["platform"] == "tiktok":
                record.update(draft=tt["mode"] == "draft", tt=tt)
            _posts.append(record)
            made.append(record)
        _save()
    for record in made:
        _mirror(record)
    return made


def on_clip_ready(job, clip):
    """Called once when a clip first finishes rendering. A clip made for a
    campaign with auto-post on goes by the campaign's settings (from a
    video, an upload or a recording alike); otherwise by its streamer's
    auto-post. Hand-made clips score 0, so a minimum score above zero keeps
    them waiting for a person to press Post."""
    campaign = creators.campaign(None, job.get("campaign")) if job.get("campaign") else None
    auto = (campaign or {}).get("autopost") or {}
    if campaign and campaign.get("ready", True) and auto.get("on") and auto.get("accounts"):
        if clip.get("score", 0) < auto["min_score"]:
            return
        mine = {a["id"] for a in accounts.list_accounts()}
        made = enqueue(job, clip, [a for a in auto["accounts"] if a in mine],
                       gap_min=auto["gap_min"], cap=auto["cap"])
        if made and job.get("creator"):
            creators.log(job["creator"],
                         f"{campaign['name']}: queued for {len(made)} account(s): {clip.get('title') or clip.get('hook')}")
        return
    creator = creators.get(job["creator"])
    if not creator or not creator["autopost"] or not creator["accounts"]:
        return
    if clip.get("score", 0) < creator["post_min_score"]:
        return
    made = enqueue(job, clip, creator["accounts"])
    if made:
        creators.log(creator["id"], f"Queued for {len(made)} account(s): {clip.get('title') or clip.get('hook')}")


def _caption(clip, creator):
    """The text that goes out with the clip. A description the person wrote
    themselves is posted as it is, without the AI's hashtags added to it,
    and one that already carries its hashtags does not get them twice."""
    if clip.get("fixed_description") or clip.get("hashtags_in_description"):
        tags = ""
    else:
        tags = " ".join("#" + h for h in clip.get("hashtags", []))
    parts = (clip.get("description", ""), tags, creator.get("post_footer", ""))
    return "\n\n".join(part for part in parts if part)


def _pacific_midnight() -> float:
    """The next midnight in California, when Google's daily API allowance
    resets. Computed in that timezone rather than as a fixed UTC hour,
    because the reset moves by an hour when US daylight saving changes."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("America/Los_Angeles"))
    return (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp()


def _send(acc, job, clip, p, path, title, caption, creator):
    """Hand the file to the platform's own upload call. Returns
    (remote_id, url). Each platform wants the text shaped its own way, and
    that shaping is kept exactly as the platforms expect it."""
    platform = acc["platform"]
    if platform == "youtube":
        # The language the captions are in (Hinglish counts as Hindi), and
        # when the source was streamed or recorded.
        lang = ((job.get("options") or {}).get("cap_lang") or (clip.get("heard") or {}).get("lang")
                or job.get("lang") or "")[:2]
        lang = {"ro": "hi"}.get(lang, lang)
        return accounts.youtube_upload(acc, path, title, caption + "\n\n#Shorts", clip.get("hashtags", []),
                                       creator["privacy"], lang=lang, recorded=float(job.get("created") or 0))
    if platform == "instagram":
        return accounts.instagram_upload(acc, path, f"{title}\n\n{caption}", job["id"])
    if platform == "tiktok":
        if (p.get("tt") or {}).get("mode") == "direct":
            # Chosen on the posting screen: posted just so.
            return accounts.tiktok_direct(acc, path, p["tt"])
        if p.get("draft"):
            # To the person's TikTok drafts: they finish posting it there.
            return accounts.tiktok_draft(acc, path)
        # An automatic post: as public as TikTok allows.
        return accounts.tiktok_upload(acc, path, f"{title}\n\n{caption}", creator["privacy"])
    if platform == "twitter":
        return accounts.x_upload(acc, path, f"{title}\n\n{caption}")
    if platform == "linkedin":
        return accounts.linkedin_upload(acc, path, f"{title}\n\n{caption}", title)
    if platform == "threads":
        return accounts.threads_upload(acc, path, f"{title}\n\n{caption}", job["id"])
    raise RuntimeError("That kind of account is no longer supported.")


def _park(p, due, error):
    """Put a post back in the queue for later, with the reason on its card.
    Waiting out a platform limit does not spend one of its retries."""
    p.update(status="scheduled", due_at=due, error=error)
    _save()
    _mirror(p)


def _parked_for_limit(p, message) -> bool:
    """True when this failure is a platform limit that time alone clears,
    and the post has been parked until it should have cleared. Each kind
    gets a bounded number of waits so a limit that never clears eventually
    surfaces as a failure instead of waiting forever."""
    waited = p.get("waited", 0)
    if "spam_risk_too_many_pending_share" in message and waited < 8:
        # TikTok holds at most five unposted drafts in 24 hours for one
        # account: this one waits its turn.
        p["waited"] = waited + 1
        _park(p, time.time() + 6 * 3600,
              "TikTok already has 5 drafts waiting on this account. Post or delete them in TikTok; "
              "this one is tried again later.")
        return True
    if "spam_risk_too_many_posts" in message and waited < 8:
        # TikTok's daily cap on posts made through the API for this creator.
        p["waited"] = waited + 1
        _park(p, time.time() + 6 * 3600,
              "TikTok's daily posting limit for this account was reached. It will post later.")
        return True
    if "quotaExceeded" in message or "dailyLimitExceeded" in message:
        # The app's own daily allowance from Google (every channel together)
        # is used up: every YouTube post waits until it resets (midnight
        # Pacific time), then goes out in order. Nothing fails.
        _yt_pause[0] = _pacific_midnight()
        _park(p, _yt_pause[0] + 60,
              "YouTube's daily upload allowance is used up. It will post after it resets.")
        return True
    if ("uploadLimitExceeded" in message or "exceeded the number of videos" in message) and waited < 3:
        # YouTube's own limit on how many videos this channel may upload in
        # a day: trying again in 10 minutes only fails again, so this clip
        # waits for tomorrow (up to three days), and the card says why.
        p["waited"] = waited + 1
        _park(p, _next_morning(time.time()),
              "YouTube's daily upload limit for this channel was reached. It will post tomorrow.")
        return True
    if "2207042" in message and waited < 8:
        # Instagram's rolling-24-hour cap on API-published posts.
        p["waited"] = waited + 1
        _park(p, time.time() + 6 * 3600,
              "Instagram's daily posting limit for this account was reached. It will post later.")
        return True
    if ("rate_limit_exceeded" in message or "rateLimitExceeded" in message) and waited < 8:
        # A per-minute throttle (TikTok allows 6 upload starts a minute per
        # account; YouTube throttles bursts the same way). Minutes, not days.
        p["waited"] = waited + 1
        _park(p, time.time() + 600,
              "The platform asked us to slow down. It will post in a few minutes.")
        return True
    return False


def _post(p):
    """Send one due post. Runs on its own thread, as the post's owner."""
    if p.get("platform") == "youtube" and time.time() < _yt_pause[0]:
        # Parked, not posting: the status must go back to "scheduled" or
        # the record is claimed forever -- never retried, never cancellable.
        _park(p, _yt_pause[0] + 60,
              "YouTube's daily upload allowance is used up. It will post after it resets.")
        return
    job = jobs.get(p["job"])
    clip = _clip_of(job, p["clip"])
    acc = accounts.get(p["account"])
    try:
        if clip and clip.get("status") in ("queued", "rendering"):
            # The clip is being made again with new changes: post the new
            # version once it's ready.
            p.update(status="scheduled", due_at=time.time() + 30)
            _save()
            return
        if not clip or clip.get("status") != "done":
            raise RuntimeError("The clip no longer exists or is not finished.")
        if not acc:
            raise RuntimeError("That account was disconnected.")
        path = Path(job["dir"]) / "clips" / clip["file"]
        creator = creators.get(job["creator"]) or dict(creators.DEFAULTS, name="clips")
        title = clip.get("title") or clip.get("hook") or "Clip"
        remote_id, url = _send(acc, job, clip, p, path, title, _caption(clip, creator), creator)
        if acc["platform"] == "youtube":
            # The file is there, but YouTube still processes it (its link
            # shows "processing" until then): the post stays "posting" and
            # becomes "posted" once YouTube says it's ready to watch.
            p.update(status="posting", processing=True, uploaded_at=time.time(),
                     remote_id=remote_id, url=url, error=None)
        else:
            p.update(status="posted", posted_at=time.time(), remote_id=remote_id, url=url, error=None)
            creators.log(p["creator"],
                         f"{'Sent to the TikTok drafts of' if p.get('draft') else 'Posted to'} {acc['name']}: {title}")
    except Exception as e:  # noqa: BLE001 - every platform failure lands here and is sorted below
        if _parked_for_limit(p, str(e)):
            return
        p["tries"] += 1
        p["error"] = str(e)[-300:]
        if p["tries"] < 3 and clip and acc:
            p.update(status="scheduled", due_at=time.time() + 600)   # try again in 10 minutes
        else:
            p["status"] = "failed"
            creators.log(p["creator"], f"Post failed on {p['account_name']}: {p['error']}")
            alerts.notify(f"post failed on {p['account_name']} ({p['title']}): {p['error'][:200]}", kind="post")
    _save()
    _mirror(p)


def _go(p):
    try:
        with ctx.as_user(p["user"]):
            _post(p)
    except Exception:  # noqa: BLE001 - a dead post must not take the queue down with it
        # Never leave it claimed in silence: whether the upload reached the
        # platform is unknown, so it is failed (not retried) with the reason
        # on its card, exactly as a restart mid-upload is handled.
        traceback.print_exc()
        if p.get("status") == "posting" and not p.get("processing"):
            p.update(status="failed",
                     error="Posting stopped unexpectedly. Check the account "
                           "before posting this clip again, so it does not go up twice.")
            try:
                _save()
                with ctx.as_user(p["user"]):
                    _mirror(p)
            except Exception:  # noqa: BLE001 - the record itself is already marked
                traceback.print_exc()


def _run():
    """The queue loop. Looked at every 3 seconds, and each due post uploads
    on its own thread, so nine posts planned for 6 pm all start at 6 pm
    instead of waiting behind each other's uploads."""
    while True:
        time.sleep(3)
        due = [p for p in list(_posts)
               if p["status"] == "scheduled" and p["due_at"] <= time.time() and p.get("user")]
        for p in due:
            try:
                with ctx.as_user(p["user"]):
                    if accounts.settings()["paused"] and not p.get("now"):
                        continue    # paused stops the queue; "Post now" still goes
                    with _lock:
                        if p["status"] != "scheduled":
                            continue
                        p["status"] = "posting"     # claimed: no other pass picks it up
                    # The claim is written down before the upload starts, so a
                    # crash in between cannot reload it as "scheduled" and
                    # post the same clip a second time.
                    try:
                        _save()
                    except Exception:  # noqa: BLE001 - not claimed on disk: wait, do not upload
                        with _lock:
                            if p["status"] == "posting" and not p.get("processing"):
                                p["status"] = "scheduled"
                        continue
                threading.Thread(target=_go, args=(p,), daemon=True).start()
            except Exception:  # noqa: BLE001 - looked at again in 3 seconds
                pass


def _by_owner_and_account(records):
    """Group records as {user: {account: [records]}}, so each platform is
    asked once per account, as that account's owner."""
    grouped = {}
    for p in records:
        grouped.setdefault(p["user"], {}).setdefault(p["account"], []).append(p)
    return grouped


def check_gone(days=14):
    """YouTube posts from the last two weeks that YouTube no longer has
    (deleted on the channel, or taken down) stop showing as posted, and say
    what happened."""
    cutoff = time.time() - days * 86400
    recent = [p for p in list(_posts)
              if p.get("platform") == "youtube" and p["status"] == "posted" and p.get("remote_id")
              and p.get("user") and float(p.get("posted_at") or 0) > cutoff]
    changed = False
    for uid, by_account in _by_owner_and_account(recent).items():
        try:
            with ctx.as_user(uid):
                for aid, ps in by_account.items():
                    acc = accounts.get(aid)
                    if not acc:
                        continue
                    states = accounts.youtube_states(acc, [p["remote_id"] for p in ps])
                    for p in ps:
                        state, why = states.get(p["remote_id"], ("processed", ""))
                        if state in ("deleted", "rejected"):
                            p.update(status="failed", removed=True,
                                     error=REASONS.get(why) or "This video is no longer on YouTube: it was "
                                     "deleted on the channel or taken down by YouTube.")
                            _mirror(p)
                            changed = True
        except Exception:  # noqa: BLE001 - looked at again next time
            pass
    if changed:
        _save()


def check_processing():
    """YouTube uploads still being processed: posted once YouTube is done,
    failed (with YouTube's reason) if it turned them down. Also runs the
    slower "is it still there?" check every few hours."""
    if time.time() - _gone_at[0] > GONE_CHECK:
        _gone_at[0] = time.time()
        try:
            check_gone()
        except Exception:  # noqa: BLE001
            pass
    waiting = [p for p in list(_posts) if p["status"] == "posting" and p.get("processing") and p.get("user")]
    for uid, by_account in _by_owner_and_account(waiting).items():
        try:
            with ctx.as_user(uid):
                for aid, ps in by_account.items():
                    acc = accounts.get(aid)
                    if not acc:
                        for p in ps:
                            p.update(status="failed", processing=False,
                                     error="That account was disconnected.")
                            _mirror(p)
                        continue
                    states = accounts.youtube_states(acc, [p["remote_id"] for p in ps])
                    for p in ps:
                        state, why = states.get(p["remote_id"], ("uploaded", ""))
                        late = time.time() - p.get("uploaded_at", time.time()) > PROCESSING_MAX
                        if state == "processed" or (state == "uploaded" and late):
                            p.update(status="posted", processing=False, posted_at=time.time(), error=None)
                            creators.log(p["creator"], f"Posted to {p['account_name']}: {p.get('title', '')}")
                        elif state in ("failed", "rejected", "deleted"):
                            msg = REASONS.get(why) or ("The video was deleted on YouTube." if state == "deleted"
                                                       else f"YouTube couldn't finish the video ({why or state}).")
                            p.update(status="failed", processing=False, error=msg)
                            creators.log(p["creator"], f"Post failed on {p['account_name']}: {msg}")
                            alerts.notify(f"post failed on {p['account_name']} ({p.get('title', '')}): {msg}",
                                          kind="post")
                        else:
                            continue        # still processing: asked again in 20 seconds
                        _mirror(p)
        except Exception:  # noqa: BLE001 - asked again in 20 seconds
            pass
    if waiting:
        _save()


def _processing():
    while True:
        time.sleep(20)
        check_processing()


def _stats_for(recent):
    """Refresh view counts for one user's recent posts, asking each platform
    once per account where it allows that."""
    for aid in {p["account"] for p in recent if p["platform"] == "youtube"}:
        acc = accounts.get(aid)
        if acc:
            views = accounts.youtube_views(acc, [p["remote_id"] for p in recent if p["account"] == aid])
            for p in recent:
                if p["account"] == aid and p["remote_id"] in views:
                    p["views"] = views[p["remote_id"]]
    for p in recent:
        if p["platform"] != "instagram":
            continue
        acc = accounts.get(p["account"])
        if acc:
            views = accounts.instagram_views(acc, p["remote_id"])
            if views is not None:
                p["views"] = views


def _stats():
    while True:
        for uid in {p.get("user") for p in _posts if p.get("user")}:
            try:
                with ctx.as_user(uid):
                    _stats_for([p for p in _mine()
                                if p["status"] == "posted" and time.time() - p["posted_at"] < 14 * 86400])
            except Exception:  # noqa: BLE001 - refreshed again next round
                pass
        _save()
        time.sleep(1800)


def _own_post(pid, allowed, complaint):
    """One of the signed-in user's posts in one of ``allowed`` states, or a
    plain-language refusal. Caller holds the lock."""
    p = next((p for p in _mine() if p["id"] == pid), None)
    if not p or p["status"] not in allowed:
        raise ValueError(complaint)
    return p


def cancel(pid):
    with _lock:
        p = _own_post(pid, ("scheduled",), "Only posts that are still waiting can be cancelled.")
        p["status"] = "cancelled"
        _save()
    _mirror(p)


def retry(pid):
    with _lock:
        p = _own_post(pid, ("failed", "cancelled"), "Only failed or cancelled posts can be retried.")
        # The same clip may have been queued for this account again
        # since (cancelling frees it): retrying the old record as well
        # would post it twice.
        if any(other is not p and other["job"] == p["job"] and other["clip"] == p["clip"]
               and other["account"] == p["account"]
               and other["status"] in OPEN + ("posted",) for other in _mine()):
            raise ValueError("This clip is already queued for that account, "
                             "so this old post can't be retried as well.")
        p.update(status="scheduled", due_at=time.time(), tries=0, error=None)
        _save()
    _mirror(p)


def move(pid, at):
    """Give a waiting post a new time, picked on the schedule. The gap and
    daily cap do not apply: the time was chosen."""
    t = _when(at)
    with _lock:
        p = _own_post(pid, ("scheduled",), "Only posts that are still waiting can be moved.")
        p.update(due_at=t, waited=0)
        _save()
    _mirror(p)
    return _row(p, {})


def post_now(pid):
    """Send a waiting post straight away, even while posting is paused (the
    same as pressing Post now on a clip)."""
    with _lock:
        p = _own_post(pid, ("scheduled",), "Only posts that are still waiting can be posted now.")
        p.update(due_at=time.time(), now=True)
        _save()
    _mirror(p)


def waiting() -> int:
    """How many of the signed-in user's posts are still to go out: the count
    beside Schedule in the sidebar."""
    return sum(1 for p in _mine() if p["status"] in OPEN)


def posted() -> int:
    """How many of the signed-in user's posts have gone out: the sidebar
    turns its dot green when this grows."""
    return sum(1 for p in _mine() if p["status"] == "posted")


def _shown_at(p):
    """When a post counts as happening: when it went out, for posted ones,
    otherwise when it is due."""
    if p["status"] == "posted" and p.get("posted_at"):
        return p["posted_at"]
    return p["due_at"]


def _row(p, names) -> dict:
    """One post as the schedule shows it: never the owner's id, plus the
    clip's cover picture when it still exists."""
    row = {k: v for k, v in p.items() if k not in _HIDDEN}
    row["creator_name"] = names.get(p.get("creator"), "")
    row["at"] = _shown_at(p)
    job = jobs.get(p["job"])
    clip = _clip_of(job, p["clip"])
    row["cover"] = (f"/media/{job['id']}/{clip['cover']}?v={clip.get('version', 0)}"
                    if clip and clip.get("cover") else "")
    row["clip_ok"] = bool(clip and clip.get("status") == "done")
    return row


def schedule(start, end) -> dict:
    """Every post of the signed-in user whose time falls in [start, end):
    waiting ones by when they go out, posted ones by when they went out.
    Cancelled ones are included so the page can show them when asked."""
    try:
        start, end = float(start), float(end)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Pick the days to show.")
    if not (start == start and end == end) or end <= start or end - start > 62 * 86400:
        raise ValueError("Show at most two months at a time.")
    names = {c["id"]: c["name"] for c in creators.all_creators()}
    rows = [_row(p, names) for p in _mine() if start <= _shown_at(p) < end]
    rows.sort(key=lambda r: r["at"])
    settings = accounts.settings()
    return {"posts": rows, "paused": settings["paused"],
            "accounts": [{"id": a["id"], "platform": a["platform"], "name": a["name"]}
                         for a in accounts.list_accounts()],
            "waiting": waiting(), "day_limit": int(settings.get("day_limit", 3))}


def overview() -> dict:
    """The home page in one answer: each creator's state and numbers, the
    queue and recent results, and the last 14 days for the graph. About the
    signed-in user only."""
    today = _day(time.time())
    mine = _mine()
    all_creators, all_jobs = creators.all_creators(), jobs.list_jobs()
    rows = []
    for c in all_creators:
        clips = [k for j in all_jobs if j["creator"] == c["id"]
                 for k in j["clips"] if k.get("status") == "done"]
        ps = [p for p in mine if p["creator"] == c["id"]]
        views = sum(p["views"] or 0 for p in ps)
        rows.append({
            "id": c["id"], "name": c["name"],
            "state": "recording" if live.active_for(c["id"])
                     else "waiting" if c["auto_watch"] and c["channel"] else "idle",
            "autopost": c["autopost"] and bool(c["accounts"]),
            "clips_today": sum(1 for k in clips if _day(k.get("made_at", 0)) == today),
            "clips_total": len(clips),
            "posted_today": sum(1 for p in ps if p["status"] == "posted" and _day(p["posted_at"]) == today),
            "posted_total": sum(1 for p in ps if p["status"] == "posted"),
            "queued": sum(1 for p in ps if p["status"] in OPEN),
            "failed": sum(1 for p in ps if p["status"] == "failed"),
            "views": views, "earnings": round(views / 1000 * c["rate_per_1k"], 2)})
    names = {c["id"]: c["name"] for c in all_creators}
    queue = sorted((p for p in mine if p["status"] in OPEN), key=lambda p: p["due_at"])
    done = sorted((p for p in mine if p["status"] in ("posted", "failed")),
                  key=lambda p: -(p.get("posted_at") or p["due_at"]))[:15]
    show = [{**{k: v for k, v in p.items() if k != "user"}, "creator_name": names.get(p["creator"], "")}
            for p in queue + done]
    # Last 14 days, oldest first, for the home graph.
    days = [_day(time.time() - 86400 * i) for i in range(13, -1, -1)]
    made = dict.fromkeys(days, 0)
    sent = dict.fromkeys(days, 0)
    seen = dict.fromkeys(days, 0)
    for j in all_jobs:
        for k in j["clips"]:
            day = _day(k.get("made_at") or j["created"])
            if k.get("status") == "done" and day in made:
                made[day] += 1
    for p in mine:
        if p["status"] == "posted" and _day(p["posted_at"]) in sent:
            sent[_day(p["posted_at"])] += 1
            seen[_day(p["posted_at"])] += p["views"] or 0
    daily = [{"day": d, "clips": made[d], "posted": sent[d], "views": seen[d]} for d in days]
    return {"paused": accounts.settings()["paused"], "creators": rows, "posts": show, "daily": daily,
            "alerts": alerts.configured(), "recording": len(live.active_mine())}


def digest_text() -> str:
    """The daily summary as plain text, for the alert channels."""
    summary = overview()
    lines = ["ClipVault Studio daily summary"]
    for r in summary["creators"]:
        lines.append(f"- {r['name']}: {r['state']}, {r['clips_today']} clips today, {r['posted_today']} posted today, "
                     f"{r['queued']} waiting, {r['failed']} failed, {r['views']} views")
    if not summary["creators"]:
        lines.append("No creators set up yet.")
    if summary["paused"]:
        lines.append("Posting is paused.")
    return "\n".join(lines)


def start():
    """Recover from the last run and start the background loops. A post left
    mid-upload by a shutdown is failed honestly — it may or may not have
    arrived, so it is never silently retried — while one YouTube was still
    processing keeps waiting for YouTube's answer."""
    with _lock:
        for p in _posts:
            if p["status"] == "posting" and not p.get("processing"):
                p.update(status="failed",
                         error="The studio closed during this upload. Check the account, then retry.")
        _save()
    jobs.on_clip_ready.append(on_clip_ready)
    threading.Thread(target=_run, daemon=True).start()
    threading.Thread(target=_stats, daemon=True).start()
    threading.Thread(target=_processing, daemon=True).start()
    threading.Thread(target=alerts.digest_loop, args=(digest_text,), daemon=True).start()
    threading.Thread(target=alerts.keep_awake_loop,
                     args=(lambda: bool(live.active()) or any(p["status"] in OPEN for p in _posts),),
                     daemon=True).start()
