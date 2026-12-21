"""Account email over SMTP: confirm your address, reset your password, admin alerts.

Any provider that offers SMTP works (Resend, Postmark, Brevo, Amazon SES,
Google Workspace, ...). Configure it with CLIPVAULT_STUDIO_SMTP_HOST,
CLIPVAULT_STUDIO_SMTP_PORT (587 by default, 465 for implicit TLS),
CLIPVAULT_STUDIO_SMTP_USER, CLIPVAULT_STUDIO_SMTP_PASSWORD_FILE (a file
holding the password or API key) and CLIPVAULT_STUDIO_MAIL_FROM, for
example "ClipVault Studio <hello@yourdomain.com>".

Deliverability is mostly the sending domain's job, not this file's: publish
SPF and DKIM for the From domain (your provider gives you the records) and
a DMARC record, and send account mail from its own subdomain so it never
shares a reputation with marketing mail. What this file controls it keeps
boring and trustworthy: one clear action per email, a real plain-text part
that says the same thing as the HTML part, links only to this site, and no
unsubscribe header -- these are account and security messages, not a
mailing list, so there is nothing to unsubscribe from.

With no mail service configured nothing is sent. On a public (https) site
the link is kept out of the log, because a sign-in link must never sit in a
log file; on your own computer it is printed instead, so a local install
still works end to end.
"""
import base64
import html
import logging
import smtplib
import ssl
import threading
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid, parseaddr

from . import config

log = logging.getLogger("clipvault-studio.mail")

# PNG, not SVG: email apps do not render SVG. The picture travels inside
# the message (a cid: part), so it shows without loading anything remote.
LOGO = config.ROOT / "web" / "brand" / "logo-email.png"
LOGO_CID = "clipvault-studio-logo"

_FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
_NAVY = "#0A0F2E"
_RED = "#C8102E"


def ready() -> bool:
    """True when a mail service is configured well enough to try sending."""
    return bool(config.SMTP_HOST and config.MAIL_FROM)


def _logo_bytes():
    try:
        return LOGO.read_bytes() if LOGO.is_file() else None
    except OSError:
        return None


def _html(title: str, intro: str, button: str, link: str, outro: str,
          logo_src: str = "cid:" + LOGO_CID) -> str:
    """The branded email body.

    Tables and inline styles only -- that is the subset every email app
    renders the same way. The hidden first line is the preheader mail apps
    show next to the subject, so it repeats the intro rather than letting
    them scrape the logo's alt text. Every value is escaped: titles and
    intros can carry user-written text (admin alerts do).
    """
    esc = html.escape
    site = esc(config.PUBLIC_URL)
    href = esc(link)
    cell = f"font-family:{_FONT}"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light only"><title>{esc(title)}</title></head>
<body style="margin:0;padding:0;background:#EEF1FB;-webkit-text-size-adjust:100%">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:#EEF1FB">{esc(intro)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#EEF1FB"><tr><td align="center" style="padding:36px 14px">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px">
    <tr><td style="padding:0 6px 22px"><a href="{site}" style="text-decoration:none">
      <img src="{esc(logo_src)}" width="138" height="38" alt="ClipVault Studio" style="display:block;border:0;width:138px;height:38px"></a></td></tr>
    <tr><td style="background:#FFFFFF;border-radius:18px;border:1px solid #D5DDF1;padding:36px 34px">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
        <tr><td style="{cell};font-size:24px;line-height:1.25;font-weight:700;color:{_NAVY};padding-bottom:12px">{esc(title)}</td></tr>
        <tr><td style="{cell};font-size:16px;line-height:1.65;color:#333A67;padding-bottom:28px">{esc(intro)}</td></tr>
        <tr><td style="padding-bottom:28px">
          <table role="presentation" cellpadding="0" cellspacing="0"><tr><td style="border-radius:12px;background:{_RED}">
            <a href="{href}" style="display:inline-block;padding:14px 28px;{cell};font-size:16px;font-weight:700;color:#FFFFFF;text-decoration:none;border-radius:12px">{esc(button)}</a>
          </td></tr></table></td></tr>
        <tr><td style="{cell};font-size:14px;line-height:1.6;color:#515889;padding-bottom:22px">{esc(outro)}</td></tr>
        <tr><td style="border-top:1px solid #DDE4F5;padding-top:18px;{cell};font-size:12px;line-height:1.6;color:#6D76AD">
          Button not working? Copy this link into your browser:<br><a href="{href}" style="color:#8F0B21;word-break:break-all">{href}</a></td></tr>
      </table></td></tr>
    <tr><td align="center" style="padding:24px 10px 0;{cell};font-size:12px;line-height:1.7;color:#6D76AD">
      You're getting this because of your ClipVault Studio account. We only email you about your account.<br>
      <a href="{site}" style="color:#515889;text-decoration:underline">ClipVault Studio</a> &nbsp;·&nbsp;
      <a href="{site}/privacy" style="color:#515889;text-decoration:underline">Privacy</a> &nbsp;·&nbsp;
      <a href="{site}/terms" style="color:#515889;text-decoration:underline">Terms</a></td></tr>
  </table></td></tr></table></body></html>"""


def _text(title: str, intro: str, button: str, link: str, outro: str) -> str:
    """The plain-text part: the same message, footer included.

    Filters distrust HTML whose text part says something else, and some
    people read mail as text only, so nothing may live in one part alone.
    The link sits on its own line so mail apps wrap around it, not in it.
    """
    site = config.PUBLIC_URL
    return (f"{title}\n\n{intro}\n\n{button}:\n{link}\n\n{outro}\n\n"
            "You're getting this because of your ClipVault Studio account. "
            "We only email you about your account.\n"
            f"ClipVault Studio: {site}\nPrivacy: {site}/privacy\nTerms: {site}/terms\n")


def preview(title="Confirm your email",
            intro="Thanks for joining ClipVault Studio. Confirm this is your email address to start clipping.",
            button="Confirm my email", link=None,
            outro="The link works for 3 days. If you didn't sign up, you can ignore this email.") -> str:
    """The same email for viewing in a browser (admin page): the logo is
    inlined as a data URI so it shows without an email app to resolve cid:."""
    raw = _logo_bytes()
    inline = "data:image/png;base64," + base64.b64encode(raw).decode() if raw else ""
    return _html(title, intro, button, link or config.PUBLIC_URL + "/auth/verify?t=example",
                 outro, logo_src=inline)


def _one_address(to: str) -> bool:
    """Exactly one mailbox, spelled as given. Anything else -- a list, a
    display name smuggling a second address, a header break -- is refused,
    so an address field can never mail somebody extra."""
    return [addr for _name, addr in getaddresses([to])] == [to]


def _build(to: str, subject: str, title: str, intro: str, button: str,
           link: str, outro: str) -> EmailMessage:
    name, addr = parseaddr(config.MAIL_FROM)
    msg = EmailMessage()
    msg["From"] = formataddr((name or "ClipVault Studio", addr))
    msg["To"] = to
    # A subject is one header line; collapse any breaks a caller let in
    # (an alert title, say) instead of failing or splitting the header.
    msg["Subject"] = " ".join(str(subject).split())
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=addr.rsplit("@", 1)[-1] if "@" in addr else None)
    # RFC 3834: this was generated by a program, so auto-replies and
    # vacation responders should stay quiet instead of answering it.
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content(_text(title, intro, button, link, outro))
    msg.add_alternative(_html(title, intro, button, link, outro), subtype="html")
    raw = _logo_bytes()
    if raw:
        # Related part on the HTML alternative (the second payload).
        msg.get_payload()[1].add_related(raw, maintype="image", subtype="png",
                                         cid=f"<{LOGO_CID}>",
                                         filename="clipvault-studio.png",
                                         disposition="inline")
    return msg


def _deliver(msg: EmailMessage, subject: str, to: str) -> None:
    """One SMTP conversation. Port 465 is implicit TLS; every other port
    upgrades with STARTTLS before any credential crosses the wire."""
    context = ssl.create_default_context()
    try:
        if config.SMTP_PORT == 465:
            server = smtplib.SMTP_SSL(config.SMTP_HOST, 465, context=context, timeout=20)
        else:
            server = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20)
        with server:
            if config.SMTP_PORT != 465:
                server.starttls(context=context)
            if config.SMTP_USER:
                server.login(config.SMTP_USER, config.smtp_password())
            server.send_message(msg)
    except Exception as exc:  # noqa: BLE001 - reported, never raised into a request
        log.error("Could not send %r to %s: %s", subject, to, exc)
        print(f"[ClipVault Studio mail] could not send {subject!r} to {to}: {exc}", flush=True)


def send(to: str, subject: str, title: str, intro: str, button: str, link: str, outro: str) -> bool:
    """Queue one account email on a side thread; the caller never waits on SMTP.

    Returns False when the address is not a single mailbox or when no mail
    service is set up (the link then goes to the log, local installs only).
    True means handed to the sending thread, not delivered -- delivery
    failures are logged by that thread.
    """
    if not _one_address(to):
        log.warning("Not sending %r: %r is not a single email address", subject, to)
        return False
    if not ready():
        if config.HTTPS:      # a real site: a sign-in link must never sit in a log file
            log.warning("Email not set up, so nothing was sent: %s", subject)
        else:                 # on your own computer the link is printed so you can use it
            print(f"[ClipVault Studio mail] {subject} for {to}: {link}", flush=True)
        return False
    msg = _build(to, subject, title, intro, button, link, outro)
    threading.Thread(target=_deliver, args=(msg, subject, to),
                     daemon=True, name="clipvault-mail").start()
    return True
