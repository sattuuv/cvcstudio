"""Accounts-off mode, which is the default install.

There is no sign-in, and the AI key is managed from the dashboard. The
tests run in-process against a fresh data folder with outbound HTTP
replaced, so nothing outside the sandbox is contacted."""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-local-")
os.environ.update(
    DATABASE_URL="",
    CLIPVAULT_STUDIO_ACCOUNTS="0",
    CLIPVAULT_STUDIO_AI_PROVIDER="gemini",
    CLIPVAULT_STUDIO_AI_MODELS="",
    CLIPVAULT_STUDIO_AI_KEY="",
    CLIPVAULT_STUDIO_AI_KEY_FILE="",
    CLIPVAULT_STUDIO_AI_BASE_URL="",
    CLIPVAULT_STUDIO_PUBLIC_URL="http://127.0.0.1:8765",
)
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import ai, auth, config, ctx, db, jobs, server  # noqa: E402

db.init()
failures = []
BASE = "http://127.0.0.1:8765"
OWN_ORIGIN = {"Origin": BASE}
client = TestClient(server.app, base_url=BASE, follow_redirects=False)


def verify(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


def status_of(response):
    return response.status_code


# Nobody signs in; the built-in owner is simply there.
verify("the dashboard opens with no sign-in", status_of(client.get("/app")), 200)
front = client.get("/")
verify(
    "the front page goes straight to the dashboard",
    (front.status_code, front.headers.get("location")),
    (303, "/app"),
)
verify(
    "the sign-in page goes to the dashboard",
    tuple(status_of(client.get(path)) for path in ("/login", "/signup", "/reset")),
    (303, 303, 303),
)
status = client.get("/api/status").json()
verify("the page is told there are no accounts", status["accounts"], False)
verify(
    "there is one owner, who may do everything",
    (status["user"]["is_admin"], status["user"]["name"]),
    (True, "You"),
)
credentials = {"email": "x@example.com", "password": "test-pass-123"}
verify(
    "nobody can make an account",
    status_of(client.post("/api/auth/signup", json=credentials, headers=OWN_ORIGIN)),
    404,
)
verify(
    "...or sign in",
    status_of(client.post("/api/auth/login", json=credentials, headers=OWN_ORIGIN)),
    404,
)
verify(
    "the owner's things work",
    status_of(client.post("/api/creators", json={"name": "Someone"}, headers=OWN_ORIGIN)),
    200,
)
verify(
    "the owner cannot delete themself",
    status_of(client.post(
        "/api/account/delete",
        json={"confirm": status["user"]["email"]},
        headers=OWN_ORIGIN,
    )),
    409,
)

# Without sign-in, origin and host checks carry the security weight.
verify(
    "our own page is believed even when the address in between was rewritten",
    status_of(client.put(
        "/api/settings", json={},
        headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"},
    )),
    200,
)
verify(
    "another website is refused whatever address it claims",
    status_of(client.put(
        "/api/settings", json={},
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )),
    403,
)
verify(
    "another program on this computer's page is refused",
    status_of(client.put(
        "/api/settings", json={},
        headers={"Origin": "http://localhost:3000", "Sec-Fetch-Site": "same-site"},
    )),
    403,
)
verify(
    "another website cannot change things",
    status_of(client.post(
        "/api/creators", json={"name": "x"},
        headers={"Origin": "https://evil.example"},
    )),
    403,
)
verify(
    "a made-up name pointing at this machine is refused",
    status_of(client.get("/api/status", headers={"Host": "evil.example:8765"})),
    403,
)
for host in ("localhost:8765", "192.168.1.20:8765", "[::1]:8765", "127.0.0.1"):
    verify(f"reached as {host}", status_of(client.get("/api/status", headers={"Host": host})), 200)

# Dashboard-managed AI credentials.
TEST_KEY = "test-key-abcdefgh12345678"
ai_state = client.get("/api/ai").json()
verify(
    "no AI to begin with",
    (ai_state["ready"], ai_state["has_key"], status["ai"]["ready"]),
    (False, False, False),
)
verify(
    "the services are listed",
    [provider["id"] for provider in ai_state["providers"]][:3],
    ["gemini", "openai", "xai"],
)


def save_ai(body):
    return client.put("/api/ai", json=body, headers=OWN_ORIGIN)


rejected_saves = [
    ("a service needs its key", {"provider": "gemini", "models": "model-a"}),
    ("...and a model", {"provider": "gemini", "models": "", "key": TEST_KEY}),
    ("an unknown service is refused", {"provider": "nonsense", "models": "m", "key": TEST_KEY}),
    ("a custom service needs an address", {"provider": "custom", "models": "m"}),
    (
        "an address must be a web address",
        {"provider": "custom", "models": "m", "base_url": "file:///etc/passwd"},
    ),
    (
        "a model id cannot carry anything odd",
        {"provider": "gemini", "models": 'm"}; drop', "key": TEST_KEY},
    ),
]
for label, body in rejected_saves:
    verify(label, status_of(save_ai(body)), 400)
verify(
    "saving from another website is refused",
    status_of(client.put(
        "/api/ai",
        json={"provider": "gemini", "models": "m", "key": TEST_KEY},
        headers={"Origin": "https://evil.example"},
    )),
    403,
)

response = save_ai({"provider": "gemini", "models": "model-a, model-b", "key": TEST_KEY})
payload = response.json()
verify(
    "the key is saved",
    (response.status_code, payload["ready"], payload["models"], payload["key_hint"]),
    (200, True, ["model-a", "model-b"], "5678"),
)
verify(
    "the key itself is never sent back",
    TEST_KEY in response.text
    or TEST_KEY in client.get("/api/ai").text
    or TEST_KEY in client.get("/api/status").text,
    False,
)
verify(
    "every page now says the AI is ready",
    client.get("/api/status").json()["ai"],
    lambda info: info["ready"] and info["provider"] == "Gemini" and info["model"] == "model-a",
)
verify(
    "it is kept in the data folder",
    json.loads((config.DATA_DIR / "ai.json").read_text())["key"],
    TEST_KEY,
)
response = save_ai({"provider": "gemini", "models": "model-c", "key": ""})
verify(
    "saving again without typing the key keeps it",
    (response.status_code, response.json()["has_key"], ai.key()),
    (200, True, TEST_KEY),
)
verify(
    "changing service without a key is refused, and the old key is not carried over",
    status_of(save_ai({"provider": "openai", "models": "m"})),
    400,
)
response = save_ai({"provider": "ollama", "models": "llama"})
verify(
    "a model on this machine needs no key",
    (response.status_code, response.json()["ready"], ai.key()),
    (200, True, ""),
)


# Model discovery and the connection test, against a stubbed network.
class StubReply:
    def __init__(self, code, payload):
        self.status_code = code
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload

    # ai._post streams answers against one total deadline; the stub
    # answers whole, in one piece.
    headers = {}

    def iter_bytes(self, chunk_size=None):
        yield self.text.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


requested = []


def stub_get(url, params=None, headers=None, timeout=None):
    requested.append((url, headers or {}))
    if "generativelanguage" not in url:
        return StubReply(200, {"data": [{"id": "b-model"}, {"id": "a-model"}]})
    if (headers or {}).get("x-goog-api-key") != TEST_KEY:
        message = f"API key not valid: {(headers or {}).get('x-goog-api-key')}"
        return StubReply(400, {"error": {"message": message}})
    return StubReply(200, {"models": [
        {"name": "models/g-fast", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/g-embed", "supportedGenerationMethods": ["embedContent"]},
    ]})


def stub_post(url, json=None, headers=None, timeout=None):  # noqa: A002
    if (headers or {}).get("x-goog-api-key") != TEST_KEY:
        message = "bad key " + str((headers or {}).get("x-goog-api-key"))
        return StubReply(403, {"error": {"message": message}})
    return StubReply(200, {
        "candidates": [{"content": {"parts": [{"text": '["ok"]'}]}}],
        "usageMetadata": {"promptTokenCount": 9, "totalTokenCount": 12},
    })


ai.httpx.get, ai.httpx.post = stub_get, stub_post
ai.httpx.stream = lambda method, url, **k: ai.httpx.post(url, **k)


def post_own(path, body=None):
    return client.post(path, json=body or {}, headers=OWN_ORIGIN)


response = post_own("/api/ai/models", {"provider": "gemini", "key": TEST_KEY})
verify(
    "models are listed with a key typed but not saved yet",
    (response.status_code, response.json().get("models")),
    (200, ["g-fast"]),
)
response = post_own("/api/ai/models", {"provider": "openai", "key": "sk-whatever-123456"})
verify("other services list theirs, in order", response.json().get("models"), ["a-model", "b-model"])
response = post_own("/api/ai/models", {"provider": "gemini", "key": "wrong-key-000000000000"})
verify(
    "a refused key is explained without repeating it",
    (response.status_code, "wrong-key-000000000000" in response.text),
    (502, False),
)
save_ai({"provider": "gemini", "models": "g-fast", "key": TEST_KEY})
response = post_own("/api/ai/test")
verify(
    "the test asks the saved model and reports back",
    (response.status_code, response.json().get("model"), response.json().get("ok")),
    (200, "g-fast", True),
)
save_ai({"provider": "gemini", "models": "g-fast", "key": "wrong-key-000000000000"})
response = post_own("/api/ai/test")
verify(
    "a failed test says why, without the key",
    (response.status_code, "wrong-key-000000000000" in response.text),
    (502, False),
)

# A lone clip download is named after its title, not its internal id.
with ctx.as_user(auth.local_user().id):
    job = jobs.create({"type": "file", "path": "", "name": "v.mp4"}, {}, enqueue=False)
    clips_dir = Path(job["dir"]) / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    for filename in ("clip01.mp4", "clip02.mp4"):
        (clips_dir / filename).write_bytes(b"x" * 100)
    job["clips"] += [
        {
            "id": "clip01", "status": "done", "file": "clip01.mp4",
            "title": "Kai Gets Locked Up in GTA 6", "hook": "PRISON",
        },
        {"id": "clip02", "status": "done", "file": "clip02.mp4", "title": "", "hook": ""},
    ]
    jobs.save(job)

response = client.get(f"/media/{job['id']}/clip01.mp4?download=1")
disposition = unquote(response.headers.get("content-disposition", ""))
verify(
    "a single clip downloads under its title",
    (response.status_code, "Kai Gets Locked Up in GTA 6.mp4" in disposition),
    (200, True),
)
response = client.get(f"/media/{job['id']}/clip02.mp4?download=1")
verify(
    "a clip with no title keeps its id",
    "clip02.mp4" in response.headers.get("content-disposition", ""),
    True,
)
response = client.get(f"/media/{job['id']}/clip01.mp4")
verify(
    "playing a clip in the page is not turned into a download",
    "content-disposition" not in response.headers,
    True,
)

print("ALL PASSED" if not failures else f"{len(failures)} failed")
db.engine.dispose()
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if failures else 0)
