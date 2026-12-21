"""In-app notifications: the bell in the sidebar.

Things worth knowing about without watching the screen: recordings
starting, finishing or failing, clips ready, posts that failed. Each one
is a row the owner can come back to, so a failure that happens while they
are away is still there, in plain words, when they return.
"""
import threading
import time

import sqlalchemy as sa

from . import ctx, db

__all__ = ["KEEP", "add", "mine", "unread", "read_all"]

KEEP = 100   # newest notifications kept per person

# Column widths from db.notices. Text is trimmed to fit here, in one place,
# rather than letting a long title fail the insert on stricter databases.
_KIND_MAX = 20
_TITLE_MAX = 160
_BODY_MAX = 400
_LINK_MAX = 200
_REF_MAX = 80

_UNREAD_TTL = 20   # seconds an unread count may be reused before recounting
_unread: dict = {}   # user -> (when counted, count)
_unread_lock = threading.Lock()


def _trim(value, limit: int) -> str:
    return str(value or "")[:limit]


def _forget_unread(uid) -> None:
    with _unread_lock:
        _unread.pop(uid, None)


def add(uid, kind: str, title: str, body: str = "", link: str = "", ref: str = None, conn=None):
    """Record a notification for `uid`. Nobody (a falsy uid) is a no-op.

    With `ref`, the same notification is only ever recorded once per user,
    which is how "you have been updated" survives restarts. Pass `conn` to
    write inside a transaction the caller already opened; otherwise this
    opens (and commits) its own.

    Only a notification that was actually stored wakes the owner's page up
    (ctx.bump) and clears their cached unread count: a duplicate ref, or a
    failed insert, changed nothing they can see.
    """
    if not uid:
        return
    # Trim the ref before both the duplicate check and the insert, so the
    # value looked up is always the value that would be stored.
    ref = _trim(ref, _REF_MAX) or None
    row = {
        "user_id": uid,
        "t": time.time(),
        "kind": _trim(kind, _KIND_MAX),
        "title": _trim(title, _TITLE_MAX),
        "body": _trim(body, _BODY_MAX),
        "link": _trim(link, _LINK_MAX),
        "ref": ref,
    }

    def store(c) -> bool:
        n = db.notices.c
        if ref and c.execute(
                sa.select(n.id).where(n.user_id == uid, n.ref == ref)).first():
            return False
        c.execute(db.notices.insert().values(**row))
        # Keep only the newest KEEP. The id breaks ties between rows written
        # in the same instant, so "newest" is never left to chance.
        stale = [r[0] for r in c.execute(
            sa.select(n.id).where(n.user_id == uid)
            .order_by(n.t.desc(), n.id.desc()).offset(KEEP))]
        if stale:
            c.execute(db.notices.delete().where(n.id.in_(stale)))
        return True

    if conn is not None:
        stored = store(conn)
    else:
        with db.engine.begin() as c:
            stored = store(c)
    if stored:
        _forget_unread(uid)
        ctx.bump(uid)


def mine(limit: int = 40) -> dict:
    """The current user's notifications, newest first, plus the unread total."""
    uid = ctx.uid()
    n = db.notices.c
    with db.engine.connect() as c:
        rows = c.execute(
            sa.select(db.notices).where(n.user_id == uid)
            .order_by(n.t.desc(), n.id.desc())
            .limit(max(0, int(limit)))).all()
        unread_total = c.execute(
            sa.select(sa.func.count()).select_from(db.notices)
            .where(n.user_id == uid, n.read_at.is_(None))).scalar()
    items = [{
        "id": r.id,
        "t": r._mapping["t"],   # "t" is not reachable as a plain attribute
        "kind": r.kind,
        "title": r.title,
        "body": r.body,
        "link": r.link,
        "read": bool(r.read_at),
    } for r in rows]
    return {"unread": int(unread_total or 0), "items": items}


def unread() -> int:
    """How many of the current user's notifications are still unread.

    The sidebar asks often, so the answer is reused for a few seconds;
    add() and read_all() clear it the moment it could change.
    """
    uid = ctx.uid()
    now = time.time()
    with _unread_lock:
        cached = _unread.get(uid)
    if cached and now - cached[0] < _UNREAD_TTL:
        return cached[1]
    n = db.notices.c
    with db.engine.connect() as c:
        count = int(c.execute(
            sa.select(sa.func.count()).select_from(db.notices)
            .where(n.user_id == uid, n.read_at.is_(None))).scalar() or 0)
    with _unread_lock:
        _unread[uid] = (now, count)
    return count


def read_all():
    """Mark every one of the current user's notifications as read."""
    uid = ctx.uid()
    n = db.notices.c
    with db.engine.begin() as c:
        c.execute(
            db.notices.update()
            .where(n.user_id == uid, n.read_at.is_(None))
            .values(read_at=time.time()))
    with _unread_lock:
        _unread[uid] = (time.time(), 0)
