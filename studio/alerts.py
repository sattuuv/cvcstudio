"""Getting word to a person when something happens.

Two optional phone channels live in Settings -- a Discord webhook and a
Telegram bot -- and every message also lands in the app's own bell, so
nothing depends on either outside service being set up. Sending is always
best-effort: a dead webhook must never stall recording or posting, so
callers either fire and forget (:func:`notify`) or get back a plain list
of what went wrong (:func:`send`, used by the Settings test button).
"""
from __future__ import annotations

import os
import threading
import time

import httpx

from . import accounts, auth, ctx

# Each service caps a message; stay a little under its ceiling so the
# prefix we add ("ClipVault Studio: ") can never push it over.
_DISCORD_LIMIT = 1900
_TELEGRAM_LIMIT = 3900
_TIMEOUT = 15  # seconds; an alert that takes longer than this is lost anyway


def _channels(settings: dict) -> tuple[bool, bool]:
    """Which phone channels are switched on: (discord, telegram)."""
    discord = bool(settings["discord_webhook"])
    telegram = bool(settings["telegram_token"] and settings["telegram_chat"])
    return discord, telegram


def configured() -> bool:
    """True when at least one phone channel is set up in Settings."""
    return any(_channels(accounts.settings()))


def _post_discord(webhook: str, text: str) -> str:
    """Send one Discord message; return a problem description, or ""."""
    try:
        reply = httpx.post(
            webhook,
            # allowed_mentions off: clip titles are other people's words and
            # must never be able to ping @everyone in someone's server.
            json={"content": text[:_DISCORD_LIMIT], "allowed_mentions": {"parse": []}},
            timeout=_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001 - reported, never raised
        return f"Discord: {str(exc)[:80]}"
    return f"Discord said {reply.status_code}" if reply.status_code >= 400 else ""


def _post_telegram(token: str, chat: str, text: str) -> str:
    """Send one Telegram message; return a problem description, or ""."""
    try:
        reply = httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": text[:_TELEGRAM_LIMIT]},
            timeout=_TIMEOUT,
        )
    except Exception:  # noqa: BLE001 - the error text would carry the bot token
        return "Telegram: could not connect"
    return f"Telegram said {reply.status_code}" if reply.status_code >= 400 else ""


def send(text: str) -> list:
    """Send to every configured channel now.

    Returns a list of problems -- empty when every configured channel
    accepted the message (or when none is configured).
    """
    settings = accounts.settings()
    discord, telegram = _channels(settings)
    problems = []
    if discord:
        problem = _post_discord(settings["discord_webhook"], text)
        if problem:
            problems.append(problem)
    if telegram:
        problem = _post_telegram(settings["telegram_token"], settings["telegram_chat"], text)
        if problem:
            problems.append(problem)
    return problems


def notify(text: str, kind: str = "live", link: str = ""):
    """Tell the signed-in user something happened, without waiting around.

    The bell entry is written straight away; the phone message goes out on
    a side thread so a slow network never holds up recording or posting.
    """
    try:
        from . import notices

        uid = ctx.uid_or_none()
        if uid:
            headline = text[:1].upper() + text[1:160]
            notices.add(uid, kind, headline, "", link)
    except Exception:  # noqa: BLE001 - the bell is a courtesy, not a gate
        pass
    if configured():
        worker = threading.Thread(
            target=ctx.bind(send), args=("ClipVault Studio: " + text,), daemon=True
        )
        worker.start()


def digest_loop(make_summary):
    """Once a day, at the hour each user picked, send them their summary.

    Runs forever on its own thread, waking every minute. ``last_digest``
    is stamped before sending, so a summary that fails halfway is not
    retried every minute for the rest of the hour.
    """
    while True:
        time.sleep(60)
        for uid in auth.user_ids():
            try:
                with ctx.as_user(uid):
                    settings = accounts.settings()
                    today = time.strftime("%Y-%m-%d")
                    due = (
                        configured()
                        and time.localtime().tm_hour == settings["digest_hour"]
                        and settings["last_digest"] != today
                    )
                    if due:
                        accounts.save_settings({"last_digest": today})
                        send(make_summary())
            except Exception:  # noqa: BLE001 - one user's digest must not stop the rest
                pass


def keep_awake_loop(is_busy):
    """Stop Windows falling asleep while work is recording or queued.

    ``is_busy`` is asked every half minute and the machine is only told
    when the answer changes. On a server there is nothing to do: servers
    do not go to sleep, so the loop returns at once.
    """
    if os.name != "nt":
        return
    import ctypes

    continuous, system_required = 0x80000000, 0x00000001
    set_state = ctypes.windll.kernel32.SetThreadExecutionState
    holding = None  # what we last asked Windows for; None = not asked yet
    while True:
        want = bool(is_busy())
        if want != holding:
            set_state(continuous | (system_required if want else 0))
            holding = want
        time.sleep(30)


# When each admin alert key was last sent, so the same trouble cannot
# mail every admin over and over. Guarded because several worker threads
# can raise the same alert at the same moment.
_admin_sent: dict = {}
_admin_lock = threading.Lock()


def _claim_admin_slot(key: str, every: float) -> bool:
    """True (once) when this alert key is due to go out again."""
    now = time.time()
    with _admin_lock:
        if now - _admin_sent.get(key, 0) < every:
            return False
        _admin_sent[key] = now
        # Keys are few and named in code, but drop long-dead ones anyway
        # so the table cannot grow for the life of the process.
        stale = [k for k, at in _admin_sent.items() if k != key and now - at > 86400]
        for k in stale:
            del _admin_sent[k]
    return True


def admins(key: str, title: str, body: str = "", link: str = "/admin", every: float = 1800):
    """Tell every admin at once, in the bell and by email.

    For trouble that stops ClipVault Studio working for everyone (the AI
    provider refusing calls, for one). The same ``key`` goes out at most
    once per ``every`` seconds, however often the trouble recurs, and the
    work happens on a side thread: raising an alert never breaks, or
    slows, the work that raised it.
    """
    if not _claim_admin_slot(key, every):
        return

    def run():
        try:
            import sqlalchemy as sa

            from . import config, db, mailer, notices

            people = db.users.c
            query = sa.select(people.id, people.email).where(
                people.is_admin == sa.true(), people.disabled == sa.false()
            )
            with db.engine.connect() as conn:
                rows = conn.execute(query).all()
            for uid, email in rows:
                notices.add(uid, "alert", title, body, link)
                if email:
                    mailer.send(
                        email,
                        "ClipVault Studio: " + title,
                        title,
                        body,
                        "Open ClipVault Studio",
                        config.PUBLIC_URL + link,
                        "This alert is sent at most once every half hour while the problem lasts.",
                    )
        except Exception:  # noqa: BLE001 - an alert must never break its raiser
            pass

    threading.Thread(target=run, daemon=True).start()
