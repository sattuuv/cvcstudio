"""Which user the current code is running for.

Web requests get it from the session cookie (set by the middleware in
server.py). Background threads have no request, so they set it themselves
from the job, recording or post they are working on. Every module that
touches user data asks here, which is what keeps one user's creators, clips
and accounts away from another's.

The answer lives in a context variable, so it follows the request (or the
async task) it was set for and never leaks into a neighbouring one. Plain
threads are the exception: they start with an empty context, which is what
bind() below is for.
"""
import collections
import contextlib
import contextvars
import functools
import threading

__all__ = ["NoUser", "uid", "uid_or_none", "set_uid", "as_user", "bind",
           "bump", "version"]

# jobs.py and server.py set/reset this directly around work they own, so the
# name and its meaning are part of the contract, private-looking or not.
_uid = contextvars.ContextVar("clipvault-studio_uid", default=None)


class NoUser(RuntimeError):
    """Raised when code asks who is asking and nobody is signed in here."""


def uid() -> str:
    """The current user's id, or NoUser when there is no signed-in user."""
    current = _uid.get()
    if current is None:
        raise NoUser("No signed-in user in this context")
    return current


def uid_or_none():
    """The current user's id, or None instead of raising."""
    return _uid.get()


def set_uid(u):
    """For a thread that works for one user for its whole life.

    Returns the context token, so a caller that does need to undo it can
    pass it to _uid.reset() exactly as with as_user().
    """
    return _uid.set(u)


@contextlib.contextmanager
def as_user(u):
    """Run the block as user `u`, then put back whoever was there before."""
    token = _uid.set(u)
    try:
        yield u
    finally:
        _uid.reset(token)


def bind(fn):
    """Wrap fn so it runs as the current user, even on another thread.

    Threads do not inherit the context, so the user is captured now and
    restored inside the wrapper, then removed again afterwards so a pooled
    thread never keeps acting for the previous job's owner.
    """
    captured = _uid.get()

    @functools.wraps(fn)
    def run(*args, **kwargs):
        token = _uid.set(captured)
        try:
            return fn(*args, **kwargs)
        finally:
            _uid.reset(token)

    return run


# A number per user that goes up whenever something they can see changes (a
# job, a creator, an account). The page sends back the number it last saw;
# if it is the same, the server answers "nothing new" without touching the
# disk or building anything. With many people online this is what keeps the
# page checks cheap. Bumps arrive from request handlers and background
# threads at the same time, so the counter is guarded by a lock rather than
# relying on += happening to be atomic enough.
_ver = collections.defaultdict(int)
_ver_lock = threading.Lock()


def bump(u=None):
    """Mark that user `u` (default: the current user) has something new.

    Returns the user's new version number, or None when there is no user to
    bump (background work with nobody attached is simply not counted).
    """
    target = u or _uid.get()
    if not target:
        return None
    with _ver_lock:
        _ver[target] += 1
        return _ver[target]


def version(u=None) -> int:
    """User `u`'s current version number (default: the current user)."""
    target = u or uid()
    with _ver_lock:
        # .get, not _ver[target]: merely asking must not create an entry
        # for every id that is ever polled.
        return _ver.get(target, 0)
