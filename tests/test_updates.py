"""How the owner learns that a newer release exists.

The running revision is recovered from the checkout's own git metadata in
each layout git uses. The remote side is a stand-in, so the questions asked
of it (how often, and which address) can be counted without any traffic
leaving the machine. Finally, the notice must reach the owner's dashboard
only while the feature is switched on.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-upd-")
os.environ.update(
    CLIPVAULT_STUDIO_UPDATE_CHECK="1",
    DATABASE_URL="",
    CLIPVAULT_STUDIO_ACCOUNTS="0",
    CLIPVAULT_STUDIO_PUBLIC_URL="http://127.0.0.1:8765",
    CLIPVAULT_STUDIO_AI_KEY="",
    CLIPVAULT_STUDIO_AI_MODELS="",
)
sys.path.insert(0, ".")

from fastapi.testclient import TestClient  # noqa: E402
from studio import config, db, server, updates  # noqa: E402

db.init()
failures = []


def check(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


# --- Reading the local revision out of .git ----------------------------------
genuine_root = config.ROOT
scratch = Path(tempfile.mkdtemp(prefix="pc-git-"))
config.ROOT = scratch
check("no .git (a downloaded zip): the version is unknown", updates.current(), "")

branch_ref = scratch / ".git" / "refs" / "heads" / "main"
branch_ref.parent.mkdir(parents=True)
(scratch / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
branch_ref.write_text("a" * 40 + "\n")
check("the branch's commit is read", updates.current(), "a" * 40)

branch_ref.unlink()
(scratch / ".git" / "packed-refs").write_text(
    "# pack-refs with: peeled\n" + "b" * 40 + " refs/heads/main\n")
check("...also when git has packed it away", updates.current(), "b" * 40)

(scratch / ".git" / "HEAD").write_text("c" * 40 + "\n")
check("...and on a single commit", updates.current(), "c" * 40)

config.ROOT = genuine_root
check("this folder's own version is found", len(updates.current()), 40)

# --- Asking the remote --------------------------------------------------------
class Reply:
    """The slice of an HTTP response the update check actually reads."""

    def __init__(self, code, payload=None, content=b""):
        self.status_code = code
        self._payload = payload
        self.content = content

    def json(self):
        return self._payload


requests_seen = []
remote = {"top": "", "refs_code": 200, "compare": None}


def refs_advertisement(sha):
    encoded = sha.encode()
    return (b"001e# service=git-upload-pack\n0000015b" + encoded
            + b" HEAD\x00multi_ack thin-pack\n003f" + encoded
            + b" refs/heads/main\n0000")


def stand_in_get(url, timeout=None, headers=None, params=None):
    requests_seen.append(url)
    if url.endswith("/info/refs"):
        body = refs_advertisement(remote["top"]) if remote["top"] else b""
        return Reply(remote["refs_code"], content=body)
    return remote["compare"] or Reply(403, {"message": "rate limit"})


updates.httpx.get = stand_in_get
started_on = updates.RUNNING
check("the version ClipVault Studio started on is remembered", len(started_on), 40)

NEWER = "1" * 40
NEWEST = "2" * 40
two_commits = Reply(200, {"ahead_by": 2, "commits": [
    {"sha": "aaaaaaa1",
     "commit": {"message": "Connect TikTok in one click\n\nlong text",
                "committer": {"date": "2026-11-15T10:00:00Z"}}},
    {"sha": NEWER,
     "commit": {"message": "Captions always in English",
                "committer": {"date": "2026-11-16T10:00:00Z"}}},
]})

remote.update(top=started_on)
check("up to date: no notice", updates.check(force=True), None)
check("...and only the one small question was asked",
      [url.split("/")[-1] for url in requests_seen], ["refs"])
check("it goes to the address git itself uses, not the API",
      requests_seen[0], f"https://github.com/{updates.REPO}.git/info/refs")

requests_seen.clear()
remote.update(top=NEWER, compare=two_commits)
notice = updates.check(force=True)
check("a new commit is noticed while ClipVault Studio is running, with no restart",
      (notice["behind"], notice["latest"], notice["current"], notice["restart"]),
      (2, "1111111", started_on[:7], False))
check("newest change first, one line each, with its date",
      [(note["title"], note["date"]) for note in notice["notes"]],
      [("Captions always in English", "2026-11-16"),
       ("Connect TikTok in one click", "2026-11-15")])

requests_seen.clear()
for _ in range(5):
    updates.check(force=True)
check("the list of changes is asked for once per new commit, not every minute",
      sum("api.github.com" in url for url in requests_seen), 0)
check("a look inside the same minute asks nothing at all",
      (requests_seen.clear(), updates.check(), len(requests_seen))[1:], (notice, 0))

requests_seen.clear()
remote.update(top=NEWEST, compare=None)
notice = updates.check(force=True)
check("when the API will not say what changed, the notice still shows",
      (notice["latest"], notice["behind"], notice["notes"]), ("2222222", None, []))

# The folder catches up while the process keeps running: now a restart is due.
genuine_current = updates.current
updates.current = lambda: NEWEST
remote.update(compare=two_commits)
updates._state["notes"] = None
notice = updates.check(force=True)
check("after git pull, the notice asks for a restart instead", notice["restart"], True)
updates.current = genuine_current

remote.update(compare=Reply(200, {"ahead_by": 0, "commits": []}), top="3" * 40)
check("a copy with its own newer commits is not told to update",
      updates.check(force=True), None)

remote.update(refs_code=404, top=NEWER)
check("a private or unknown repository: no notice, no error",
      updates.check(force=True), None)

remote.update(refs_code=200, top=NEWER, compare=two_commits)
displayed = updates.check(force=True)


def unreachable(*args, **kwargs):
    raise OSError("offline")


updates.httpx.get = unreachable
check("offline for a moment: the notice stays, no error",
      updates.check(force=True), displayed)

# --- Who gets told -------------------------------------------------------------
updates.httpx.get = stand_in_get
dashboard = TestClient(server.app, base_url="http://127.0.0.1:8765")
status = dashboard.get("/api/status").json()
check("the owner's dashboard gets the notice", (status["update"] or {}).get("behind"), 2)

updates.ON = False
check("CLIPVAULT_STUDIO_UPDATE_CHECK=0: never asks, never tells",
      (updates.check(force=True), dashboard.get("/api/status").json()["update"]),
      (None, None))

print("ALL PASSED" if not failures else f"{len(failures)} failed")
db.engine.dispose()
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
shutil.rmtree(scratch, ignore_errors=True)
sys.exit(1 if failures else 0)
