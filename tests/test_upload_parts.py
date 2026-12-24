"""Uploading a large video in slices.

The slices must join back into exactly the file that was sent, only the
owner may touch an upload in progress, and an abandoned upload must stop
blocking new ones. Usage: test_upload_parts.py <base url of a running test server>"""
import hashlib
import os
import sys
from pathlib import Path

import httpx

BASE = sys.argv[1]
failures = []


def check(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"   {detail}" if detail else ""))
    if not condition:
        failures.append(label)


def make_account(address):
    # Only this machine is contacted, so environment proxy settings are ignored:
    # with IPv6 entries in NO_PROXY, httpx 0.28.1 raises InvalidURL while merely
    # building a client, which would end the run before any check.
    session = httpx.Client(base_url=BASE, headers={"Origin": BASE}, timeout=120, trust_env=False)
    session.post("/api/auth/signup", json={"email": address, "password": "test-pass-123", "name": "U"})
    return session


owner = make_account("pieces-a@example.com")
stranger = make_account("pieces-b@example.com")

# Uploads require a confirmed address. The test server sends no mail, so mark
# both accounts confirmed directly in its database, then sign in again.
sys.path.insert(0, os.getcwd())
import time                                    # noqa: E402

import sqlalchemy as sa                        # noqa: E402

from studio import db                          # noqa: E402

db.init()
with db.engine.begin() as connection:
    rows = connection.execute(
        sa.select(db.users.c.id).where(db.users.c.email.like("pieces-%"))).all()
    for (user_id,) in rows:
        connection.execute(db.email_ok.insert().values(user_id=user_id, verified_at=time.time()))
for session, address in ((owner, "pieces-a@example.com"), (stranger, "pieces-b@example.com")):
    session.post("/api/auth/login", json={"email": address, "password": "test-pass-123"})

status = owner.get("/api/status").json()
slice_mb = status["upload_part_mb"]
payload = os.urandom(int(slice_mb * 1024 * 1024 * 2.4))   # two whole slices plus a short tail
RAW = {"Content-Type": "application/octet-stream"}

# A very long downloader-style name still ends in .mp4 and must be accepted.
long_name = ("YTDown.com_YouTube_Media_JaZAapq9WH0_13-Nov-2026-Question-Answer-Session-With-Public-"
             + "x" * 80 + "_720p.mp4")
reply = owner.post("/api/upload/start", json={"name": long_name, "size": 1000, "options": {}, "creator": ""})
check("a downloader's long file name is still taken as mp4", reply.status_code == 200, reply.text[:120])
if reply.status_code == 200:
    owner.delete(f"/api/upload/{reply.json()['id']}")
reply = owner.post("/api/upload/start",
                   json={"name": "setup.exe", "size": 1000, "options": {}, "creator": ""})
check("a file that is not a video is still refused", reply.status_code == 400)

started = owner.post("/api/upload/start",
                     json={"name": "big video.mp4", "size": len(payload),
                           "options": {"max_clips": 2}, "creator": ""}).json()
check("a big file is split into pieces", started.get("parts") == 3, str(started))
slice_size = started["part"]
upload_id = started["id"]


def slice_of(index):
    return payload[index * slice_size:(index + 1) * slice_size]


check("someone else cannot add to my upload",
      stranger.put(f"/api/upload/{upload_id}/0", content=slice_of(0), headers=RAW).status_code == 404)
check("a piece of the wrong size is refused",
      owner.put(f"/api/upload/{upload_id}/0", content=slice_of(0)[:-5], headers=RAW).status_code == 400)
check("a piece number that does not exist is refused",
      owner.put(f"/api/upload/{upload_id}/9", content=b"x", headers=RAW).status_code == 400)
for index in (2, 0):   # deliberately out of order
    sent = owner.put(f"/api/upload/{upload_id}/{index}", content=slice_of(index), headers=RAW)
    check(f"piece {index + 1} is accepted", sent.status_code == 200)
reply = owner.post(f"/api/upload/{upload_id}/finish", json={})
check("joining before every piece has arrived is refused", reply.status_code == 409)
owner.put(f"/api/upload/{upload_id}/1", content=slice_of(1), headers=RAW)
owner.put(f"/api/upload/{upload_id}/1", content=slice_of(1), headers=RAW)   # a retry sends it twice
check("someone else cannot finish my upload",
      stranger.post(f"/api/upload/{upload_id}/finish", json={}).status_code == 404)
reply = owner.post(f"/api/upload/{upload_id}/finish", json={})
job = reply.json()
check("the pieces are joined into a video", reply.status_code == 200 and bool(job.get("id")), reply.text[:120])
check("finishing twice does not make a second video",
      owner.post(f"/api/upload/{upload_id}/finish", json={}).status_code == 404)

data_dir = os.environ.get("CLIPVAULT_STUDIO_DATA")
if data_dir and job.get("id"):
    found = list(Path(data_dir).glob(f"users/*/jobs/{job['id']}/source.mp4"))
    same = bool(found) and (hashlib.sha256(found[0].read_bytes()).hexdigest()
                            == hashlib.sha256(payload).hexdigest())
    check("the file arrived byte for byte", same)
    check("no pieces are left behind", not list(Path(data_dir).glob("tmp/uploads/up-*")))
check("someone else does not see my video",
      all(entry["id"] != job.get("id") for entry in stranger.get("/api/jobs").json()))

ceiling = status["max_upload_mb"] * 1024 * 1024
check("a file over the limit is refused before anything is sent",
      owner.post("/api/upload/start", json={"name": "x.mp4", "size": ceiling + 1}).status_code == 413)
check("a file that is not a video is refused",
      owner.post("/api/upload/start", json={"name": "x.exe", "size": 5000}).status_code == 400)
check("a made-up size is refused",
      owner.post("/api/upload/start", json={"name": "x.mp4", "size": -4}).status_code == 400)
anonymous = httpx.Client(base_url=BASE, headers={"Origin": BASE}, trust_env=False)
check("without signing in nothing can be started",
      anonymous.post("/api/upload/start", json={"name": "x.mp4", "size": 10}).status_code == 401)
oversized = owner.put(f"/api/upload/{'0' * 24}/0",
                      content=b"x" * ((slice_mb + 9) * 1024 * 1024), headers=RAW)
check("an oversized request to the pieces address is cut off",
      oversized.status_code == 413, str(oversized.status_code))
cancelled = owner.post("/api/upload/start", json={"name": "y.mp4", "size": 1000}).json()
deleted = owner.delete(f"/api/upload/{cancelled['id']}").status_code == 200
after_delete = owner.put(f"/api/upload/{cancelled['id']}/0", content=b"x" * 1000, headers=RAW)
check("an upload can be cancelled", deleted and after_delete.status_code == 404)

# Closing a tab mid-upload sends no goodbye. Such leftovers must not occupy
# the per-user slots for hours, and clearing them must spare other people.
if data_dir:
    uploads_root = Path(data_dir) / "tmp" / "uploads"
    owners_upload = owner.post("/api/upload/start", json={"name": "a-left.mp4", "size": 1000}).json()["id"]
    batch = [stranger.post("/api/upload/start", json={"name": f"b{i}.mp4", "size": 1000})
             for i in range(status["max_batch"])]
    check("several uploads can run at once",
          all(item.status_code == 200 for item in batch), str([item.status_code for item in batch]))
    one_more = stranger.post("/api/upload/start", json={"name": "one-more.mp4", "size": 1000})
    check("past the limit a new upload is refused", one_more.status_code == 429, str(one_more.status_code))
    long_ago = time.time() - 20 * 60   # pretend those tabs closed twenty minutes ago
    for folder in uploads_root.glob("up-*"):
        for path in [folder, *folder.iterdir()]:
            os.utime(path, (long_ago, long_ago))
    retry = stranger.post("/api/upload/start", json={"name": "after.mp4", "size": 1000})
    check("uploads left behind for a while stop counting", retry.status_code == 200, retry.text[:120])
    remaining = sum(1 for item in batch if (uploads_root / f"up-{item.json()['id']}").exists())
    check("they are cleared away", remaining == 0)
    check("someone else's upload is not cleared by me", (uploads_root / f"up-{owners_upload}").exists())
    active_id = stranger.post("/api/upload/start", json={"name": "busy.mp4", "size": 1000}).json()["id"]
    owner.post("/api/upload/start", json={"name": "a-new.mp4", "size": 1000})
    check("an upload that is still moving is kept", (uploads_root / f"up-{active_id}").exists())

print("\n%d failed" % len(failures) if failures else "\nALL PASSED")
sys.exit(1 if failures else 0)
