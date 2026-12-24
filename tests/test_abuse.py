"""Abuse resistance and rate limits, against a throwaway server.

Usage: test_abuse.py <base url> <project root>"""
import os
import subprocess
import sys

import httpx

BASE = sys.argv[1]
PROJECT_ROOT = sys.argv[2]
OWN_ORIGIN = {"Origin": BASE}
failures = []


def verify(label, actual, expected):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


def new_client():
    # Everything here talks to this machine only. Environment proxies are
    # ignored on purpose: an IPv6 entry in NO_PROXY makes httpx 0.28.1
    # fail building its client (InvalidURL) before any check can run.
    return httpx.Client(base_url=BASE, timeout=60, trust_env=False)


member = new_client()
visitor = new_client()
signup = member.post(
    "/api/auth/signup",
    json={"email": "zed@example.com", "password": "test-pass-123", "name": "Zed"},
    headers=OWN_ORIGIN,
)
assert signup.status_code == 200, signup.text
verify(
    "signing up does not sign in before the email is confirmed",
    (signup.json().get("confirm"), member.get("/api/auth/me").status_code),
    (True, 200),
)
verify("...and no session came with it", member.get("/api/auth/me").json()["user"], None)
login = member.post(
    "/api/auth/login",
    json={"email": "zed@example.com", "password": "test-pass-123"},
    headers=OWN_ORIGIN,
)
verify(
    "signing in before confirming: refused, and told to confirm",
    (login.status_code, login.json().get("confirm")),
    (403, True),
)
verify(
    "the dashboard sends an unconfirmed visitor to sign in",
    member.get("/app", follow_redirects=False).status_code,
    lambda code: code in (302, 303, 307),
)

# Confirm the address the same way clicking the emailed link would.
confirm_script = (
    "import sqlalchemy as sa; from studio import auth, db; db.init(); "
    "auth.mark_verified(db.engine.connect().execute("
    "sa.select(db.users.c.id).where(db.users.c.email == 'zed@example.com')).scalar())"
)
subprocess.run(
    [sys.executable, "-c", confirm_script],
    cwd=PROJECT_ROOT, env=os.environ, check=True, capture_output=True,
)

# Oversized bodies are turned away before anything parses them.
oversized = b"x" * (300 * 1024)
json_headers = {**OWN_ORIGIN, "Content-Type": "application/json"}
verify(
    "300 KB login body refused (signed out)",
    visitor.post("/api/auth/login", content=oversized, headers=json_headers).status_code,
    413,
)
verify(
    "300 KB body to an unknown address refused",
    visitor.post("/api/auth/nothing-here", content=oversized).status_code,
    413,
)


def streamed_body():
    for _ in range(40):
        yield b"y" * 16384


verify(
    "chunked 640 KB body with no length refused",
    visitor.post("/api/auth/login", content=streamed_body(), headers=json_headers).status_code,
    lambda code: code in (413, 400),
)
verify(
    "normal login still works",
    member.post(
        "/api/auth/login",
        json={"email": "zed@example.com", "password": "test-pass-123"},
        headers=OWN_ORIGIN,
    ).status_code,
    200,
)

# The page's lightweight change check.
first_sync = member.get("/api/sync").json()
verify(
    "first sync sends everything",
    sorted(first_sync),
    ["accounts", "ai", "creators", "jobs", "unread", "v"],
)
second_sync = member.get("/api/sync", params={"v": first_sync["v"]}).json()
verify("second sync says nothing changed", second_sync, {"v": first_sync["v"]})
member.post("/api/creators", json={"name": "Sync Test"}, headers=OWN_ORIGIN)
third_sync = member.get("/api/sync", params={"v": first_sync["v"]}).json()
verify(
    "sync notices a new creator",
    [entry["name"] for entry in third_sync.get("creators", [])],
    ["Sync Test"],
)
verify(
    "sync needs a session",
    httpx.Client(base_url=BASE, trust_env=False).get("/api/sync").status_code,
    401,
)

# Now confirmed: malformed job requests of every flavour.
verify("verified now", member.get("/api/auth/me").json()["user"]["verified"], True)
for bad_options in (
    {"range_start": -5},
    {"range_start": 50, "range_end": 10},
    {"quality": "abc"},
    {"range_end": "NaN"},
):
    verify(
        f"options {bad_options} refused",
        member.post(
            "/api/jobs",
            json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "options": bad_options},
            headers=OWN_ORIGIN,
        ).status_code,
        400,
    )
for label, url in (
    ("non-video site refused", "http://169.254.169.254/latest/meta-data"),
    ("look-alike host refused", "https://youtube.com.evil.example/watch?v=1"),
    ("user@host trick refused", "https://youtube.com@127.0.0.1/x"),
):
    verify(label, member.post("/api/jobs", json={"url": url}, headers=OWN_ORIGIN).status_code, 400)
verify("no jobs were created by any of that", member.get("/api/jobs").json(), [])
verify(
    "upload of a non-video refused",
    member.post(
        "/api/upload",
        files={"file": ("a.exe", b"MZ" + b"0" * 1000, "application/octet-stream")},
        headers=OWN_ORIGIN,
    ).status_code,
    400,
)

# Google sign-in cannot be completed from a different browser.
verify(
    "google callback without the browser's cookie",
    visitor.get(
        "/auth/google/callback",
        params={"code": "x", "state": "y"},
        follow_redirects=False,
    ).headers.get("location"),
    "/login?error=google",
)

# Caching: current copies answer "not modified"; private pages are never
# shared, and a stale tag always gets the full page again.
stranger = new_client()  # a browser nobody has signed in on
for path, who in (
    ("/", stranger),
    ("/login", stranger),
    ("/app", member),
    ("/brand/favicon.svg", visitor),
    ("/assets/ascii.js", visitor),
):
    first = who.get(path)
    tag = first.headers.get("etag", "")
    repeat = who.get(path, headers={"If-None-Match": tag})
    verify(
        f"{path} is not re-sent when unchanged",
        (first.status_code, bool(tag), repeat.status_code, len(repeat.content)),
        (200, True, 304, 0),
    )
    verify(
        f"{path} is sent again when the copy is old",
        who.get(path, headers={"If-None-Match": '"something-else"'}).status_code,
        200,
    )
verify(
    "the signed-in app page is never kept by a shared cache",
    "private" in member.get("/app").headers.get("cache-control", ""),
    True,
)
verify("API answers are never cached", member.get("/api/status").headers.get("cache-control"), "no-store")
verify(
    "not-modified never bypasses sign-in",
    httpx.Client(base_url=BASE, trust_env=False).get(
        "/app",
        headers={"If-None-Match": member.get("/app").headers.get("etag", "")},
        follow_redirects=False,
    ).status_code,
    303,
)


def run_probe(script, tail=None):
    words = subprocess.run(
        [sys.executable, "-c", script],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    ).stdout.split()
    return words[-tail:] if tail else words


# Visitor address: a header anyone can forge must not dodge rate limits.
visitor_ip_probe = """
import os
os.environ["CLIPVAULT_STUDIO_CLIENT_IP_HEADER"] = "CF-Connecting-IP"
os.environ["CLIPVAULT_STUDIO_TRUST_PROXY"] = "1"
from starlette.datastructures import Headers
from studio import server


class FakeRequest:
    def __init__(self, peer, headers):
        self.headers = Headers(headers)
        self.client = type("Client", (), {"host": peer})()


cases = [
    ("203.0.113.9", {"cf-connecting-ip": "1.2.3.4"}),
    ("10.0.0.2", {"x-forwarded-for": "172.67.1.1", "cf-connecting-ip": "1.2.3.4"}),
    ("10.0.0.2", {"x-forwarded-for": "198.51.100.7", "cf-connecting-ip": "1.2.3.4"}),
]
print(*(server._ip(FakeRequest(peer, headers)) for peer, headers in cases))
"""
verify(
    "a forged visitor header is ignored, the CDN's is used",
    run_probe(visitor_ip_probe),
    ["203.0.113.9", "1.2.3.4", "198.51.100.7"],
)

# X-Forwarded-For is believed only from a private-address proxy, whether
# it arrives combined, repeated, or through Uvicorn's proxy handling.
forwarded_probe = """
import os
os.environ["CLIPVAULT_STUDIO_CLIENT_IP_HEADER"] = "CF-Connecting-IP"
from starlette.datastructures import Headers
from studio import server


class FakeRequest:
    def __init__(self, peer, headers):
        self.headers = Headers(headers) if isinstance(headers, dict) else Headers(raw=headers)
        self.client = type("Client", (), {"host": peer})()


scenarios = [
    ("1", "10.0.0.2", {"x-forwarded-for": "172.67.1.1, 198.51.100.7", "cf-connecting-ip": "1.2.3.4"}),
    ("1", "10.0.0.2", [(b"x-forwarded-for", b"172.67.1.1"), (b"x-forwarded-for", b"198.51.100.7"), (b"cf-connecting-ip", b"1.2.3.4")]),
    ("1", "10.0.0.2", {"x-forwarded-for": "9.9.9.9, 172.67.1.1", "cf-connecting-ip": "1.2.3.4"}),
    ("1", "203.0.113.9", {"x-forwarded-for": "172.67.1.1", "cf-connecting-ip": "1.2.3.4"}),
    ("0", "10.0.0.2", {"x-forwarded-for": "198.51.100.7"}),
]
results = []
for trust, peer, headers in scenarios:
    os.environ["CLIPVAULT_STUDIO_TRUST_PROXY"] = trust
    results.append(server._ip(FakeRequest(peer, headers)))
print(" ".join(results))
"""
verify(
    "the rightmost forwarded hop is believed only from a private proxy",
    run_probe(forwarded_probe),
    ["198.51.100.7", "198.51.100.7", "1.2.3.4", "203.0.113.9", "10.0.0.2"],
)

uvicorn_probe = """
import asyncio
import os
from unittest import mock
os.environ["CLIPVAULT_STUDIO_CLIENT_IP_HEADER"] = "CF-Connecting-IP"
os.environ["CLIPVAULT_STUDIO_TRUST_PROXY"] = "1"
from fastapi import Request
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from studio import server

launch_options = {}


def capture_launch():
    with mock.patch.object(
        server.uvicorn, "run", side_effect=lambda *a, **k: launch_options.update(k)
    ):
        server.main()


capture_launch()
observed = []


async def inner_app(scope, receive, send):
    observed.append(server._ip(Request(scope)))


if launch_options.get("proxy_headers"):
    app = ProxyHeadersMiddleware(inner_app, trusted_hosts=launch_options["forwarded_allow_ips"])
else:
    app = inner_app


async def drive():
    scenarios = [
        ("10.0.0.2", [(b"x-forwarded-for", b"172.67.1.1, 198.51.100.7"), (b"cf-connecting-ip", b"1.2.3.4")]),
        ("203.0.113.9", [(b"x-forwarded-for", b"172.67.1.1"), (b"cf-connecting-ip", b"1.2.3.4")]),
    ]
    for peer, headers in scenarios:
        scope = {"type": "http", "client": (peer, 1234), "headers": headers, "scheme": "http"}
        await app(scope, None, None)


asyncio.run(drive())
os.environ["CLIPVAULT_STUDIO_TRUST_PROXY"] = "0"
capture_launch()
observed.append(str(launch_options.get("proxy_headers")))
print(" ".join(observed))
"""
verify(
    "uvicorn proxy_headers does not rewrite the client to a forged leftmost hop",
    run_probe(uvicorn_probe, tail=3),
    ["198.51.100.7", "203.0.113.9", "False"],
)
verify(
    "redirects are never cached",
    stranger.get("/app", follow_redirects=False).headers.get("cache-control"),
    "private, no-store",
)
verify(
    "a missing file is never cached",
    stranger.get("/brand/nope.png").headers.get("cache-control"),
    "private, no-store",
)

# Throttles on edits and on password guessing.
edit_codes = [
    member.put("/api/creators/sync-test", json={"min_score": 50}, headers=OWN_ORIGIN).status_code
    for _ in range(65)
]
verify("creator edits are throttled", (edit_codes[0], edit_codes[-1]), (200, 429))
guess_codes = [
    visitor.post(
        "/api/auth/login",
        json={"email": "zed@example.com", "password": "wrong"},
        headers=OWN_ORIGIN,
    ).status_code
    for _ in range(10)
]
verify("password guessing is throttled", guess_codes[-1], 400)
verify(
    "...and says so",
    "Too many" in visitor.post(
        "/api/auth/login",
        json={"email": "zed@example.com", "password": "wrong"},
        headers=OWN_ORIGIN,
    ).text,
    True,
)

print("\n%d failed" % len(failures) if failures else "\nALL PASSED")
sys.exit(1 if failures else 0)
