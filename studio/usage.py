"""Where the AI tokens went: one row per call, kept for the usage page.

This is a ledger, not a meter. Nothing here is charged for and nothing
is limited -- the AI key belongs to whoever runs this server and their
AI service bills them directly. The record exists so that person (and
each user, for their own calls) can see what the tokens were spent on:
which job, for which creator, and how the days add up.
"""
from __future__ import annotations

import threading
import time

import sqlalchemy as sa

from . import ai, config, ctx, db  # noqa: F401  (config kept for importers)

# Which creator and video the calls on the current thread belong to.
# Pipeline threads set this once per job instead of threading two extra
# arguments through every AI helper.
_where = threading.local()

# user id -> (counted at, the brief numbers). Every page asks for the
# brief, so it is counted at most once every few seconds per user and
# dropped the moment that user makes another AI call.
_brief: dict = {}
_brief_lock = threading.Lock()
_BRIEF_FRESH = 10          # seconds a counted brief may be handed out again
_PROBLEM_FRESH = 6 * 3600  # how long an AI failure stays on show
_DAY = 86400


def set_context(creator=None, where=None):
    """Say which creator and video this thread's AI calls are for, until changed."""
    _where.creator = creator
    _where.where = where


def record(tokens_in: int, tokens_out: int, purpose: str):
    """Write down one AI call for whoever is signed in on this thread.

    Calls with nobody signed in (a background probe, say) are not kept:
    there is no page they could ever be shown on.
    """
    uid = ctx.uid_or_none()
    if not uid:
        return
    row = {
        "user_id": uid,
        "t": time.time(),
        # A provider reporting a negative count is confused, not owed.
        "tokens_in": max(0, int(tokens_in)),
        "tokens_out": max(0, int(tokens_out)),
        "purpose": purpose[:60],
        "creator": getattr(_where, "creator", None),
        "place": (getattr(_where, "where", None) or "")[:200],
    }
    with db.engine.begin() as conn:
        conn.execute(db.usage.insert().values(**row))
    forget(uid)      # the numbers on their pages just changed
    ctx.bump(uid)


def forget(uid: str):
    """Drop one user's counted brief, so the next look recounts it."""
    with _brief_lock:
        _brief.pop(uid, None)


def forget_all():
    """The AI settings changed: every page should say so on its next look."""
    with _brief_lock:
        _brief.clear()


def _day(t) -> str:
    """The local calendar day a moment falls on, as YYYY-MM-DD."""
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _tokens():
    """Tokens in plus tokens out, as a column expression."""
    return db.usage.c.tokens_in + db.usage.c.tokens_out


def _counted(conn, uid: str, since: float | None = None) -> tuple[int, int]:
    """(calls, tokens) for one user, optionally only since a moment."""
    cols = db.usage.c
    query = sa.select(sa.func.count(), sa.func.coalesce(sa.func.sum(_tokens()), 0)).where(
        cols.user_id == uid
    )
    if since is not None:
        query = query.where(cols.t >= since)
    calls, tokens = conn.execute(query).first()
    return int(calls), int(tokens)


def brief() -> dict:
    """The few numbers every page shows, counted at most every ten seconds.

    Also carries whether the AI is ready and, for a while after one, the
    last thing that went wrong with it -- that is what turns a silent
    failure into something the person can act on.
    """
    uid, now = ctx.uid(), time.time()
    with _brief_lock:
        held = _brief.get(uid)
    if held and now - held[0] < _BRIEF_FRESH:
        return dict(held[1])

    today = time.localtime(now)
    midnight = time.mktime(today[:3] + (0, 0, 0, 0, 0, -1))
    with db.engine.connect() as conn:
        calls, tokens = _counted(conn, uid, since=midnight)

    problem = ai.problem["text"]
    if problem and now - ai.problem["at"] >= _PROBLEM_FRESH:
        problem = ""
    out = {
        "ready": ai.ready(),
        "provider": ai.label(),
        "model": (ai.models() or [""])[0],
        "today_calls": calls,
        "today_tokens": tokens,
        "problem": problem,
    }
    with _brief_lock:
        _brief[uid] = (now, out)
    return dict(out)


def _grouped(conn, uid: str, column) -> list:
    """(key, tokens, calls) rows for one user, grouped by a column."""
    cols = db.usage.c
    query = (
        sa.select(column, sa.func.sum(_tokens()), sa.func.count())
        .where(cols.user_id == uid)
        .group_by(column)
    )
    return [(key, int(tokens or 0), calls) for key, tokens, calls in conn.execute(query)]


def summary(creator_names: dict) -> dict:
    """Everything the AI usage page shows, for the signed-in user.

    ``creator_names`` maps creator ids to the names to display; calls
    that belong to no creator (or a creator since removed) are gathered
    under "No creator" rather than dropped.
    """
    uid, now = ctx.uid(), time.time()
    cols = db.usage.c

    # The last thirty local days, oldest first, every day present even
    # when nothing happened on it -- the chart should show the gaps.
    # Calendar days, not 24-hour steps: across a clock change a fixed
    # step skips a day (or repeats one) and its tokens vanish.
    from datetime import date, timedelta
    today = date.fromtimestamp(now)
    days = [(today - timedelta(days=back)).isoformat() for back in range(29, -1, -1)]
    daily = {day: [0, 0] for day in days}  # day -> [tokens, calls]

    with db.engine.connect() as conn:
        calls_total, tokens_total = _counted(conn, uid)

        by_purpose = sorted(
            ([purpose, tokens, calls] for purpose, tokens, calls in _grouped(conn, uid, cols.purpose)),
            key=lambda row: -row[1],
        )

        creators: dict[str, list] = {}
        for creator, tokens, calls in _grouped(conn, uid, cols.creator):
            name = creator_names.get(creator, "No creator") if creator else "No creator"
            bucket = creators.setdefault(name, [0, 0])
            bucket[0] += tokens
            bucket[1] += calls
        by_creator = sorted(
            ([name, tokens, calls] for name, (tokens, calls) in creators.items()),
            key=lambda row: -row[1],
        )

        # A day of slack on the look-back: the oldest day shown starts
        # before "thirty days ago" whenever it is not yet midnight.
        recent_rows = conn.execute(
            sa.select(cols.t, cols.tokens_in, cols.tokens_out).where(
                cols.user_id == uid, cols.t >= now - 31 * _DAY
            )
        )
        for when, tokens_in, tokens_out in recent_rows:
            bucket = daily.get(_day(when))
            if bucket is not None:
                bucket[0] += int(tokens_in) + int(tokens_out)
                bucket[1] += 1

        newest = conn.execute(
            sa.select(db.usage).where(cols.user_id == uid).order_by(cols.t.desc()).limit(60)
        )
        recent = [
            {
                "t": row._mapping["t"],
                "tokens": int(row.tokens_in) + int(row.tokens_out),
                "purpose": row.purpose,
                "where": row.place,
                "creator_name": creator_names.get(row.creator, "") if row.creator else "",
            }
            for row in newest
        ]

    return {
        **brief(),
        "calls_total": calls_total,
        "tokens_total": tokens_total,
        "daily": [{"day": day, "tokens": daily[day][0], "calls": daily[day][1]} for day in days],
        "by_purpose": by_purpose,
        "by_creator": by_creator,
        "recent": recent,
    }
