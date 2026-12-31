"""SSRF / timeout proof tests (Dec 31 bug hunt).

Run from the repo root:  python3 tests/test_ssrf_timeouts.py
Network is stubbed or pointed at a loopback server this file starts;
missing optional deps (httpx, soundfile, sqlalchemy) are stubbed so the
checks run anywhere. Every check asserts the SAFE behaviour, so this
file fails on the pre-fix code and passes after.
"""
import json
import os
import sys
import tempfile
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("CLIPVAULT_STUDIO_DATA", tempfile.mkdtemp(prefix="pc-ssrf-"))
sys.path.insert(0, ".")

# --- stub optional deps before importing studio modules -------------------
class _HTTPError(Exception):
    pass

class _ReadTimeout(_HTTPError):
    pass

httpx_stub = types.ModuleType("httpx")
httpx_stub.HTTPError = _HTTPError
httpx_stub.ReadTimeout = _ReadTimeout
httpx_stub.Timeout = lambda *a, **k: (a, k)
sys.modules.setdefault("httpx", httpx_stub)
from unittest.mock import MagicMock

for name in ("soundfile", "sqlalchemy"):
    sys.modules.setdefault(name, MagicMock(name=name))

from studio import adskip, ai, auth, brain, campaigns, creators, discover, media, profiles, safe  # noqa: E402

problems = []

def verify(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
    if not condition:
        problems.append(label)

# --- loopback "internal service" -------------------------------------------
hits = []

class Internal(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        hits.append(self.path)
        if self.path == "/redir":
            self.send_response(302)
            self.send_header("Location", "/secret")
            self.end_headers()
            return
        body = b"<html><head><meta property=\"og:title\" content=\"SECRET\"></head></html>"
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

server = ThreadingHTTPServer(("127.0.0.1", 0), Internal)
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
internal = f"http://127.0.0.1:{port}"

# --- lookalike hosts must not classify as a platform ------------------------
verify("platform_of rejects youtube.evil.example",
       profiles.platform_of("https://youtube.evil.example/@x") == "")
verify("platform_of rejects notyoutube.example",
       profiles.platform_of("https://notyoutube.example/@x") == "")
verify("platform_of accepts www.youtube.com",
       profiles.platform_of("https://www.youtube.com/@x") == "YouTube")
verify("platform_key rejects twitch.evil.example",
       creators.platform_key("https://twitch.evil.example/x") == "")
verify("platform_key accepts kick.com",
       creators.platform_key("https://kick.com/x") == "kick")

# --- allowlists must reject odd ports / userinfo ----------------------------
verify("site_allowed rejects non-default port",
       not media.site_allowed("https://youtube.com:2379/watch?v=x"))
verify("site_allowed rejects userinfo",
       not media.site_allowed("https://user@youtube.com/watch?v=x"))
verify("site_allowed accepts plain youtube",
       media.site_allowed("https://www.youtube.com/watch?v=x"))
verify("discover.pic rejects non-default port",
       discover.pic("https://i.ytimg.com:2379/x.jpg") == "")
verify("discover.pic rejects userinfo",
       discover.pic("https://user@i.ytimg.com/x.jpg") == "")
verify("discover.pic accepts plain i.ytimg.com",
       discover.pic("https://i.ytimg.com/x.jpg").startswith("/api/discover/img"))
verify("adskip.is_twitch rejects non-default port",
       not adskip.is_twitch("https://x.ttvnw.net:2379/a.m3u8"))
verify("adskip.is_twitch rejects .m3u8 only in query",
       not adskip.is_twitch("https://x.ttvnw.net/a?f=.m3u8"))

# --- direct private fetches must be refused before any request --------------
for label, fn in (
    ("profiles._get refuses loopback", lambda: profiles._get(internal + "/secret")),
    ("media._fetch refuses loopback", lambda: media._fetch(internal + "/secret", 1000, 3)),
    ("media._fetch refuses redirect-to-loopback host form",
     lambda: media._fetch(f"https://127.0.0.1:{port}/redir", 1000, 3)),
):
    hits.clear()
    try:
        fn()
        refused = False
    except Exception:
        refused = True
    verify(label, refused and not hits, f"hits={hits}")

# --- redirect hops are re-checked before they are requested ----------------
# (A live hop test would need the loopback server on port 80, which the
# guard rightly refuses as a non-default port for the first hop too, so
# the redirect handler itself is exercised directly.)
import urllib.request
handler = safe._GuardedRedirects(("youtube.com",), ("http", "https")) \
    if hasattr(safe, "_GuardedRedirects") else None
request = urllib.request.Request("https://www.youtube.com/redirect")
try:
    if handler is None:
        raise AttributeError("no redirect guard")
    handler.redirect_request(request, None, 302, "Found", {}, internal + "/secret")
    hop_blocked = False
except AttributeError:
    hop_blocked = False          # pre-fix code has no guard at all
except Exception:
    hop_blocked = True
verify("safe redirect handler refuses hop off the allowlist", hop_blocked)

# --- adskip relay must not hand ffmpeg file:/private segment addresses ------
playlist = (
    "#EXTM3U\n#EXT-X-TARGETDURATION:2\n"
    "#EXT-X-MAP:URI=\"file:///etc/passwd\"\n"
    "#EXTINF:2.0,\nfile:///etc/passwd\n"
    "#EXTINF:2.0,\nhttp://127.0.0.1:2379/segment.ts\n"
    "#EXTINF:2.0,\nhttps://video-edge.ttvnw.net/ok.ts\n"
)
out = adskip.relay("https://usher.ttvnw.net/live.m3u8", playlist)
verify("adskip relay drops file: segment/init", "file://" not in out, out)
verify("adskip relay drops loopback segment", "127.0.0.1" not in out, out)
verify("adskip relay keeps twitch segment", "ok.ts" in out, out)

# --- media playlist pieces handed to ffmpeg ---------------------------------
verify("media._http_only refuses file:", media._http_only("file:///etc/passwd", "https://x/") == "")
verify("media._http_only refuses loopback",
       media._http_only("http://127.0.0.1:2379/a.ts", "https://x/") == "")
verify("media._http_only refuses odd port",
       media._http_only("https://cdn.example:2379/a.ts", "https://x/") == "")
verify("media._http_only accepts https CDN piece",
       media._http_only("a.ts", "https://cdn.example/live/") == "https://cdn.example/live/a.ts")

# --- auth photo: redirect away from Google must never be requested ----------
requested = []

class _Reply:
    def __init__(self, status, headers=None, content=b""):
        self.status_code, self.headers, self.content = status, headers or {}, content
        self.url = "https://lh3.googleusercontent.com/photo"
        self.text = content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text or "{}")

    def iter_bytes(self, chunk_size=None):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

def fake_get(url, **kw):
    requested.append((url, kw))
    if kw.get("follow_redirects"):
        requested.append(("FOLLOWED-TO-PRIVATE", {}))
    return _Reply(302, {"location": internal + "/secret"})

auth.httpx = types.SimpleNamespace(get=fake_get, stream=lambda *a, **k: fake_get(*a, **k),
                                   HTTPError=_HTTPError)
requested.clear()
auth.save_photo("u1", "https://lh3.googleusercontent.com/photo=s256-c")
verify("auth.save_photo never follows redirect to private",
       not any("127.0.0.1" in str(u) or u == "FOLLOWED-TO-PRIVATE" for u, _ in requested),
       str(requested))

# --- campaigns: fixed host, redirect to private must not be fetched ---------
requested.clear()
campaigns_httpx = types.SimpleNamespace(get=fake_get, stream=lambda *a, **k: fake_get(*a, **k),
                                        HTTPError=_HTTPError)
# campaigns imports httpx inside the function; stub via sys.modules
sys.modules["httpx"] = campaigns_httpx
try:
    campaigns._get_page(campaigns.URL)
except Exception:
    pass
verify("campaigns._get_page never follows redirect to private",
       not any("127.0.0.1" in str(u) or u == "FOLLOWED-TO-PRIVATE" for u, _ in requested),
       str(requested))

# --- AI: retries share one total deadline; slow drip is cut -----------------
timeouts_seen = []

def fake_post(url, json=None, headers=None, timeout=None, **kw):
    timeouts_seen.append(timeout)
    time.sleep(0.2)          # each attempt really consumes budget
    return _Reply(400, content=b'{"error":{"message":"temperature unsupported"}}')

def fake_stream(method, url, json=None, headers=None, timeout=None, **kw):
    timeouts_seen.append(timeout)
    time.sleep(0.2)
    return _Reply(400, content=b'{"error":{"message":"temperature unsupported"}}')

ai.httpx = types.SimpleNamespace(post=fake_post, stream=fake_stream,
                                 HTTPError=_HTTPError, ReadTimeout=_ReadTimeout)
ai.provider = lambda: "openai"
ai.key = lambda: "k"
ai.base_url = lambda: "https://provider.example/v1"
timeouts_seen.clear()
started = time.monotonic()
try:
    ai._openai("m", "p", {"type": "OBJECT"}, timeout=0.45)
except Exception:
    pass
verify("ai retries share one budget (timeouts shrink, total bounded)",
       len(timeouts_seen) >= 2 and timeouts_seen[0] <= 0.45
       and timeouts_seen[-1] < 0.3 and time.monotonic() - started < 0.75,
       f"timeouts={timeouts_seen} elapsed={time.monotonic() - started:.2f}")

# slow drip: chunks keep arriving inside the per-read timeout but past budget
class _Drip(_Reply):
    def iter_bytes(self, chunk_size=None):
        for _ in range(20):
            time.sleep(0.12)
            yield b'{"choices":[{"message":{"content":"{}"}}]}'

def drip_stream(method, url, json=None, headers=None, timeout=None, **kw):
    return _Drip(200)

def drip_post(url, json=None, headers=None, timeout=None, **kw):
    return _Reply(200, content=b'{"choices":[{"message":{"content":"{}"}}],"usage":{}}')

ai.httpx = types.SimpleNamespace(post=drip_post, stream=drip_stream,
                                 HTTPError=_HTTPError, ReadTimeout=_ReadTimeout)
started = time.monotonic()
try:
    ai._openai("m", "p", {"type": "OBJECT"}, timeout=0.35)
    drip_cut = False
except Exception:
    drip_cut = True
verify("ai slow-drip answer is cut at the total deadline",
       drip_cut and time.monotonic() - started < 1.5,
       f"elapsed={time.monotonic() - started:.2f}")

# --- brain.ask_ai: a caller timeout is the total, across models/retries -----
budgets_seen = []

def slow_call(model, prompt, schema, timeout=None, temperature=0.4, images=None, thinking=""):
    budgets_seen.append(timeout)
    time.sleep(0.2)
    raise RuntimeError("HTTP 503 busy")

brain.config.ai_ready = lambda: True
brain.ai.models = lambda: ["m1", "m2"]
brain.ai.call = slow_call
brain.ai.note_problem = lambda e: None
started = time.monotonic()
try:
    brain.ask_ai("p", timeout=0.45)
except Exception:
    pass
verify("brain.ask_ai timeout bounds models+retries+waits together",
       bool(budgets_seen) and budgets_seen[0] <= 0.45
       and time.monotonic() - started < 0.9,
       f"budgets={budgets_seen} elapsed={time.monotonic() - started:.2f}")

server.shutdown()
print(f"\n{len(problems)} failure(s)" + (": " + ", ".join(problems) if problems else ""))
sys.exit(1 if problems else 0)
