"""Persisting job progress when the file is briefly locked.

On Windows a scanner, indexer, or another thread can make replacing
job.json fail with "Access is denied" for a moment. Saving must ride out
a few refusals, fall back to writing in place if the lock persists, leave
no temporary file behind, and never raise into the job itself even when
the save is impossible. Runs directly against the code with empty data.
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-jobsave-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import auth, ctx, db, jobs  # noqa: E402

db.init()
failures = []


def record(label, condition, detail=""):
    suffix = f"  {detail}" if detail and not condition else ""
    print(("PASS " if condition else "FAIL ") + label + suffix)
    if not condition:
        failures.append(label)


user, _ = auth._create("js@example.com", "Js", password_hash="x")
genuine_replace = Path.replace


def replace_refused(refusals):
    """A Path.replace stand-in refused that many times, then behaving."""
    remaining = [refusals]

    def attempt(self, target):
        if remaining[0] > 0:
            remaining[0] -= 1
            raise PermissionError(5, "Access is denied")
        return genuine_replace(self, target)

    return attempt


def saved_progress(job_file):
    return json.loads(job_file.read_text(encoding="utf-8"))["progress"]


with ctx.as_user(user.id):
    job = jobs.create(
        {"type": "url", "url": "https://example.com/v", "name": "v"},
        {},
        enqueue=False,
    )
    job_file = Path(job["dir"]) / "job.json"

    with patch.object(Path, "replace", replace_refused(3)):
        jobs._set(job, progress=0.5)
    record("a save refused a few times still goes through", saved_progress(job_file) == 0.5)

    with patch.object(Path, "replace", replace_refused(10 ** 6)):
        jobs._set(job, progress=0.7)
    record(
        "a file that stays busy is written in place instead",
        saved_progress(job_file) == 0.7,
    )
    record(
        "...and no half-written file is left behind",
        not (Path(job["dir"]) / "job.json.tmp").exists(),
    )

    # Even when both the replace and the in-place write are refused, the
    # failure is swallowed rather than stopping the job.
    with patch.object(Path, "replace", replace_refused(10 ** 6)), patch.object(
        Path, "write_text", side_effect=[None, PermissionError(5, "busy")]
    ):
        try:
            jobs.save(job)
            survived = True
        except OSError:
            survived = False
    record("a save that cannot be done at all does not stop the video", survived)

    jobs._set(job, progress=0.9)
    record("the next save works as normal", saved_progress(job_file) == 0.9)

print("ALL PASSED" if not failures else f"{len(failures)} failed")

db.engine.dispose()
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if failures else 0)
