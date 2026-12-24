"""The speech worker restarting itself when graphics-card memory runs low.

A request that fails because the card is out of memory should trigger an
immediate restart and tell the caller to try elsewhere; a card that is
merely nearly full should let the current request finish, then restart
while idle. The worker keeps no data, so restarting loses nothing.
"""
import os
import sys

os.environ["CLIPVAULT_STUDIO_ASR_TOKEN"] = "t"
sys.path.insert(0, ".")

import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import asr_worker, transcribe  # noqa: E402

failures = []


def verify(label, actual, expected=True):
    matched = actual == expected
    suffix = "" if matched else f"   got {actual!r}"
    print(("PASS " if matched else "FAIL ") + label + suffix)
    if not matched:
        failures.append(label)


restart_reasons = []
asr_worker._restart = lambda why: restart_reasons.append(why)
client = TestClient(asr_worker.app)

# One second of silence, sent the way a real caller sends audio.
silent_audio = np.zeros(16000, dtype="<i2").tobytes()
request_headers = {"authorization": "Bearer t", "x-lens": "16000"}

transcribe.decode_pieces = lambda pieces, lang=None: [(["hi"], [0.1]) for _ in pieces]

asr_worker._card_share = lambda: 0.40
response = client.post("/decode", content=silent_audio, headers=request_headers)
verify(
    "a normal request is answered",
    (response.status_code, response.json()["pieces"][0]["tokens"]),
    (200, ["hi"]),
)
verify("...and nothing restarts while the card has room", restart_reasons, [])

asr_worker._card_share = lambda: 0.90
response = client.post("/decode", content=silent_audio, headers=request_headers)
verify("nearly full: the request is still answered", response.status_code, 200)
verify("...then the machine starts fresh, while idle", len(restart_reasons), 1)


def out_of_memory(pieces, lang=None):
    raise RuntimeError("CUBLAS failure 3: the resource allocation failed")


transcribe.decode_pieces = out_of_memory
asr_worker._card_share = lambda: 0.50
restart_reasons.clear()
response = client.post("/decode", content=silent_audio, headers=request_headers)
verify("out of card memory: the caller is told to go elsewhere for now", response.status_code, 503)
verify("...and the machine starts fresh", len(restart_reasons), 1)

verify("health shows how full the card is", "card_memory" in client.get("/healthz").json())

print("ALL PASSED" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
