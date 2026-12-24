"""Where Studio keeps its files: a nearly-full drive is explained in plain terms, and the folder can be
swapped for another one. The swap is picked in the dashboard and only carried out on the following
launch, before anything has the old folder open. Everything happens inside throwaway folders."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

workspace = Path(tempfile.mkdtemp(prefix="pc-stor-"))
current_dir = workspace / "old-data"
target_dir = workspace / "bigger drive" / "ClipVault Studio"
pointer_file = workspace / "storage.json"

# Start from a clean slate: no folder forced through the environment, so the pointer file decides.
for forced in ("CLIPVAULT_STUDIO_DATA", "CLIPVAULT_STUDIO_MODELS"):
    os.environ.pop(forced, None)
os.environ.update(
    DATABASE_URL="",
    CLIPVAULT_STUDIO_STORAGE_FILE=str(pointer_file),
    CLIPVAULT_STUDIO_ACCOUNTS="0",
    CLIPVAULT_STUDIO_PUBLIC_URL="http://127.0.0.1:8765",
)
pointer_file.write_text(json.dumps({"path": str(current_dir)}))

sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import config, db, load, server, storage  # noqa: E402

db.init()
problems = []


def verify(label, actual, expected=True):
    """Compare, allowing a tuple of expected values where some entries are predicates."""
    if isinstance(expected, tuple) and any(callable(item) for item in expected):
        matched = len(actual) == len(expected) and all(
            item(value) if callable(item) else value == item
            for value, item in zip(actual, expected)
        )
    elif callable(expected):
        matched = expected(actual)
    else:
        matched = actual == expected
    print(("PASS " if matched else "FAIL ") + label + ("" if matched else f"   got {actual!r}"))
    if not matched:
        problems.append(label)


verify("the folder chosen in the dashboard is the one in use",
       (config.DATA_DIR, config.DATA_FROM), (current_dir, "chosen"))

clip_file = current_dir / "users" / "u_local" / "jobs" / "job1" / "clip01.mp4"
clip_file.parent.mkdir(parents=True)
clip_file.write_bytes(b"v" * 5000)

client = TestClient(server.app, base_url="http://127.0.0.1:8765")
ORIGIN = {"Origin": "http://127.0.0.1:8765"}

# What the Storage settings page reports.
storage._used["at"] = 0
page = client.get("/api/storage").json()
verify("it shows the folder, how much ClipVault Studio uses, and the room on the drive",
       (page["path"], storage.used_bytes(), page["free_gb"] > 0, page["fixed"], page["pending"]),
       (str(current_dir.resolve()), lambda n: n >= 5000, True, False, ""))
verify("a folder window is only offered on the computer ClipVault Studio runs on",
       (page["local"], client.post("/api/storage/open", headers=ORIGIN).status_code), (False, 400))

# Pretend the drive is nearly out of space: starting work should explain, not just fail.
load._state.update(disk_free=0.4, at=10 ** 12)
load._started = True
reply = client.post("/api/jobs", json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}, headers=ORIGIN)
detail = reply.json()["detail"]
verify("a full drive says which drive, how much is left, and what to do",
       (reply.status_code, all(part in detail for part in ("almost full", "GB free", "Settings, Storage"))),
       (507, True))
verify("the dashboard is told too", client.get("/api/status").json()["disk_full"], True)
load._state.update(disk_free=99.0)


def choose(body):
    return client.put("/api/storage", json=body, headers=ORIGIN)


# Bad choices are turned away; a good one is remembered for the next launch.
verify("no folder given", choose({"path": ""}).status_code, 400)
verify("not a whole path", choose({"path": "videos"}).status_code, 400)
verify("the same folder", choose({"path": str(current_dir)}).status_code, 400)
verify("a folder inside the current one", choose({"path": str(current_dir / "inner")}).status_code, 400)
verify("from another website",
       client.put("/api/storage", json={"path": str(target_dir)},
                  headers={"Origin": "https://evil.example"}).status_code, 403)
reply = choose({"path": str(target_dir), "move": True})
verify("a good folder is accepted for the next start",
       (reply.status_code, reply.json()["pending"], reply.json()["path"]),
       (200, str(target_dir.resolve()), str(current_dir.resolve())))
verify("nothing is moved while ClipVault Studio is running",
       clip_file.is_file() and not (target_dir / "users").exists())
verify("undo forgets the choice",
       (choose({"cancel": True}).json()["pending"], json.loads(pointer_file.read_text())),
       ("", {"path": str(current_dir.resolve())}))
choose({"path": str(target_dir), "move": True})
db.engine.dispose()


def launch(extra_env=None):
    """Start a fresh interpreter the way a relaunch would, asking which folder it picked."""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", **(extra_env or {})}
    snippet = "from studio import config; print('USING', config.DATA_DIR)"
    return subprocess.run([sys.executable, "-c", snippet], capture_output=True, text=True,
                          env=env, encoding="utf-8", errors="replace")


# The relaunch performs the move, then works from the new home.
run = launch()
moved_clip = target_dir / "users" / "u_local" / "jobs" / "job1" / "clip01.mp4"
verify("the next start uses the new folder", f"USING {target_dir.resolve()}" in run.stdout)
verify("the clips were moved there", moved_clip.read_bytes() == b"v" * 5000)
verify("the database went with them", (target_dir / "clipvault-studio.db").is_file())
verify("nothing is left in the old place", not current_dir.exists() or not any(current_dir.iterdir()))
verify("the move is done once", json.loads(pointer_file.read_text()), {"path": str(target_dir.resolve())})
run = launch()
verify("a later start changes nothing",
       ("Moving" in run.stdout, f"USING {target_dir.resolve()}" in run.stdout), (False, True))

# A folder pinned in .env outranks the dashboard, which then may not change it.
env = {**os.environ, "PYTHONIOENCODING": "utf-8", "CLIPVAULT_STUDIO_DATA": str(workspace / "from-env")}
snippet = ("from studio import config, storage\ntry:\n    storage.change(r'" + str(workspace / "x")
           + "')\nexcept ValueError as e:\n    print(config.DATA_FROM, '|', e)")
run = subprocess.run([sys.executable, "-c", snippet], capture_output=True, text=True,
                     env=env, encoding="utf-8", errors="replace")
verify("a folder set in .env is left to .env", run.stdout.startswith("env |") and ".env" in run.stdout)

print("ALL PASSED" if not problems else f"{len(problems)} failed")
shutil.rmtree(workspace, ignore_errors=True)
sys.exit(1 if problems else 0)
