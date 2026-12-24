"""Asking again after a video produced no clips.

The second attempt must reuse the saved transcript, instruct the model that
an empty answer is not acceptable, and still refuse to invent moments from
the audio alone. Retention of the source file, the route that queues the
retry, and the cases where a retry is refused are covered too. Every slow
dependency (download, audio work, the model) is replaced by a stand-in.
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-anyway-")
os.environ.update(
    DATABASE_URL="",
    CLIPVAULT_STUDIO_VERIFY_EMAIL="0",
    CLIPVAULT_STUDIO_KEEP_SOURCE="0",
    CLIPVAULT_STUDIO_TIDY="1",
    CLIPVAULT_STUDIO_AI_PROVIDER="ollama",
    CLIPVAULT_STUDIO_AI_MODELS="test-model",
    CLIPVAULT_STUDIO_AI_BASE_URL="http://127.0.0.1:9/v1",
)
sys.path.insert(0, ".")

import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from studio import auth, brain, ctx, db, jobs, media, server, transcribe  # noqa: E402

db.init()
failures = []
ORIGIN = "https://clips.example.com"


def check(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


TRANSCRIPT = [{"w": f"word{i}", "s": float(i), "e": float(i) + 0.8} for i in range(60)]

# --- Wording of the request to the model -----------------------------------
prompts_seen = []


def silent_model(prompt, schema=None, purpose="", **kwargs):
    prompts_seen.append(prompt)
    return [], "test-model", 10


brain.ask_ai = silent_model
loudness = np.zeros(60)
loudness[30] = 30.0

ordinary, _ = brain.find_clips(TRANSCRIPT, loudness, 60.0, "Title", "Someone", 2, 15, 30)
check("normally, nothing worth clipping means no clips", ordinary, [])
check("...and the AI may say so", "Return [] if nothing is worth clipping" in prompts_seen[-1])

forced, _ = brain.find_clips(
    TRANSCRIPT, loudness, 60.0, "Title", "Someone", 2, 15, 30, force=True)
check("Clip anyway tells the AI it must return moments",
      "Do NOT return []" in prompts_seen[-1] and "Never return []" in prompts_seen[-1])
check("if the AI still returns none, nothing is picked from the sound", forced, [])

# --- A finished job that found nothing --------------------------------------
owner, _ = auth._create("a@example.com", "a", password_hash="x")
client = TestClient(server.app, base_url=ORIGIN, follow_redirects=False)
client.cookies.set(auth.COOKIE, auth.start_session(owner.id))
headers = {"Origin": ORIGIN}

with ctx.as_user(owner.id):
    job = jobs.create({"type": "file", "path": "", "name": "talk.mp4"}, {}, enqueue=False)

job_dir = Path(job["dir"])
source_file = job_dir / "source.mp4"
source_file.write_bytes(b"x" * 1000)
(job_dir / "words.json").write_text(json.dumps(TRANSCRIPT), encoding="utf-8")
job.update(
    status="done",
    stage="Done, but nothing clip-worthy was found",
    duration=60,
    paid_blocks=1,
    done_blocks=1,
    source={"type": "file", "path": str(source_file), "name": "talk.mp4"},
    source_path=str(source_file),
    empty_since=time.time(),
)
jobs.save(job)

# Tidying keeps the upload around briefly, then lets it go.
with ctx.as_user(owner.id):
    check("a video with no clips keeps its source for a few days",
          (jobs.slim(job), source_file.is_file()), (0, True))
    job["empty_since"] = time.time() - 4 * 86400
    jobs.slim(job)
    check("...and lets it go after that", source_file.is_file(), False)
source_file.write_bytes(b"x" * 1000)
job["empty_since"] = time.time()
jobs.save(job)

# --- The retry route ---------------------------------------------------------
queued_ids = []
jobs.enqueue = lambda queued_job: queued_ids.append(queued_job["id"])
reply = client.post(f"/api/jobs/{job['id']}/clip-anyway", headers=headers)
check("Clip anyway is accepted", reply.status_code, 200)
check("the video goes back in line to be looked at again",
      (job["status"], job["options"].get("force"), queued_ids),
      ("queued", True, [job["id"]]))

# --- Running the retry -------------------------------------------------------
transcription_calls = []
model_calls = []
transcribe.transcribe = lambda *args, **kwargs: transcription_calls.append(1) or []
media.probe = lambda path: {"duration": 60.0, "width": 1920, "height": 1080}
media.save_thumb = lambda *args, **kwargs: False
media.extract_audio = lambda *args, **kwargs: None
media.load_audio = lambda path: np.zeros(60 * 16000, dtype=np.float32)
media.loudness_per_second = lambda audio: np.zeros(60)


def one_moment(words, db, duration, title, uploader, n, mn, mx, log,
               force=False, focus="", **kwargs):
    model_calls.append((force, len(words)))
    moment = {
        "start": 10.0, "end": 30.0, "score": 55, "hook": "LOOK",
        "title": "A moment", "description": "", "hashtags": [],
        "highlight_words": [], "category": "other", "reason": "best there is",
    }
    return [moment], {"model": "test-model", "tokens": 5}


brain.find_clips = one_moment
jobs.render_one = lambda job_, clip, words: clip.update(status="done")
jobs.slim = lambda *args, **kwargs: 0
with ctx.as_user(owner.id):
    jobs._run_job(job)

check("the AI was asked with force, on the saved transcript", model_calls, [(True, 60)])
check("the transcript was not written again", transcription_calls, [])
check("the clips were made",
      [(clip["start"], clip["end"], clip["status"]) for clip in job["clips"]],
      [(10.0, 30.0, "done")])
check("the video is done, with its clip", (job["status"], job["stage"]), ("done", "Done"))
check("asking with force doesn't stick for later", job["options"].get("force"), None)

# --- Refusals ----------------------------------------------------------------
reply = client.post(f"/api/jobs/{job['id']}/clip-anyway", headers=headers)
check("a video that already has clips can't ask again", reply.status_code, 400)

job["clips"] = []
job["kind"] = "live"
check("live recordings are refused (they have Clip now)",
      client.post(f"/api/jobs/{job['id']}/clip-anyway", headers=headers).status_code, 400)

job["kind"] = "video"
source_file.unlink(missing_ok=True)
reply = client.post(f"/api/jobs/{job['id']}/clip-anyway", headers=headers)
check("an upload that is gone from the server asks to be uploaded again",
      (reply.status_code, "Upload the video again" in reply.text), (400, True))

stranger, _ = auth._create("b@example.com", "b", password_hash="x")
stranger_client = TestClient(server.app, base_url=ORIGIN, follow_redirects=False)
stranger_client.cookies.set(auth.COOKIE, auth.start_session(stranger.id))
check("someone else's video can't be touched",
      stranger_client.post(f"/api/jobs/{job['id']}/clip-anyway", headers=headers).status_code,
      404)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
