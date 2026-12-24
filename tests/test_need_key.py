"""Clipping requires a working AI key.

Links and uploads are refused with guidance when no key works, nothing is
selected from loudness alone, and model lists only offer models the key can
actually use. Runs directly against the code in a fresh data folder.
"""

import os
import sys
import tempfile
from unittest.mock import patch

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-needkey-")
os.environ.update(
    DATABASE_URL="",
    CLIPVAULT_STUDIO_ACCOUNTS="0",
    CLIPVAULT_STUDIO_PUBLIC_URL="http://127.0.0.1:8765",
    CLIPVAULT_STUDIO_AI_KEY="",
    CLIPVAULT_STUDIO_AI_KEY_FILE="",
    CLIPVAULT_STUDIO_AI_MODELS="",
    CLIPVAULT_STUDIO_AI_PROVIDER="",
    CLIPVAULT_STUDIO_UPDATE_CHECK="0",
)
sys.path.insert(0, ".")

import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import ai, brain, config, server  # noqa: E402
from studio import db as database  # noqa: E402

database.init()
failures = []


def record(label, actual, expected=True):
    matched = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if matched else "FAIL ") + label + ("" if matched else f"   got {actual!r}"))
    if not matched:
        failures.append(label)


client = TestClient(server.app, base_url="http://127.0.0.1:8765")
ORIGIN_HEADERS = {"Origin": "http://127.0.0.1:8765"}

# Nothing starts while no key is configured.
link_response = client.post(
    "/api/jobs",
    json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
    headers=ORIGIN_HEADERS,
)
record(
    "a link is refused without a key",
    (link_response.status_code, "AI key" in link_response.json().get("detail", "")),
    (409, True),
)
upload_response = client.post(
    "/api/upload/start", json={"name": "a.mp4", "size": 1000}, headers=ORIGIN_HEADERS
)
record("an upload is refused before the file is sent", upload_response.status_code, 409)
record("no video was made", client.get("/api/jobs", headers=ORIGIN_HEADERS).json(), [])

# A key previously found broken is retried once before work may begin.
with patch.object(config, "ai_ready", return_value=True):
    ai.problem.update(text="Gemini refused the key.", at=1e12)
    with patch.object(ai, "test", side_effect=ai.AIError("HTTP 401 bad key")):
        try:
            brain.require_ai()
            refusal_message = ""
        except ValueError as error:
            refusal_message = str(error)
    record("a failing key says so and starts nothing", "isn't working" in refusal_message, True)

    with patch.object(ai, "test", side_effect=lambda: ai.clear_problem()):
        brain.require_ai()
    record("once it answers again, work starts", ai.problem["text"], "")

# Loud moments are never used as a substitute for AI selection.
transcript_words = [
    {"w": f"word{index}.", "s": float(index), "e": index + 0.5}
    for index in range(60)
]
loudness_curve = np.linspace(-40.0, -5.0, 61)
with patch.object(brain, "ask_ai", side_effect=RuntimeError("The AI did not answer")):
    try:
        brain.find_clips(transcript_words, loudness_curve, 60.0)
        selection_outcome = "clips"
    except brain.NoAI:
        selection_outcome = "refused"
record(
    "an AI that never answers gives an error, not loud moments",
    selection_outcome,
    "refused",
)
with patch.object(brain, "ask_ai", return_value=([], "m", 1)):
    forced_clips, selection_info = brain.find_clips(
        transcript_words, loudness_curve, 60.0, force=True
    )
record("clip anyway with nothing from the AI gives nothing", forced_clips, [])
record("the loudness picker is gone", hasattr(brain, "fallback_by_loudness"), False)


# Google's catalogue also contains retired models; only usable ones are listed.
class StubHttpResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = ""

    def json(self):
        return self._payload


catalogue = {
    "models": [
        {
            "name": "models/" + model_name,
            "supportedGenerationMethods": ["generateContent"],
        }
        for model_name in (
            "gemini-3.5-flash-lite",
            "gemini-2.5-flash",
            "gemini-3.8-flash",
            "gemini-3.1-pro-preview",
        )
    ]
}
probe_statuses = {
    "gemini-3.5-flash-lite": 200,
    "gemini-2.5-flash": 404,
    "gemini-3.8-flash": 503,
    "gemini-3.1-pro-preview": 429,
}
with patch.object(ai.httpx, "get", return_value=StubHttpResponse(200, catalogue)), patch.object(
    ai.httpx,
    "post",
    side_effect=lambda url, **kwargs: StubHttpResponse(
        probe_statuses[url.split("/")[-1].split(":")[0]]
    ),
):
    listed_models = ai.list_models("gemini", "", "k" * 30)
record(
    "retired and paid-only models are left out, busy ones stay",
    listed_models,
    ["gemini-3.5-flash-lite", "gemini-3.8-flash"],
)

# A busy model (HTTP 503) is explained plainly and is not a broken key.
busy_error = ai.AIError('HTTP 503 { "error": { "status": "UNAVAILABLE" } }')
record(
    "a busy model is explained without the raw answer",
    ("very busy" in ai.explain(busy_error), "{" in ai.explain(busy_error)),
    (True, False),
)
with patch.object(ai, "ready", return_value=True), patch.object(
    ai, "models", return_value=["m1"]
), patch.object(ai, "call", side_effect=busy_error), patch("time.sleep"):
    save_test_result = ai.test()
record(
    "Save and test treats it as busy, not failed",
    (save_test_result["ok"], save_test_result["busy"], ai.problem["text"]),
    (True, True, ""),
)

# Removing the saved key returns the app to refusing new work.
client.put(
    "/api/ai",
    json={"provider": "gemini", "models": "gemini-3.5-flash-lite", "key": "k" * 30},
    headers=ORIGIN_HEADERS,
)
record(
    "a key was saved",
    client.get("/api/ai", headers=ORIGIN_HEADERS).json()["has_key"],
    True,
)
removal_response = client.delete("/api/ai/key", headers=ORIGIN_HEADERS)
record(
    "Remove forgets it and keeps the service",
    (
        removal_response.status_code,
        removal_response.json()["has_key"],
        removal_response.json()["provider"],
    ),
    (200, False, "gemini"),
)
record(
    "without it no video starts",
    client.post(
        "/api/upload/start", json={"name": "a.mp4", "size": 1000}, headers=ORIGIN_HEADERS
    ).status_code,
    409,
)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
