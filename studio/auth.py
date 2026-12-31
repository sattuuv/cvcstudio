"""Who is signed in: email-and-password accounts, Sign in with Google, one-time
emailed links, and the session cookie that ties a browser to an account.

Security shape, in one place so it can be audited at a glance:

* Passwords are never stored. Only a salted scrypt hash is kept, in a string
  that carries its own cost parameters (``scrypt$n$r$p$salt$hash``), so old
  hashes keep verifying even if the cost is raised for new ones later.
* Session cookies and emailed links are long random tokens. The database
  holds only their sha256, so a leaked database cannot be replayed as a
  sign-in or a password reset.
* A reset link works once, for one hour; a confirmation link once, for three
  days. Asking for a new link kills the previous one for that purpose.
* Signing in answers the same way (and takes the same time) whether the
  email exists or not, and "forgot password" says nothing either way.
* Changing or resetting a password signs out every other session.
* Google sign-in trusts Google's stable account id (``sub``), not the email
  address, which can change hands.
"""
import collections
import hashlib
import hmac
import re
import secrets
import threading
import time
from urllib.parse import urlencode, urlparse

import httpx
import sqlalchemy as sa

from . import config, db, safe

COOKIE = "clipvault-studio_session"
# Deliberately stricter than the full email standard: no commas, semicolons,
# quotes, brackets or backslashes. Inside a mail header those characters can
# turn one address into several recipients.
EMAIL_RE = re.compile(r"^[^@\s,;:<>\"()\[\]\\]{1,64}@[^@\s,;:<>\"()\[\]\\]{1,180}\.[A-Za-z]{2,24}$")

# scrypt cost for new password hashes. Verification reads the cost back out of
# each stored hash, so this only affects passwords set from now on.
_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
_SCRYPT_MAXMEM = 64 * 1024 * 1024
_PASSWORD_MIN = 8
_PASSWORD_MAX = 200

_VERIFY_TTL = 3 * 86400        # confirmation links live three days
_RESET_TTL = 3600              # reset links live one hour
_STATE_TTL = 900               # a Google sign-in must finish within 15 minutes
_TOKEN_MAX = 200               # anything longer than this is not one of ours

_lock = threading.Lock()
_states: dict = {}             # Google redirect state -> (created at, next path)
_attempts = collections.defaultdict(collections.deque)   # throttle key -> attempt times


class AuthError(ValueError):
    """A sign-in problem with a message that is safe to show the person."""


# ------------------------------------------------------------------ passwords
def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, dklen=32,
                          maxmem=_SCRYPT_MAXMEM, n=n, r=r, p=p)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, **_SCRYPT)
    return "scrypt${n}${r}${p}${salt}${digest}".format(
        salt=salt.hex(), digest=digest.hex(), **_SCRYPT)


def verify_password(password: str, stored: str) -> bool:
    """True only if `password` matches the stored hash. A malformed or
    tampered stored value is simply "no match", never an error, and absurd
    cost parameters are refused up front so a corrupt row cannot make the
    server try to allocate gigabytes."""
    try:
        scheme, n, r, p, salt, expected = stored.split("$")
        n, r, p = int(n), int(r), int(p)
        if scheme != "scrypt" or not (2 <= n <= 2 ** 20 and 1 <= r <= 32 and 1 <= p <= 16):
            return False
        got = _scrypt(password, bytes.fromhex(salt), n, r, p)
        return hmac.compare_digest(got.hex(), expected)
    except Exception:  # noqa: BLE001 - any bad stored value means no match
        return False


# Checked when the email is unknown (or has no password), so sign-in takes the
# same time either way and timing cannot reveal which emails have accounts.
_DUMMY = hash_password(secrets.token_hex(8))


def _check_password_rules(password: str):
    if len(password) < _PASSWORD_MIN:
        raise AuthError("Use a password of at least 8 characters.")
    if len(password) > _PASSWORD_MAX:
        raise AuthError("That password is too long.")


# ------------------------------------------------------------------ throttling
def throttle(key: str, limit: int, window: int):
    """Allow `limit` uses of `key` per `window` seconds, then refuse.

    Callers pick the key (an address, an email, an account) and the budget.
    A refused attempt is not recorded, so being throttled does not extend
    the wait. The bookkeeping is capped so it cannot grow without limit.
    """
    now, key = time.time(), key[:200]
    with _lock:
        if len(_attempts) > 20000:
            stale = [k for k, q in _attempts.items() if not q or q[-1] < now - 3600]
            for k in stale:
                del _attempts[k]
        queue = _attempts[key]
        while queue and queue[0] < now - window:
            queue.popleft()
        if len(queue) >= limit:
            raise AuthError("Too many attempts. Wait a few minutes and try again.")
        queue.append(now)


# ------------------------------------------------------------------ accounts
def _normalise(email: str) -> str:
    return (email or "").strip().lower()


def _by_email(email: str):
    with db.engine.connect() as c:
        return c.execute(sa.select(db.users).where(db.users.c.email == email)).first()


def get_user(uid: str):
    with db.engine.connect() as c:
        return c.execute(sa.select(db.users).where(db.users.c.id == uid)).first()


def user_ids() -> list:
    """Every account that is not disabled (background work runs per account)."""
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.users.c.id).where(db.users.c.disabled == sa.false()))
        return [row[0] for row in rows]


def public(u) -> dict:
    """The account as the app may see it: no hash, no Google id, nothing secret."""
    return {"id": u.id, "email": u.email, "name": u.name or u.email.split("@")[0],
            "is_admin": bool(u.is_admin), "role": "admin" if u.is_admin else "user",
            "has_password": bool(u.password_hash), "google": bool(u.google_sub),
            "created_at": u.created_at, "verified": is_verified(u.id),
            "photo": _photo_stamp(u.id)}


def _create(email: str, name: str, password_hash=None, google_sub=None):
    """Insert a fresh account. Returns (user, is_the_first_account_ever).

    Every new account is a plain user; admins are granted by hand on the
    server (``python -m studio.admin grant <email>``), never at sign-up.
    """
    email = _normalise(email)
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise AuthError("Enter a valid email address.")
    uid = "u_" + secrets.token_hex(8)
    with db.engine.begin() as c:
        if c.execute(sa.select(db.users.c.id).where(db.users.c.email == email)).first():
            raise AuthError("There is already an account with that email. Sign in instead.")
        first = c.execute(sa.select(sa.func.count()).select_from(db.users)).scalar() == 0
        c.execute(db.users.insert().values(
            id=uid, email=email, name=(name or "").strip()[:120],
            password_hash=password_hash, google_sub=google_sub,
            is_admin=False, created_at=time.time()))
    config.user_dir(uid).mkdir(parents=True, exist_ok=True)
    if google_sub:
        mark_verified(uid)      # Google has already confirmed this address
    return get_user(uid), first


def signup(email: str, password: str, name: str = ""):
    _check_password_rules(password)
    return _create(email, name, password_hash=hash_password(password))


def login(email: str, password: str):
    u = _by_email(_normalise(email))
    if u and not u.password_hash and u.google_sub and not u.disabled:
        raise AuthError("This account uses Google. Choose Continue with Google, "
                        "or use Forgot password to add a password.")
    if not u or not u.password_hash:
        verify_password(password, _DUMMY)       # same timing, account or not
        raise AuthError("That email and password don't match.")
    if not verify_password(password, u.password_hash):
        raise AuthError("That email and password don't match.")
    if u.disabled:
        raise AuthError("This account has been disabled.")
    return get_user(u.id)


def change_password(uid: str, current: str, new: str, keep_token: str = ""):
    """Set a new password, proving the old one first when there is one.

    Every other session is signed out, so a stolen session dies with the old
    password; the browser doing the change (``keep_token``) stays signed in.
    """
    u = get_user(uid)
    _check_password_rules(new)
    if u is None:
        raise AuthError("Your current password is not right.")
    if u.password_hash:
        try:
            login(u.email, current)
        except AuthError:
            raise AuthError("Your current password is not right.") from None
    with db.engine.begin() as c:
        c.execute(db.users.update().where(db.users.c.id == uid)
                  .values(password_hash=hash_password(new)))
        c.execute(db.sessions.delete().where(
            db.sessions.c.user_id == uid,
            db.sessions.c.token_hash != _token_hash(keep_token)))
        # A reset link asked for before the change dies with the old
        # password too, or changing it after a compromise secures nothing.
        c.execute(db.email_tokens.delete().where(
            db.email_tokens.c.user_id == uid,
            db.email_tokens.c.purpose == "reset"))
    forget(uid)


# ------------------------------------------------------- email ownership, links
_verified: set = set()   # a confirmed address never becomes unconfirmed, so a yes is cached for good
_photos: dict = {}       # uid -> [checked at, (path, media type) or None, photo stamp]


def is_verified(uid: str) -> bool:
    if not config.VERIFY_EMAIL or uid in _verified:
        return True
    with db.engine.connect() as c:
        ok = bool(c.execute(sa.select(db.email_ok.c.user_id)
                            .where(db.email_ok.c.user_id == uid)).first())
    if ok:
        _verified.add(uid)
    return ok


def mark_verified(uid: str):
    with db.engine.begin() as c:
        already = c.execute(sa.select(db.email_ok.c.user_id)
                            .where(db.email_ok.c.user_id == uid)).first()
        if not already:
            c.execute(db.email_ok.insert().values(user_id=uid, verified_at=time.time()))
    _verified.add(uid)


def _h(token: str) -> str:
    """How a token is remembered: its sha256, never the token itself."""
    return hashlib.sha256(token.encode()).hexdigest()


_token_hash = _h


def _make_link(uid: str, purpose: str, ttl: int) -> str:
    """A fresh one-time link token. Issuing one retires any earlier link for
    the same purpose, and long-expired rows are swept while we are here."""
    token = secrets.token_urlsafe(32)
    now = time.time()
    with db.engine.begin() as c:
        c.execute(db.email_tokens.delete().where(
            db.email_tokens.c.user_id == uid, db.email_tokens.c.purpose == purpose))
        c.execute(db.email_tokens.delete().where(
            db.email_tokens.c.expires_at < now - 86400))
        c.execute(db.email_tokens.insert().values(
            token_hash=_h(token), user_id=uid, purpose=purpose, expires_at=now + ttl))
    return token


def _use_link(token: str, purpose: str) -> str:
    """Spend a one-time link and return the account it belongs to.

    The spend is a conditional update (only while still unused), so two
    requests racing with the same link cannot both succeed.
    """
    if not token or len(token) > _TOKEN_MAX:
        raise AuthError("That link isn't valid.")
    now = time.time()
    with db.engine.begin() as c:
        row = c.execute(sa.select(db.email_tokens).where(
            db.email_tokens.c.token_hash == _h(token),
            db.email_tokens.c.purpose == purpose)).first()
        if not row or row.used_at:
            raise AuthError("That link has already been used or isn't valid. Ask for a new one.")
        if row.expires_at < now:
            raise AuthError("That link has expired. Ask for a new one.")
        spent = c.execute(db.email_tokens.update().where(
            db.email_tokens.c.token_hash == row.token_hash,
            db.email_tokens.c.used_at.is_(None)).values(used_at=now))
        if spent.rowcount != 1:
            raise AuthError("That link has already been used or isn't valid. Ask for a new one.")
    return row.user_id


def send_verify(u) -> bool:
    from . import mailer
    link = f"{config.PUBLIC_URL}/auth/verify?t={_make_link(u.id, 'verify', _VERIFY_TTL)}"
    return mailer.send(u.email, "Confirm your email for ClipVault Studio", "Confirm your email",
                       "Thanks for joining ClipVault Studio. Confirm this is your email address to start clipping.",
                       "Confirm my email", link,
                       "The link works for 3 days. If you didn't sign up, you can ignore this email.")


def verify_link(token: str) -> str:
    uid = _use_link(token, "verify")
    mark_verified(uid)
    return uid


def forgot(email: str):
    """Email a reset link if the account exists. Silent either way, so this
    cannot be used to discover which addresses have accounts."""
    from . import mailer
    u = _by_email(_normalise(email))
    if not u or u.disabled:
        return
    link = f"{config.PUBLIC_URL}/reset?t={_make_link(u.id, 'reset', _RESET_TTL)}"
    mailer.send(u.email, "Reset your ClipVault Studio password", "Reset your password",
                "Someone asked to reset the password for this ClipVault Studio account. "
                "If that was you, choose a new one below.",
                "Choose a new password", link,
                "The link works for one hour. If you didn't ask for this, ignore this email "
                "and your password stays the same.")


def reset_password(token: str, new: str):
    # The new password is judged before the link is spent, so a too-short
    # password does not burn the one working link.
    _check_password_rules(new)
    uid = _use_link(token, "reset")
    u = get_user(uid)
    if u is None or u.disabled:
        # The link is spent either way: a disabled account's password
        # must not change under the admin who switched it off.
        raise AuthError("This account has been disabled.")
    with db.engine.begin() as c:
        c.execute(db.users.update().where(db.users.c.id == uid)
                  .values(password_hash=hash_password(new)))
        c.execute(db.sessions.delete().where(db.sessions.c.user_id == uid))
    forget(uid)
    mark_verified(uid)          # they proved they can read that inbox
    return get_user(uid)


# ------------------------------------------------------- no sign-in: one owner
LOCAL_ID = "u_local"
_local = None


def local_user():
    """With accounts switched off there is nothing to sign in to: everything
    belongs to one built-in owner who may do everything. If accounts were
    used here before, the oldest one becomes the owner, so nothing they made
    is lost when sign-in is turned off. The owner powers live in memory
    only: turning accounts back on must find that account exactly as it
    was, not silently promoted (or un-disabled) for good."""
    global _local
    if _local is not None:
        return _local
    with db.engine.begin() as c:
        u = c.execute(sa.select(db.users).order_by(db.users.c.created_at).limit(1)).first()
        if u is None:
            c.execute(db.users.insert().values(
                id=LOCAL_ID, email="you@localhost", name="You",
                is_admin=True, created_at=time.time()))
            uid = LOCAL_ID
        else:
            uid = u.id
    config.user_dir(uid).mkdir(parents=True, exist_ok=True)
    mark_verified(uid)
    row = get_user(uid)
    if row.is_admin and not row.disabled:
        _local = row
    else:
        from types import SimpleNamespace
        _local = SimpleNamespace(**{**row._mapping, "is_admin": True, "disabled": False})
    return _local


# ------------------------------------------------------------------ sessions
SESS_FOR = 20            # seconds a looked-up session is trusted from memory
_sess: dict = {}         # token hash -> (looked up at, user row)
_seen: dict = {}         # uid -> when last activity was written to the database


def start_session(uid: str, ip: str = "", agent: str = "") -> str:
    """A new session token for the cookie. Only its hash is stored; expired
    sessions are swept at the same time."""
    token = secrets.token_urlsafe(32)
    now = time.time()
    with db.engine.begin() as c:
        c.execute(db.sessions.insert().values(
            token_hash=_h(token), user_id=uid, created_at=now,
            expires_at=now + config.SESSION_DAYS * 86400,
            ip=(ip or "")[:64], agent=(agent or "")[:300]))
        c.execute(db.sessions.delete().where(db.sessions.c.expires_at < now))
    return token


def user_for(token: str, fresh: bool = False):
    """The signed-in user for a session cookie, or None.

    Answers come from memory for ``SESS_FOR`` seconds (this runs on almost
    every request); ``fresh=True`` always asks the database, which is what
    permission-sensitive areas do. Disabled accounts never resolve.
    """
    if not token or len(token) > _TOKEN_MAX:
        return None
    digest, now = _h(token), time.time()
    remembered = None if fresh else _sess.get(digest)
    if remembered and now - remembered[0] < SESS_FOR:
        return remembered[1]
    with db.engine.connect() as c:
        row = c.execute(
            sa.select(db.users)
            .join(db.sessions, db.sessions.c.user_id == db.users.c.id)
            .where(db.sessions.c.token_hash == digest,
                   db.sessions.c.expires_at > now,
                   db.users.c.disabled == sa.false())).first()
    if row is None:
        _sess.pop(digest, None)
        return None
    if len(_sess) > 50000:
        for key in [k for k, v in list(_sess.items()) if now - v[0] > SESS_FOR]:
            _sess.pop(key, None)
    _sess[digest] = (now, row)
    return row


def forget(uid: str):
    """Drop remembered sessions for an account whose sign-in state changed
    (signed out everywhere, disabled, new password)."""
    for key in [k for k, v in list(_sess.items()) if v[1].id == uid]:
        _sess.pop(key, None)


def seen_recently(uid: str) -> bool:
    return time.time() - _seen.get(uid, 0) < 300


def touch(uid: str):
    """Record activity, at most once every five minutes per account, and
    never let bookkeeping fail the request that triggered it."""
    now = time.time()
    if now - _seen.get(uid, 0) < 300:
        return
    _seen[uid] = now
    try:
        with db.engine.begin() as c:
            c.execute(db.users.update().where(db.users.c.id == uid).values(last_seen=now))
    except Exception:  # noqa: BLE001
        pass


def end_session(token: str):
    _sess.pop(_h(token or ""), None)
    with db.engine.begin() as c:
        c.execute(db.sessions.delete().where(db.sessions.c.token_hash == _h(token or "")))


def cookie_args(token: str) -> dict:
    """The session cookie: invisible to page scripts, withheld from cross-site
    posts, and sent only over HTTPS when the site itself is HTTPS."""
    return {"key": COOKIE, "value": token, "max_age": config.SESSION_DAYS * 86400,
            "httponly": True, "samesite": "lax", "secure": config.HTTPS, "path": "/"}


# ------------------------------------------------------- Sign in with Google
def google_ready() -> bool:
    return all(config.google_client())


def _safe_next(path: str) -> str:
    """Where to land after sign-in: a path on this site, never another site.
    A leading ``//`` or backslash would be read by browsers as a different
    host, so those fall back to the app."""
    path = (path or "")[:200]
    return path if re.fullmatch(r"/(?![/\\])[^\\\t\r\n]*", path) else "/app"


def google_url(next_path: str = "/app") -> tuple:
    """(address to send the browser to, one-time state for its cookie).

    The state is remembered server-side for 15 minutes and spent on return;
    the server also pins it in a cookie, so only the browser that started
    sign-in can finish it.
    """
    client_id, _secret = config.google_client()
    state = secrets.token_urlsafe(24)
    now = time.time()
    with _lock:
        for key in [k for k, v in _states.items() if v[0] < now - _STATE_TTL]:
            _states.pop(key, None)
        if len(_states) > 5000:      # someone hammering the start link
            oldest = sorted(_states, key=lambda k: _states[k][0])[:2500]
            for key in oldest:
                _states.pop(key, None)
        _states[state] = (now, _safe_next(next_path))
    query = urlencode({
        "client_id": client_id,
        "redirect_uri": config.PUBLIC_URL + "/auth/google/callback",
        "response_type": "code", "scope": "openid email profile",
        "state": state, "prompt": "select_account"})
    return f"https://accounts.google.com/o/oauth2/v2/auth?{query}", state


def _google_profile(code: str) -> dict:
    """Trade the one-time code for Google's word on who this is."""
    client_id, secret = config.google_client()
    token_reply = httpx.post("https://oauth2.googleapis.com/token", timeout=30, data={
        "code": code, "client_id": client_id, "client_secret": secret,
        "grant_type": "authorization_code",
        "redirect_uri": config.PUBLIC_URL + "/auth/google/callback"})
    if token_reply.status_code != 200:
        raise AuthError("Google sign-in failed. Try again.")
    try:
        access = token_reply.json()["access_token"]
    except Exception:  # noqa: BLE001 - a reply we cannot use is a failed sign-in
        raise AuthError("Google sign-in failed. Try again.") from None
    profile_reply = httpx.get("https://openidconnect.googleapis.com/v1/userinfo",
                              timeout=30, headers={"Authorization": f"Bearer {access}"})
    if getattr(profile_reply, "status_code", 200) != 200:
        raise AuthError("Google did not confirm that email address.")
    try:
        info = profile_reply.json()
    except Exception:  # noqa: BLE001
        raise AuthError("Google did not confirm that email address.") from None
    if not info.get("email") or not info.get("email_verified") or not info.get("sub"):
        raise AuthError("Google did not confirm that email address.")
    return info


def google_finish(code: str, state: str):
    """Finish Google sign-in. Returns (user, is_first_user, next path).

    The Google account id (``sub``) is the identity. The email is only a way
    to find an older password account on first link, and only when that
    account is not already linked to a different Google identity. Linking
    drops the old password and its sessions: that password was set without
    proving ownership of the address, so only the Google owner keeps access.
    """
    with _lock:
        started = _states.pop(state, None)
    if not started:
        raise AuthError("That sign-in link has expired. Try again.")
    info = _google_profile(code)
    email, sub = info["email"].lower(), info["sub"]
    with db.engine.begin() as c:
        u = c.execute(sa.select(db.users).where(db.users.c.google_sub == sub)).first()
        if u is None:
            u = c.execute(sa.select(db.users).where(db.users.c.email == email)).first()
            if u is not None and u.google_sub and u.google_sub != sub:
                raise AuthError("This email address is already linked to a different Google account.")
        if u is not None and not u.google_sub:
            c.execute(db.users.update().where(db.users.c.id == u.id)
                      .values(google_sub=sub, password_hash=None))
            c.execute(db.sessions.delete().where(db.sessions.c.user_id == u.id))
            c.execute(db.email_tokens.delete().where(
                db.email_tokens.c.user_id == u.id,
                db.email_tokens.c.purpose == "reset"))
    picture = info.get("picture") or ""
    if u is not None:
        forget(u.id)
        if u.disabled:
            raise AuthError("This account has been disabled.")
        mark_verified(u.id)
        save_photo(u.id, picture)
        return get_user(u.id), False, started[1]
    u, first = _create(email, info.get("name") or "", google_sub=sub)
    save_photo(u.id, picture)
    return u, first, started[1]


# ------------------------------------------------------- profile photo (Google)
PHOTO_TYPES = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG": "image/png", b"RIFF": "image/webp"}
_PHOTO_MAX = 400_000


def _photo_kind(head: bytes):
    return next((kind for magic, kind in PHOTO_TYPES.items() if head.startswith(magic)), None)


def _google_photo_host(url: str) -> bool:
    # https on Google's image hosts, normal port, no userinfo.
    return safe.url_is_public(url, hosts=("googleusercontent.com",), schemes=("https",))


def save_photo(uid: str, url: str):
    """Keep a small copy of the Google profile photo so the app can serve it
    from its own address. Best effort only: anything unexpected — a different
    host, a redirect away from Google's image servers, an oversized or
    non-picture reply — leaves the account without a photo, never an error.
    """
    try:
        if not _google_photo_host(url):
            return
        small = url.split("=s")[0] + "=s128-c" if "=s" in url else url + "=s128-c"
        # Redirects are followed by hand, each hop checked BEFORE it is
        # requested: checking only the final address (the old way) meant
        # a redirect to a private address was fetched first and refused
        # afterwards. The body is streamed with a cap and a deadline,
        # never read whole and sliced.
        from urllib.parse import urljoin
        deadline = time.monotonic() + 10
        address, data = small, None
        for _hop in range(4):
            if not _google_photo_host(address):
                return
            with httpx.stream("GET", address,
                              timeout=max(0.1, deadline - time.monotonic())) as reply:
                if reply.status_code in (301, 302, 303, 307, 308):
                    address = urljoin(address, reply.headers.get("location") or "")
                    continue
                if reply.status_code != 200:
                    return
                data = safe.read_capped(reply, _PHOTO_MAX, deadline)
                break
        if not data or not _photo_kind(data):
            return
        (config.user_dir(uid) / "photo.img").write_bytes(data)
        _photos.pop(uid, None)
    except Exception:  # noqa: BLE001
        pass


def photo(uid: str):
    """(path, media type) of the saved photo, or None. The disk is checked at
    most every two minutes; the file's own first bytes decide its type."""
    remembered = _photos.get(uid)
    if remembered and time.time() - remembered[0] < 120:
        return remembered[1]
    path = config.user_dir(uid) / "photo.img"
    found = None
    if path.is_file():
        with path.open("rb") as fh:
            kind = _photo_kind(fh.read(4))
        found = (path, kind) if kind else None
    stamp = int(found[0].stat().st_mtime) if found else 0
    _photos[uid] = [time.time(), found, stamp]
    return found


def _photo_stamp(uid: str) -> int:
    """Changes whenever the photo does, so the app can cache-bust its address."""
    return _photos[uid][2] if photo(uid) else 0
