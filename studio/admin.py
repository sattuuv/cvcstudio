"""The admin-only side of ClipVault Studio: dashboard numbers and account switches.

Being an admin is exactly one thing: the ``is_admin`` flag on a row of
the users table. No request can set it and no email address is special
in code. It changes only by hand, on the server:

    python -m studio.admin list
    python -m studio.admin grant someone@example.com
    python -m studio.admin revoke someone@example.com

An admin sees accounts and AI usage. Nobody's videos, clips or connected
accounts are visible from here.
"""

import shutil
import sys
import time
from collections import defaultdict

import sqlalchemy as sa

from . import config, db

DAY = 86400


class Refused(ValueError):
    """An admin action that is not allowed; ``status`` is the HTTP status
    the route should answer with."""

    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def _day(t) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _log(c, admin_id: str, action: str, target_id: str = None, detail: str = ""):
    """Append one row to the admin audit log, inside the caller's transaction."""
    c.execute(db.admin_log.insert().values(
        t=time.time(), admin_id=admin_id, action=action[:30],
        target_id=target_id, detail=detail[:300]))


# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------

def _daily_series(c, now: float) -> dict:
    """The last 30 local days, oldest first, each with signups and AI use."""
    users, usage = db.users.c, db.usage.c
    days = [_day(now - DAY * i) for i in range(29, -1, -1)]
    daily = {d: {"day": d, "signups": 0, "tokens": 0, "calls": 0} for d in days}
    for (created,) in c.execute(sa.select(users.created_at).where(users.created_at >= now - 31 * DAY)):
        bucket = daily.get(_day(created))
        if bucket is not None:
            bucket["signups"] += 1
    # One grouped query for the month's AI calls rather than pulling every
    # call into Python: each day is a [start, next start) window, and a
    # CASE expression labels each call with its day.
    starts = [time.mktime(time.strptime(d, "%Y-%m-%d")) for d in days]
    ends = starts[1:] + [None]
    windows = [(usage.t >= start if end is None else sa.and_(usage.t >= start, usage.t < end), day)
               for start, end, day in zip(starts, ends, days)]
    day_of = sa.case(*windows, else_="")
    tokens = usage.tokens_in + usage.tokens_out
    grouped = c.execute(
        sa.select(day_of, sa.func.count(), sa.func.sum(tokens))
        .where(usage.t >= starts[0])
        .group_by(sa.literal_column("1")))
    for day, n_calls, n_tokens in grouped:
        bucket = daily.get(day)
        if bucket is not None:
            bucket["tokens"] += int(n_tokens or 0)
            bucket["calls"] += int(n_calls)
    return daily


def _job_counts(all_jobs):
    """Per-account video/clip counts, plus what is happening right now."""
    videos, clips = defaultdict(int), defaultdict(int)
    for job in all_jobs:
        videos[job["user"]] += 1
        clips[job["user"]] += sum(1 for clip in job["clips"] if clip.get("status") == "done")
    return videos, clips


def _now_box(all_jobs, on_air) -> dict:
    return {
        "videos_running": sum(1 for j in all_jobs if j["status"] == "running"),
        "videos_waiting": sum(1 for j in all_jobs if j["status"] == "queued"),
        "clips_making": sum(1 for j in all_jobs for k in j.get("clips", [])
                            if k.get("status") in ("queued", "rendering")),
        "live": len(on_air),
        "live_people": len({(s.job or {}).get("user") for s in on_air}),
        "live_per_user": config.MAX_LIVE_PER_USER,
        "live_total": config.MAX_LIVE_TOTAL,
    }


def _account_row(row, verified, used, videos, clips) -> dict:
    calls, tokens = used.get(row.id, (0, 0))
    return {
        "id": row.id, "email": row.email, "name": row.name,
        "role": "admin" if row.is_admin else "user",
        "disabled": bool(row.disabled),
        "verified": (not config.VERIFY_EMAIL) or row.id in verified,
        "google": bool(row.google_sub),
        "created_at": row.created_at, "last_seen": row.last_seen,
        "ai_calls": calls, "tokens": tokens,
        "videos": videos[row.id], "clips": clips[row.id],
    }


def _server_box() -> dict:
    from . import ai, auth, fetch_model, jobs, load, mailer, transcribe
    return {
        "speech_model": transcribe.model_ready(),
        "speech_more": {m[0]: fetch_model.ready(k)
                        for k, m in fetch_model.MODELS.items() if k != fetch_model.DEFAULT},
        "ai_key": ai.ready(), "ai_provider": ai.label(),
        "ai_model": (ai.models() or [""])[0],
        "google": auth.google_ready(), "mail": mailer.ready(),
        "free_gb": round(shutil.disk_usage(config.DATA_DIR).free / 1e9, 1),
        "load": load.state(), "running": jobs.running_now(),
        "waiting": jobs.waiting_total(),
        "database": config.DATABASE_URL.split(":", 1)[0].split("+")[0],
    }


def overview() -> dict:
    """Everything /admin shows at a glance. Also refreshes the cached
    account rows that user_list() pages through."""
    from . import jobs, live
    now = time.time()
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    usage = db.usage.c
    tokens = usage.tokens_in + usage.tokens_out
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.users).order_by(db.users.c.created_at.desc())).all()
        n_users = c.execute(sa.select(sa.func.count()).select_from(db.users)).scalar()
        verified = {r[0] for r in c.execute(sa.select(db.email_ok.c.user_id))}
        used = {r[0]: (r[1], int(r[2] or 0)) for r in c.execute(
            sa.select(usage.user_id, sa.func.count(), sa.func.sum(tokens)).group_by(usage.user_id))}
        calls_today = c.execute(sa.select(sa.func.count()).select_from(db.usage)
                                .where(usage.t >= midnight)).scalar()
        daily = _daily_series(c, now)
        by_purpose = [[r[0], r[1], int(r[2] or 0)] for r in c.execute(
            sa.select(usage.purpose, sa.func.count(), sa.func.sum(tokens))
            .group_by(usage.purpose).order_by(sa.func.sum(tokens).desc()).limit(12))]
        emails = {r.id: r.email for r in rows}
        log = [{"t": r._mapping["t"], "admin": emails.get(r.admin_id, ""), "action": r.action,
                "target": emails.get(r.target_id, ""), "detail": r.detail}
               for r in c.execute(sa.select(db.admin_log).order_by(db.admin_log.c.t.desc()).limit(40))]

    all_jobs = jobs.all_jobs()
    videos, clips = _job_counts(all_jobs)
    users = _rows_cache["users"] = [
        _account_row(r, verified, used, videos, clips) for r in rows]
    _rows_cache["t"] = time.time()

    def count(predicate):
        return sum(1 for x in users if predicate(x))

    totals = {
        "users": int(n_users),
        "verified": count(lambda x: x["verified"]),
        "disabled": count(lambda x: x["disabled"]),
        "admins": count(lambda x: x["role"] == "admin"),
        "signups_today": count(lambda x: x["created_at"] >= midnight),
        "signups_7d": count(lambda x: x["created_at"] >= now - 7 * DAY),
        "signups_30d": count(lambda x: x["created_at"] >= now - 30 * DAY),
        "active_7d": count(lambda x: (x["last_seen"] or 0) >= now - 7 * DAY),
        "ai_calls": sum(v[0] for v in used.values()),
        "ai_calls_today": int(calls_today),
        "tokens": sum(v[1] for v in used.values()),
        "videos": len(all_jobs),
        "clips": sum(clips.values()),
        "recording": len(live.active()),
        "working": sum(1 for j in all_jobs if j["status"] in ("queued", "running")),
    }
    return {"totals": totals, "daily": list(daily.values()), "by_purpose": by_purpose,
            "log": log, "now": _now_box(all_jobs, live.active()), "server": _server_box()}


# The account rows behind user_list(), rebuilt by overview() at most
# every 20 seconds so paging and searching stay cheap.
_rows_cache = {"t": 0.0, "users": []}
PER_PAGE = 50
SORTS = ("created_at", "last_seen", "tokens", "ai_calls", "videos", "clips")


def user_list(q: str = "", show: str = "all", sort: str = "created_at", page: int = 1) -> dict:
    """One page of accounts, searched and filtered across every account
    (not only the ones on screen)."""
    if time.time() - _rows_cache["t"] > 20:
        overview()
    rows = _rows_cache["users"]
    q = (q or "").strip().lower()[:100]
    if q:
        rows = [x for x in rows
                if q in x["email"].lower() or q in (x["name"] or "").lower() or q == x["id"].lower()]
    if show == "disabled":
        rows = [x for x in rows if x["disabled"]]
    elif show == "admins":
        rows = [x for x in rows if x["role"] == "admin"]
    sort = sort if sort in SORTS else "created_at"
    rows = sorted(rows, key=lambda x: x[sort] or 0, reverse=True)
    pages = max(1, -(-len(rows) // PER_PAGE))
    page = max(1, min(int(page or 1), pages))
    return {"users": rows[(page - 1) * PER_PAGE: page * PER_PAGE],
            "total": len(rows), "all": len(_rows_cache["users"]),
            "page": page, "pages": pages}


def user_detail(uid: str) -> dict:
    """One account's AI use. Not their videos, clips or connected accounts."""
    usage = db.usage.c
    tokens = usage.tokens_in + usage.tokens_out
    with db.engine.connect() as c:
        row = c.execute(sa.select(db.users).where(db.users.c.id == uid)).first()
        if not row:
            raise Refused("No such account", 404)
        recent = [{"t": x._mapping["t"], "tokens": int(x.tokens_in) + int(x.tokens_out),
                   "purpose": x.purpose}
                  for x in c.execute(sa.select(db.usage).where(usage.user_id == uid)
                                     .order_by(usage.t.desc()).limit(40))]
        by_purpose = [[x[0], int(x[1] or 0), x[2]] for x in c.execute(
            sa.select(usage.purpose, sa.func.sum(tokens), sa.func.count())
            .where(usage.user_id == uid)
            .group_by(usage.purpose).order_by(sa.func.sum(tokens).desc()))]
        devices = c.execute(sa.select(sa.func.count()).select_from(db.sessions).where(
            db.sessions.c.user_id == uid, db.sessions.c.expires_at > time.time())).scalar()
    return {"id": row.id, "email": row.email, "name": row.name,
            "role": "admin" if row.is_admin else "user", "disabled": bool(row.disabled),
            "created_at": row.created_at, "last_seen": row.last_seen,
            "signed_in_devices": int(devices), "recent": recent, "by_purpose": by_purpose}


# --------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------

def set_disabled(admin, uid: str, off) -> dict:
    """Switch an account off (signed out everywhere at once) or back on.
    An admin cannot switch off themselves or another admin, but switching
    one back on is allowed, or a disabled admin could never return."""
    if not isinstance(off, bool):
        raise Refused("Bad request.")
    with db.engine.begin() as c:
        target = c.execute(sa.select(db.users).where(db.users.c.id == uid)).first()
        if not target:
            raise Refused("No such account", 404)
        if off and target.id == admin.id:
            raise Refused("You can't disable your own account.")
        if off and target.is_admin:
            raise Refused("Admin accounts can't be disabled from here.")
        c.execute(db.users.update().where(db.users.c.id == uid).values(disabled=off))
        if off:
            c.execute(db.sessions.delete().where(db.sessions.c.user_id == uid))
            # Reset links die too: disabling a compromised account must
            # not leave a live link that changes its password.
            c.execute(db.email_tokens.delete().where(
                db.email_tokens.c.user_id == uid,
                db.email_tokens.c.purpose == "reset"))
        _log(c, admin.id, "disable" if off else "enable", uid)
    from . import auth
    auth.forget(uid)
    return {"ok": True, "disabled": off}


# --------------------------------------------------------------------------
# By hand, on the server
# --------------------------------------------------------------------------

def set_admin(email: str, on: bool) -> bool:
    """Grant or revoke the admin flag for an existing account. Revoking
    also signs that account out everywhere."""
    email = email.strip().lower()
    with db.engine.begin() as c:
        row = c.execute(sa.select(db.users).where(db.users.c.email == email)).first()
        if not row:
            return False
        c.execute(db.users.update().where(db.users.c.id == row.id).values(is_admin=on))
        if not on:
            c.execute(db.sessions.delete().where(db.sessions.c.user_id == row.id))
        _log(c, row.id, "role:admin" if on else "role:user", row.id,
             "set from the server command line")
    return True


def _cli(argv):
    db.init()
    if argv[:1] == ["list"]:
        with db.engine.connect() as c:
            for r in c.execute(sa.select(db.users).order_by(db.users.c.created_at)):
                role = "admin" if r.is_admin else "user "
                state = "disabled" if r.disabled else "        "
                print(f"{role:5}  {state}  {r.email}")
        return 0
    if len(argv) == 2 and argv[0] in ("grant", "revoke"):
        granting = argv[0] == "grant"
        if not set_admin(argv[1], granting):
            print(f"No account with the email {argv[1]}. They need to sign up first.")
            return 1
        print(f"{argv[1]} is now {'an admin' if granting else 'a normal user'}.")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
