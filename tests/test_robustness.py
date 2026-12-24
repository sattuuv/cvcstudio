"""Keeping working when things go wrong or grow large: the creator activity
log, the machine monitor on a system it cannot fully measure, a recording
whose ffmpeg cannot start, the admin day totals, and absurd option values.
Runs against the code directly in its own empty data folder."""
import os
import sys
import tempfile
import threading
import time

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-robust-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
import sqlalchemy as sa   # noqa: E402
from studio import admin, auth, creators, ctx, db, jobs, live, load   # noqa: E402

db.init()
failures = []


def check(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail else ""))
    if not condition:
        failures.append(label)


# --- the creator activity log -------------------------------------------
account, _ = auth._create("a@example.com", "A", password_hash="x")
with ctx.as_user(account.id):
    creator = creators.create({"name": "Streamer"})
    check("a creator with no log file reads as empty", creators.read_log("nobody") == [])
    log_path = creators.root(creator["id"]) / "log.jsonl"
    log_path.unlink(missing_ok=True)   # creating a workspace writes a first line; start clean
    for i in range(5):
        creators.log(creator["id"], f"line {i}")
    newest = [entry["msg"] for entry in creators.read_log(creator["id"], 3)]
    check("the newest lines come back first", newest == ["line 4", "line 3", "line 2"], str(newest))
    log_path = creators.root(creator["id"]) / "log.jsonl"
    log_path.write_text(
        "".join(f'{{"t": {i}, "msg": "old {i}", "pad": "{"x" * 90}"}}\n' for i in range(20000)),
        encoding="utf-8")   # about 2 MB
    newest = [entry["msg"] for entry in creators.read_log(creator["id"], 30)]
    check("a big log still gives the last 30 lines, newest first",
          newest == [f"old {i}" for i in range(19999, 19969, -1)], str(newest[:3]))
    creators.log(creator["id"], "after the big one")
    trimmed = (log_path.stat().st_size < 200_000
               and len(log_path.read_text(encoding="utf-8").splitlines()) <= creators.LOG_KEEP_LINES + 1)
    check("a log that passed its limit is cut down to the recent lines", trimmed)
    check("...and the newest line survived the cut",
          creators.read_log(creator["id"], 1)[0]["msg"] == "after the big one")

# --- the machine monitor on this computer --------------------------------
# Processor and memory readings are per-platform. Where they cannot be read,
# free memory falls back to a fixed 99.0 GB and the processor reads 0, so
# busy() never fires and the guard holding videos back is silently off.
# These two checks are what notice that.
try:   # macOS updates these counts lazily, so wait for movement
    busy_before, total_before = busy_after, total_after = load._cpu_times()
    wait_started = time.time()
    while total_after == total_before and time.time() - wait_started < 5:
        time.sleep(0.1)
        busy_after, total_after = load._cpu_times()
    cpu_ok = total_after > total_before and busy_after >= busy_before and 0 <= busy_after <= total_after
    cpu_detail = f"{(busy_before, total_before)} -> {(busy_after, total_after)} after {time.time() - wait_started:.1f}s"
except OSError as error:
    cpu_ok, cpu_detail = False, f"the processor cannot be read here: {error!r}"
check("the monitor reads this computer's processor", cpu_ok, cpu_detail)

try:   # Windows has no sysconf: there only the lower bound and 99.0 fallback are checked
    physical_gb = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGESIZE") / 1e9
except (AttributeError, ValueError, OSError):
    physical_gb = float("inf")
try:
    free_gb = load._ram_free_gb()
    ram_ok = 0.05 < free_gb <= physical_gb and free_gb != 99.0
    ram_detail = f"{free_gb:.2f} GB free of {physical_gb:.0f} GB"
except OSError as error:
    ram_ok, ram_detail = False, f"free memory cannot be read here: {error!r}"
check("the monitor reads this computer's free memory", ram_ok, ram_detail)

# --- the monitor on a system it cannot fully measure ---------------------
def unreadable_cpu():
    raise OSError("no /proc/stat here")


load._cpu_times = unreadable_cpu
load._state.update(disk_free=99.0, at=0.0, ram_free=99.0)
real_sleep = time.sleep
sleep_calls = []


def stop_after_a_few(seconds):
    sleep_calls.append(seconds)
    if len(sleep_calls) > 2:
        raise SystemExit


time.sleep = stop_after_a_few
try:
    load._watch()
except SystemExit:
    pass
time.sleep = real_sleep
check("without a processor reading the monitor keeps running and still measures the drive",
      load._state["disk_free"] != 99.0 and len(sleep_calls) > 2, str(load._state))

# --- a recording whose ffmpeg cannot start -------------------------------
class BrokenSession:
    ended = False
    job = {}

    def _ingest_loop(self):
        raise FileNotFoundError("ffmpeg")


broken = BrokenSession()
live.Session._ingest(broken)
check("a recording that fails to start is marked ended, with the reason",
      broken.ended and "Recording stopped" in broken.job.get("error", ""), str(broken.job))

# --- the admin day totals -------------------------------------------------
def midday(days_ago):
    """Midday of that calendar day, so no row sits near a day's edge."""
    day = time.strftime("%Y-%m-%d", time.localtime(time.time() - days_ago * 86400))
    return day, time.mktime(time.strptime(day, "%Y-%m-%d")) + 12 * 3600


(today, today_at), (yesterday, yesterday_at), (three_days, three_at), (_old, old_at) = (
    midday(0), midday(1), midday(3), midday(40))
with db.engine.begin() as connection:
    for moment, tokens_in, tokens_out in ((today_at, 10, 5), (today_at, 1, 1),
                                          (yesterday_at, 100, 0), (three_at, 7, 3), (old_at, 999, 999)):
        connection.execute(db.usage.insert().values(
            user_id=account.id, t=min(moment, time.time() - 1),
            tokens_in=tokens_in, tokens_out=tokens_out, purpose="x", creator=None, place=""))
daily = {entry["day"]: entry for entry in admin.overview()["daily"]}
check("the day totals add up per day",
      (daily[today]["calls"], daily[today]["tokens"]) == (2, 17)
      and (daily[yesterday]["calls"], daily[yesterday]["tokens"]) == (1, 100)
      and (daily[three_days]["calls"], daily[three_days]["tokens"]) == (1, 10),
      str((daily[today], daily[yesterday], daily[three_days])))
check("a call older than the window is not counted",
      sum(entry["calls"] for entry in daily.values()) == 4,
      str(sum(entry["calls"] for entry in daily.values())))

# --- option values too big to count ---------------------------------------
# 1e999 is valid JSON and parses to float inf; a 400-digit integer is valid
# JSON too. Both used to raise OverflowError inside clean_options /
# request_render, which no endpoint catches, turning the intended 400 into
# a 500 on the upload and link-submit endpoints.
absurd_options = [({"quality": "inf"}, "a quality of inf"),
                  ({"quality": 1e999}, "a quality of 1e999"),
                  ({"max_clips": 10 ** 400}, "a 400-digit clip count"),
                  ({"range_start": 10 ** 400}, "a 400-digit start"),
                  ({"range_end": "NaN"}, "a range end of NaN")]
for options, description in absurd_options:
    try:
        jobs.clean_options(options)
        refused = False
    except ValueError:
        refused = True
    check(f"{description} is refused with ValueError", refused)
try:
    jobs.clean_options({"quality": "abc"})
    check("a bad word is still refused with ValueError", False)
except ValueError:
    check("a bad word is still refused with ValueError", True)
check("a good value still works, and a big one is clamped to the limit",
      jobs.clean_options({"quality": 720}) == {"quality": 720}
      and jobs.clean_options({"quality": 99999}) == {"quality": 2160})
jobs._jobs["overflow-test"] = {"id": "overflow-test",
                               "clips": [{"id": "c1", "start": 0.0, "end": 30.0}]}
for changes, description in [({"start": 1e999}, "a start of 1e999"),
                             ({"end": 10 ** 400}, "an end of 10**400")]:
    try:
        jobs.request_render("overflow-test", "c1", changes)
        refused = False
    except ValueError:
        refused = True
    check(f"re-making a clip with {description} is refused with ValueError", refused)

print("ALL PASSED" if not failures else f"{len(failures)} failed")
sys.exit(1 if failures else 0)
