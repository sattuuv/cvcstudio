"""Upgrading an old install must lose nothing.

A data folder is built the way the first open-source release wrote it -- old
database tables only, old creator settings, a finished video with clips,
ai.json, storage.json, a connected account and a scheduled post -- then the
current code is started on it with sign-in off. Everything is checked
through the app itself, an old clip is rendered again, and afterwards the
folder and database are inspected to prove nothing was deleted.
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEST_PORT = int(os.environ.get("CLIPVAULT_STUDIO_UPGRADE_PORT", "8788"))
BASE_URL = f'http://127.0.0.1:{TEST_PORT}'
problems = []

def verify(label, actual, expected=True):
    matched = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if matched else "FAIL ") + label + ("" if matched else f"   got {actual!r}"))
    if not matched:
        problems.append(label)


scratch_root = Path(tempfile.mkdtemp(prefix="pc-upgrade-"))
data_dir = scratch_root / "ClipVault Studio data"
OWNER_ID = "u_local"
now_ts = time.time()
LEGACY_SCHEMA = """
CREATE TABLE users (id VARCHAR(40) NOT NULL, email VARCHAR(254) NOT NULL, name VARCHAR(120) DEFAULT '' NOT NULL,
  password_hash VARCHAR(300), google_sub VARCHAR(64), is_admin BOOLEAN DEFAULT 0 NOT NULL, disabled BOOLEAN DEFAULT 0 NOT NULL,
  created_at FLOAT NOT NULL, last_seen FLOAT, PRIMARY KEY (id), UNIQUE (email), UNIQUE (google_sub));
CREATE TABLE email_ok (user_id VARCHAR(40) NOT NULL, verified_at FLOAT NOT NULL, PRIMARY KEY (user_id));
CREATE TABLE admin_log (id INTEGER NOT NULL, t FLOAT NOT NULL, admin_id VARCHAR(40) NOT NULL, action VARCHAR(30) NOT NULL,
  target_id VARCHAR(40), detail VARCHAR(300) DEFAULT '' NOT NULL, PRIMARY KEY (id));
CREATE INDEX ix_admin_log_t ON admin_log (t);
CREATE TABLE sessions (token_hash VARCHAR(64) NOT NULL, user_id VARCHAR(40) NOT NULL, created_at FLOAT NOT NULL,
  expires_at FLOAT NOT NULL, ip VARCHAR(64), agent VARCHAR(300), PRIMARY KEY (token_hash),
  FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE);
CREATE INDEX ix_sessions_user_id ON sessions (user_id);
CREATE TABLE usage (id INTEGER NOT NULL, user_id VARCHAR(40) NOT NULL, t FLOAT NOT NULL, tokens_in INTEGER DEFAULT '0' NOT NULL,
  tokens_out INTEGER DEFAULT '0' NOT NULL, purpose VARCHAR(60) NOT NULL, creator VARCHAR(80), place VARCHAR(200), PRIMARY KEY (id),
  FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE);
CREATE INDEX usage_user_t ON usage (user_id, t);
CREATE TABLE email_tokens (token_hash VARCHAR(64) NOT NULL, user_id VARCHAR(40) NOT NULL, purpose VARCHAR(10) NOT NULL,
  expires_at FLOAT NOT NULL, used_at FLOAT, PRIMARY KEY (token_hash), FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE);
CREATE INDEX ix_email_tokens_user_id ON email_tokens (user_id);
CREATE TABLE feedback (id INTEGER NOT NULL, user_id VARCHAR(40), t FLOAT NOT NULL, kind VARCHAR(10) NOT NULL, message TEXT NOT NULL,
  page VARCHAR(200) DEFAULT '' NOT NULL, context VARCHAR(1000) DEFAULT '' NOT NULL, status VARCHAR(10) DEFAULT 'new' NOT NULL,
  updated_at FLOAT NOT NULL, PRIMARY KEY (id), FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE SET NULL);
CREATE INDEX ix_feedback_t ON feedback (t);
CREATE INDEX ix_feedback_status ON feedback (status);
CREATE TABLE notices (id INTEGER NOT NULL, user_id VARCHAR(40) NOT NULL, t FLOAT NOT NULL, kind VARCHAR(20) NOT NULL,
  title VARCHAR(160) NOT NULL, body VARCHAR(400) DEFAULT '' NOT NULL, link VARCHAR(200) DEFAULT '' NOT NULL, ref VARCHAR(80),
  read_at FLOAT, PRIMARY KEY (id), FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE);
CREATE INDEX notices_user_t ON notices (user_id, t);
"""
data_dir.mkdir(parents=True)
db_conn = sqlite3.connect(str(data_dir / "clipvault-studio.db"))
db_conn.executescript(LEGACY_SCHEMA)
db_conn.execute(
    "INSERT INTO users (id, email, name, is_admin, disabled, created_at) VALUES (?, 'you@localhost', 'You', 1, 0, ?)",
    (OWNER_ID, now_ts - 86400 * 30))
db_conn.execute("INSERT INTO email_ok VALUES (?, ?)", (OWNER_ID, now_ts - 86400 * 30))
db_conn.execute(
    "INSERT INTO usage (user_id, t, tokens_in, tokens_out, purpose, creator, place) VALUES (?, ?, 5000, 800, 'Video: finding clips', 'streamer', 'Old stream')",
    (OWNER_ID, now_ts - 3600))
db_conn.execute(
    "INSERT INTO notices (user_id, t, kind, title, body, link) VALUES (?, ?, 'clips', '1 clip ready', 'Old stream', '/app/creators/streamer')",
    (OWNER_ID, now_ts - 3500))
db_conn.execute(
    "INSERT INTO feedback (user_id, t, kind, message, status, updated_at) VALUES (?, ?, 'idea', 'An idea from before', 'new', ?)",
    (OWNER_ID, now_ts - 3400, now_ts - 3400))
db_conn.commit()
db_conn.close()
(data_dir / "ai.json").write_text(json.dumps({"provider": "openai", "models": ["gpt-old-model"],
    "base_url": "", "key": "sk-old-test-key-1234567890"}), encoding="utf-8")
(scratch_root / "storage.json").write_text(json.dumps({"path": str(data_dir)}, indent=1),
    encoding="utf-8")
user_dir = data_dir / "users" / OWNER_ID
streamer_creator = {"name": "Streamer", "channel": "https://www.twitch.tv/somebody",
    "style": "hype", "layout": "gameplay", "captions": False, "min_len": 15, "max_len": 60,
    "max_clips": 6, "min_score": 80, "auto_watch": False, "buffer_min": 20, "live_per_hour": 4,
    "ai_every_min": 3, "ai_only_on_spike": True, "auto_jump_pct": 60, "plan": "free",
    "decide_mode": "both", "must_clip_min": 0, "min_gap_min": 2, "game": "valorant",
    "hook_text": "WATCH THIS", "description_text": "", "trigger_words": "clip that, clip it",
    "autopost": False, "accounts": [], "post_min_score": 75, "post_gap_min": 45, "daily_cap": 6,
    "privacy": "public", "post_footer": "", "rate_per_1k": 0.0,
    "channels": {"twitch": "https://www.twitch.tv/somebody"}, "lang": "en", "id": "streamer",
    "created": now_ts - 86400 * 20}
second_creator = dict(streamer_creator, name="Second", id="second", style="bounce", layout="blur",
    captions=True, game="", hook_text="", channel="", channels={}, created=now_ts - 86400 * 10)
for c in (streamer_creator, second_creator):
    (user_dir / "creators" / c["id"]).mkdir(parents=True)
    (user_dir / "creators" / c["id"] / "creator.json").write_text(json.dumps(c, indent=1),
        encoding="utf-8")
    (user_dir / "creators" / c["id"] / "log.jsonl").write_text(json.dumps({"t": now_ts - 3600,
        "msg": "Clip ready (score 88): A big play"}) + '\n', encoding="utf-8")
JOB_ID = "20261110-120000-0123456789"
job_dir = user_dir / "creators" / "streamer" / "videos" / JOB_ID
(job_dir / "clips").mkdir(parents=True)
source_file = job_dir / "source.mp4"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=20:r=30",
    "-f", "lavfi", "-i", "sine=frequency=300:d=20", "-shortest", "-c:v", "libx264", "-preset",
    "ultrafast", "-c:a", "aac", str(source_file)], check=True)
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=360x640:d=12",
    "-c:v", "libx264", "-preset", "ultrafast", str(job_dir / "clips" / "clip01.mp4")], check=True)
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=360x640",
    "-frames:v", "1", str(job_dir / "clips" / "clip01.jpg")], check=True)
word_rows = [{"w": word_text, "s": 2.0 + index * 0.5, "e": 2.4 + index * 0.5} for index,
    word_text in enumerate("no way he just hit that shot from across the whole map".split())]
(job_dir / "words.json").write_text(json.dumps(word_rows), encoding="utf-8")
clip_row = {"start": 2.0, "end": 14.0, "score": 88, "category": "clutch", "hook": "WATCH THIS",
    "title": "A big play", "description": "He hit it from across the map. #valorant #clutch",
    "hashtags": ["valorant", "clutch"], "highlight_words": ["shot"], "reason": "The shot.",
    "id": "clip01", "style": "hype", "layout": "gameplay", "captions": True, "status": "done",
    "version": 1, "facecam": [0.7, 0.05, 0.25, 0.25], "file": "clip01.mp4", "cover": "clip01.jpg",
    "made_at": now_ts - 3600, "error": None, "hashtags_in_description": True,
    "fixed_words": word_rows, "fixed_for": [2.0, 14.0, "en2"]}
(job_dir / "clips" / "clip01.json").write_text(json.dumps({key: clip_row[key] for key in ("title",
    "description", "hashtags", "hook", "start", "end", "score")}), encoding="utf-8")
job_row = {"id": JOB_ID, "user": OWNER_ID, "kind": "video", "creator": "streamer",
    "dir": str(job_dir), "created": now_ts - 7200, "source": {"type": "file",
    "path": str(source_file), "name": "Old stream.mp4"}, "source_path": str(source_file),
    "options": {"max_clips": 6, "min_len": 15, "max_len": 60, "style": "hype", "layout": "gameplay",
    "quality": 720, "range_start": None, "range_end": None, "captions": False,
    "hook_text": "WATCH THIS", "description_text": "", "lang": "en"}, "status": "done",
    "stage": "Done", "progress": 1.0, "title": "Old stream", "uploader": "somebody",
    "duration": 20.0, "width": 640, "height": 360, "lang": "en", "facecam": [0.7, 0.05, 0.25, 0.25],
    "clips": [clip_row], "error": None, "ai": {"model": "gpt-old-model", "tokens": 5800, "note": "",
    "log": []}, "took": 95, "paid_blocks": 1, "done_blocks": 1}
(job_dir / "job.json").write_text(json.dumps(job_row, indent=1), encoding="utf-8")
JOB_ID_2 = "20261111-090000-abcdef0123"
job2_dir = user_dir / "jobs" / JOB_ID_2
(job2_dir / "clips").mkdir(parents=True)
(job2_dir / "clips" / "clip01.mp4").write_bytes(b'\x00' * 2000)
job2_row = dict(job_row, id=JOB_ID_2, creator=None, dir=str(job2_dir), source={"type": "url",
    "url": "https://www.youtube.com/watch?v=abcdefghijk", "name": "A video"}, source_path="",
    title="A video", options=dict(job_row["options"], style="bounce", layout="blur", captions=True,
    hook_text=""), clips=[dict(clip_row, style="bounce", layout="blur", hook="Old heading",
    facecam=None, fixed_words=None, fixed_for=None)])
job2_row.pop("facecam")
(job2_dir / "job.json").write_text(json.dumps(job2_row, indent=1), encoding="utf-8")
(user_dir / "accounts").mkdir(parents=True)
account_row = {"id": "yt_UC123", "platform": "youtube", "name": "My Channel",
    "added": now_ts - 86400, "refresh_token": "old-refresh-token",
    "access_token": "old-access-token", "expires": now_ts - 60}
(user_dir / "accounts" / "accounts.json").write_text(json.dumps([account_row], indent=1),
    encoding="utf-8")
post_row = {"id": "0123456789abcdef", "user": OWNER_ID, "job": JOB_ID, "clip": "clip01",
    "creator": "streamer", "account": "yt_UC123", "account_name": "My Channel",
    "platform": "youtube", "status": "scheduled", "due_at": now_ts + 7 * 86400,
    "created": now_ts - 600, "title": "A big play", "score": 88, "tries": 0, "url": "",
    "remote_id": "", "error": None, "views": None}
(data_dir / "posts.json").write_text(json.dumps([post_row], indent=1), encoding="utf-8")
files_before = {str(path_item.relative_to(data_dir)): path_item.stat(
    ).st_size for path_item in data_dir.rglob("*") if path_item.is_file()}
child_env = {key: v for key, v in os.environ.items() if not key.startswith("CLIPVAULT_STUDIO_") and
    key not in ("DATABASE_URL",)}
child_env.update(CLIPVAULT_STUDIO_STORAGE_FILE=str(scratch_root / "storage.json"),
    CLIPVAULT_STUDIO_MODELS=os.environ.get("CLIPVAULT_STUDIO_MODELS", ""), PYTHONIOENCODING="utf-8")
r = subprocess.run([sys.executable, "-c",
    "from studio import config; print(config.DATA_DIR); print(config.ACCOUNTS)"], cwd=PROJECT_ROOT,
    env=child_env, capture_output=True, text=True, encoding="utf-8")

# The new code finds the old folder through storage.json.
verify("the folder chosen in Settings, Storage is found again (storage.json)",
    (r.stdout.splitlines() or [""])[0], str(data_dir))
verify("sign-in stays off by default", (r.stdout.splitlines() or ["", ""])[-1], "False")
child_env.update(CLIPVAULT_STUDIO_DATA=str(data_dir), CLIPVAULT_STUDIO_PORT=str(TEST_PORT),
    CLIPVAULT_STUDIO_HOST="127.0.0.1", CLIPVAULT_STUDIO_AUTO_RELOAD="0",
    CLIPVAULT_STUDIO_FETCH_MODEL="0", CLIPVAULT_STUDIO_UPDATE_CHECK="0", PYTHONUNBUFFERED="1",
    GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="")
log_path = scratch_root / "server.log"
log_file = log_path.open("w", encoding="utf-8")
server_proc = subprocess.Popen([sys.executable, "-m", "studio.server"], cwd=PROJECT_ROOT,
    env=child_env, stdout=log_file, stderr=subprocess.STDOUT)
HEADERS = {"Origin": BASE_URL, "Content-Type": "application/json"}

def call_api(path, body=None, method=None):
    request_obj = urllib.request.Request(BASE_URL + path,
        data=None if body is None else json.dumps(body).encode(), headers=HEADERS, method=method or
        ("GET" if body is None else "POST"))
    try:
        with urllib.request.urlopen(request_obj, timeout=30) as response_obj:
            raw_body = response_obj.read()
            return (response_obj.status, json.loads(raw_body) if raw_body[:1] in (b'{',
                b'[') else raw_body)
    except urllib.error.HTTPError as e:
        return (e.code, e.read().decode("utf-8", "replace"))


try:
    for _ in range(90):
        try:
            urllib.request.urlopen(BASE_URL + "/healthz", timeout=2)
            break
        except Exception:
            if server_proc.poll() is not None:
                break
            time.sleep(1)
    is_up = server_proc.poll() is None
    # Start the current server on the legacy folder, sign-in off.
    verify("the new version starts on the old folder", is_up)
    if not is_up:
        log_file.flush()
        print(log_path.read_text(encoding="utf-8", errors="replace")[-3000:])
        sys.exit(1)
    status_code, me_payload = call_api("/api/auth/me")
    me_payload = (me_payload or {}).get("user") or {} if isinstance(me_payload, dict) else {}
    verify("no sign-in: the owner is the same account as before, and admin", (status_code,
        me_payload.get("id"), me_payload.get("is_admin")), (200, OWNER_ID, True))
    status_code, creators_payload = call_api("/api/creators")
    creator_rows = creators_payload if isinstance(creators_payload, list) else (creators_payload or
        {}).get("creators", []) if isinstance(creators_payload, dict) else []
    creators_by_id = {c.get("id"): c for c in creator_rows}
    # Creators survive, old looks becoming templates of the same look.
    verify("both creators are there", (status_code, sorted(creators_by_id)), (200, ["second",
        "streamer"]))
    streamer_row = creators_by_id.get("streamer") or {}
    verify("...with their settings: channel, game, their own big text, captions off",
        (streamer_row.get("channel"), streamer_row.get("game"), streamer_row.get("hook_text"),
        streamer_row.get("captions")), ("https://www.twitch.tv/somebody", "valorant", "WATCH THIS",
        False))
    verify(
        "...and their old look (Hype, Gameplay with the cam) becomes a template of the same look",
        (streamer_row.get("style"), streamer_row.get("layout"), bool(streamer_row.get("template"))),
        ("hype", "gameplay", True))
    verify("...while one on the old defaults keeps the account's default template",
        ((creators_by_id.get("second") or {}).get("style"), (creators_by_id.get("second") or
        {}).get("template")), ("bounce", ""))
    status_code, jobs_payload = call_api("/api/jobs")
    jobs_by_id = {job_payload.get("id"): job_payload for job_payload in (jobs_payload if isinstance(
        jobs_payload, list) else [])}
    # Videos and clips survive, media still served.
    verify("both videos are listed", (status_code, sorted(jobs_by_id)), (200, sorted([JOB_ID,
        JOB_ID_2])))
    job_payload = jobs_by_id.get(JOB_ID) or {}
    verify("the finished video is still finished, with its clip", (job_payload.get("status"),
        [(c.get("id"), c.get("status")) for c in job_payload.get("clips", [])]), ("done",
        [("clip01", "done")]))
    clip_payload = (job_payload.get("clips") or [{}])[0]
    verify("...its title, heading, description and hashtags kept", (clip_payload.get("title"),
        clip_payload.get("hook"), clip_payload.get("hashtags")), ("A big play", "WATCH THIS",
        ["valorant", "clutch"]))
    request_obj = urllib.request.Request(f'{BASE_URL}/media/{JOB_ID}/clip01.mp4', headers=HEADERS)
    try:
        got = urllib.request.urlopen(request_obj, timeout=30).read()
    except Exception as e:
        got = repr(e).encode()
    verify("the clip's video can still be opened",
        got == (job_dir / "clips" / "clip01.mp4").read_bytes())
    status_code, ai_payload = call_api("/api/ai")
    # AI settings, connected account and scheduled post survive;
    # secrets are never sent back to the page.
    verify("the AI service, model and key from ai.json are still set", (status_code, (ai_payload or
        {}).get("provider"), (ai_payload or {}).get("models"), (ai_payload or {}).get("has_key")),
        (200, "openai", ["gpt-old-model"], True))
    verify("...and the key is never sent back", "sk-old-test-key" in json.dumps(ai_payload), False)
    status_code, accounts_payload = call_api("/api/accounts")
    verify("the connected YouTube account is still connected", (status_code, [(item.get("platform"),
        item.get("name")) for item in (accounts_payload if isinstance(accounts_payload,
        list) else [])]), (200, [("youtube", "My Channel")]))
    verify("...and its tokens never reach the page",
        "old-refresh-token" in json.dumps(accounts_payload), False)
    status_code, schedule_payload = call_api(
        f'/api/schedule?start={now_ts - 86400}&end={now_ts + 30 * 86400}')
    schedule_row = next((path_item for path_item in (schedule_payload or {}).get("posts",
        []) if path_item.get("id") == "0123456789abcdef"), {}) if isinstance(schedule_payload,
        dict) else {}
    verify("the post waiting to go out is still waiting", (status_code, schedule_row.get("status")),
        (200, "scheduled"))
    status_code, usage_payload = call_api("/api/usage")
    verify("the AI use recorded before is still counted", (status_code,
        "5800" in json.dumps(usage_payload) or "5000" in json.dumps(usage_payload)), (200, True))
    status_code, _ = call_api(f'/api/jobs/{JOB_ID}/clips/clip01/render',
        {"title": "A big play, made again"})
    # An old clip renders again with the new code.
    verify("an old clip can be made again", status_code, 200)
    finished_clip = None
    for _ in range(180):
        time.sleep(1)
        status_code, job_payload = call_api(f'/api/jobs/{JOB_ID}')
        clip_payload = next((c for c in (job_payload or {}).get("clips",
            []) if c.get("id") == "clip01"), {}) if isinstance(job_payload, dict) else {}
        if clip_payload.get("status") in ("done", "error"):
            finished_clip = clip_payload
            break
    verify("...and comes out done", ((finished_clip or {}).get("status"), (finished_clip or
        {}).get("error")), ("done", None))
    verify("...as a new version, with the change", ((finished_clip or {}).get("version", 0) >= 2,
        (finished_clip or {}).get("title")), (True, "A big play, made again"))
    clip_path = job_dir / "clips" / str((finished_clip or {}).get("file") or "clip01.mp4")
    probe_output = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height", "-of", "csv=p=0", str(clip_path)],
        capture_output=True, text=True).stdout.strip()
    verify("...a real vertical video", probe_output, lambda v: bool(v) and
        int(v.split(",")[1]) > int(v.split(",")[0]))
finally:
    server_proc.terminate()
    try:
        server_proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        server_proc.kill()
    log_file.close()
files_after = {str(path_item.relative_to(data_dir)) for path_item in data_dir.rglob(
    "*") if path_item.is_file()}
missing_files = sorted(set(files_before) - files_after)

# Afterwards: no file or database row lost, settings untouched.
verify("no file of theirs was deleted (the whole video, clips, settings, accounts, posts, logs)",
    missing_files, [])
db_conn = sqlite3.connect(str(data_dir / "clipvault-studio.db"))
row_counts = {table_name: db_conn.execute(f'SELECT COUNT(*) FROM {table_name}').fetchone(
    )[0] for table_name in ("users", "email_ok", "usage", "notices", "feedback")}
table_names = {r[0] for r in db_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
db_conn.close()
verify("no database row was lost", row_counts, lambda c: c["users"] == 1 and c["email_ok"] == 1 and
    (c["usage"] >= 1) and (c["notices"] >= 1) and (c["feedback"] == 1))
verify("the old tables are all still there, and new ones were added beside them", (sorted({"users",
    "sessions", "usage", "email_ok", "email_tokens", "feedback", "notices",
    "admin_log"} - table_names), len(table_names) >= 8), ([], True))
verify("the AI settings file is unchanged",
    json.loads((data_dir / "ai.json").read_text(encoding="utf-8"))["key"],
    "sk-old-test-key-1234567890")
verify("the connected account is unchanged",
    json.loads((user_dir / "accounts" / "accounts.json").read_text(
    encoding="utf-8"))[0]["refresh_token"], "old-refresh-token")
verify("the whole video is kept (nothing is tidied away unless switched on)", source_file.is_file())
if problems:
    print(log_path.read_text(encoding="utf-8", errors="replace")[-2500:])
print("ALL PASSED" if not problems else f'{len(problems)} FAILED')
import shutil
shutil.rmtree(scratch_root, ignore_errors=True)
sys.exit(1 if problems else 0)
