"""What users tell us: bug reports, feature ideas, ratings, messages.

Everything lands in one small queue that admins read in the dashboard.
The taxonomy is deliberately tiny -- bug, idea, rating, other -- because
sorting feedback is only useful while it stays faster than reading it;
a kind nobody recognises is filed as a plain message rather than
refused, since the words matter more than the label the sender picked.

A message is "new" until an admin has had it on screen, "seen" until it
is dealt with, then "done". New and seen together are the open queue:
the work still waiting for someone. Messages nobody needs any more can
be removed for good, but only the ones an admin actually named -- a
message that arrived while the list was on screen is never swept away
unread.
"""
from __future__ import annotations

import time

import sqlalchemy as sa

from . import db, notices

KINDS = {"bug": "Bug report", "idea": "Feature idea", "other": "Message", "rating": "Rating"}
# The reasons offered after a star rating, low scores and high scores.
# They are stored as written, so renaming one here does not rewrite
# ratings already given.
LOW_REASONS = (
    "Clips aren't good enough",
    "Too slow",
    "Misses the best moments",
    "Captions are off",
    "Hard to use",
    "Something else",
)
HIGH_REASONS = (
    "Great clips",
    "Saves me time",
    "Live clipping",
    "Good captions",
    "Easy to use",
)
STATUSES = ("new", "seen", "done")
OPEN = ("new", "seen")  # still waiting for someone
SHOWN = 300             # most messages one listing (or one bulk action) covers

_MIN_MESSAGE = 3
_MAX_MESSAGE = 4000


class Refused(ValueError):
    """Feedback that cannot be taken as sent; the message says why, plainly."""


def _admin_ids(conn) -> list:
    """Every admin who should hear about new feedback."""
    people = db.users.c
    query = sa.select(people.id).where(
        people.is_admin == sa.true(), people.disabled == sa.false()
    )
    return [row[0] for row in conn.execute(query)]


def submit(uid: str, kind: str, message: str, page: str = "", context: str = "") -> dict:
    """File one message and tell every admin it arrived.

    The bell entries are written in the same transaction as the message
    itself, so an admin is never told about feedback that is not there
    -- and feedback is never filed silently because telling failed.
    """
    kind = str(kind or "").strip().lower()
    if kind not in KINDS:
        kind = "other"
    message = (message or "").strip()
    if len(message) < _MIN_MESSAGE:
        raise Refused("Write a few words so we know what you mean.")
    if len(message) > _MAX_MESSAGE:
        raise Refused("That's a bit long. Keep it under 4,000 characters.")

    now = time.time()
    with db.engine.begin() as conn:
        fid = conn.execute(
            db.feedback.insert().values(
                user_id=uid,
                t=now,
                kind=kind,
                message=message,
                page=(page or "")[:200],
                context=(context or "")[:1000],
                status="new",
                updated_at=now,
            )
        ).inserted_primary_key[0]
        who = (
            conn.execute(sa.select(db.users.c.email).where(db.users.c.id == uid)).scalar()
            or "someone"
        )
        for admin in _admin_ids(conn):
            notices.add(
                admin,
                "feedback",
                f"New {KINDS[kind].lower()} from {who}",
                message[:140],
                "/admin/feedback",
                conn=conn,
            )
    return {"id": fid}


def rate(uid: str, stars: int) -> dict:
    """Record a star rating the moment a star is clicked.

    Sent straight away, before any reasons are picked, so the rating
    reaches admins even if the person closes the pop-up and adds
    nothing else.
    """
    stars = int(stars)
    if not 1 <= stars <= 5:
        raise Refused("Pick from 1 to 5 stars.")
    shown = "★" * stars + "☆" * (5 - stars)
    return submit(uid, "rating", f"{shown} {stars}/5", "rating pop-up")


def _picked_reasons(reasons) -> list:
    """The offered reasons the person actually picked, each once, in order.

    Anything not on the offered list is dropped: the reasons are a
    tally admins can count, and free text has its own place below them.
    """
    allowed = set(LOW_REASONS) | set(HIGH_REASONS)
    picked: list[str] = []
    for reason in reasons or []:
        if reason in allowed and reason not in picked:
            picked.append(reason)
    return picked[:10]


def rate_more(uid: str, fid: int, reasons, text: str = "") -> bool:
    """Add the reasons and words after the stars onto that same rating.

    Returns False when there is nothing to add. The rating goes back to
    "new": an admin who saw the bare stars has not seen this yet. Only
    the person who gave the rating can add to it.
    """
    picked = _picked_reasons(reasons)
    text = (text or "").strip()[:2000]
    if not picked and not text:
        return False
    try:
        fid = int(fid)
    except (TypeError, ValueError):
        raise Refused("That rating could not be found.") from None

    cols = db.feedback.c
    with db.engine.begin() as conn:
        row = conn.execute(
            sa.select(cols.message).where(
                cols.id == fid, cols.user_id == uid, cols.kind == "rating"
            )
        ).first()
        if not row:
            raise Refused("That rating could not be found.")
        stars = row.message.split("\n")[0]
        body = stars
        if picked:
            body += "\nReasons: " + ", ".join(picked)
        if text:
            body += "\n" + text
        conn.execute(
            db.feedback.update()
            .where(cols.id == fid)
            .values(message=body, status="new", updated_at=time.time())
        )
    return True


def listing(status: str = "") -> dict:
    """Messages for the admin page, newest first.

    ``status`` is one of the three statuses, "open" for everything not
    done yet, or "" (or anything unrecognised) for all of them. Counts
    always cover the whole queue, not just the slice shown, and "open"
    totals the queue still waiting so the page need not add it up.
    """
    cols, people = db.feedback.c, db.users.c
    wanted_status = str(status or "").strip().lower()
    if wanted_status == "open":
        wanted = OPEN
    elif wanted_status in STATUSES:
        wanted = (wanted_status,)
    else:
        wanted = STATUSES

    query = (
        sa.select(db.feedback, people.email, people.name)
        .select_from(db.feedback.outerjoin(db.users, people.id == cols.user_id))
        .where(cols.status.in_(wanted))
        .order_by(cols.t.desc(), cols.id.desc())
        .limit(SHOWN)
    )
    with db.engine.connect() as conn:
        rows = conn.execute(query).all()
        counted = dict(
            conn.execute(sa.select(cols.status, sa.func.count()).group_by(cols.status)).all()
        )

    counts = {name: int(counted.get(name, 0)) for name in STATUSES}
    return {
        "items": [
            {
                "id": row.id,
                "t": row._mapping["t"],
                "kind": row.kind,
                "message": row.message,
                "page": row.page,
                "context": row.context,
                "status": row.status,
                "email": row.email or "",
                "name": row.name or "",
            }
            for row in rows
        ],
        "counts": counts,
        "open": counts["new"] + counts["seen"],
    }


def _ids(ids) -> list:
    """The message ids a bulk action names: whole numbers, each once.

    Capped at one listing's worth, matching what an admin could have
    had on screen when they asked.
    """
    try:
        return sorted({int(i) for i in (ids or [])})[:SHOWN]
    except (TypeError, ValueError):
        raise Refused("Those messages could not be read.") from None


def mark_seen(ids) -> int:
    """An admin has had these on screen: they are no longer new.

    Messages already seen or done are left alone, so having the list
    open twice never counts anything twice. Returns how many changed.
    """
    named = _ids(ids)
    if not named:
        return 0
    cols = db.feedback.c
    with db.engine.begin() as conn:
        changed = conn.execute(
            db.feedback.update()
            .where(cols.id.in_(named), cols.status == "new")
            .values(status="seen", updated_at=time.time())
        )
    return changed.rowcount


def remove(ids, admin_id: str) -> int:
    """Remove the named messages for good, and log that it happened.

    Only the ones named go: a message that arrived since the admin's
    list was drawn is never swept away unread.
    """
    named = _ids(ids)
    if not named:
        return 0
    with db.engine.begin() as conn:
        removed = conn.execute(
            db.feedback.delete().where(db.feedback.c.id.in_(named))
        ).rowcount
        if removed:
            conn.execute(
                db.admin_log.insert().values(
                    t=time.time(),
                    admin_id=admin_id,
                    action="feedback",
                    target_id=None,
                    detail=f"Removed {removed} feedback message{'' if removed == 1 else 's'}",
                )
            )
    return removed


def set_status(fid: int, status: str):
    """Move one message to a new status, or say plainly why not."""
    status = str(status or "").strip().lower()
    if status not in STATUSES:
        raise Refused("Unknown status.")
    with db.engine.begin() as conn:
        changed = conn.execute(
            db.feedback.update()
            .where(db.feedback.c.id == fid)
            .values(status=status, updated_at=time.time())
        )
        if changed.rowcount != 1:
            raise Refused("That message no longer exists.")
