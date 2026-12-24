"""A live recording must survive the app being replaced underneath it.

Three processes take part: the recorder service (which owns ffmpeg and stays
up), a first app process that starts recording and is then killed, and a
second app process that has to adopt the same recording. The fake stream is
a tone whose pitch rises with time, so every transcribed piece says which
second it came from and any gap or repeat across the restart shows up.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
APP_MODE = sys.argv[1:2] == ["app"]
if not APP_MODE:
    os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-restart-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_RECORDER="1", CLIPVAULT_STUDIO_VERIFY_EMAIL="0",
    PYTHONIOENCODING="utf-8")
sys.path.insert(0, ".")
from pathlib import Path
from studio import capture, config
STREAM_FILE = config.DATA_DIR / "stream.ts"
CHANNEL_URL = "https://kick.com/teststream"

def wait_until(fn, secs, every=0.3):
    deadline = time.time() + secs
    while time.time() < deadline:
        if fn():
            return True
        time.sleep(every)
    return False

def run_app_phase(phase: str):
    import threading
    import numpy as np
    from studio import alerts, auth, brain, creators, ctx, db, jobs, live, transcribe
    db.init()

    def hear_tone(audio, on_progress=None, lang=None):
        a = np.asarray(audio)
        duration = len(a) / 16000
        if duration < 0.3:
            return []
        negative = a < 0
        pitch_hz = int(np.count_nonzero(negative[1:] != negative[:-1])) / (2 * duration)
        return [{"w": f'{(pitch_hz - 300) / 10:.2f}', "s": 0.0, "e": round(duration, 2)}]
    saved_start = capture.start

    def start_stream_file(jid, cmd, cwd):
        cmd = [cmd_item for cmd_item in cmd]
        for option_name in ("-reconnect", "-reconnect_streamed", "-reconnect_delay_max"):
            i = cmd.index(option_name)
            del cmd[i:i + 2]
        return saved_start(jid, cmd[:3] + ["-re"] + cmd[3:], cwd)
    transcribe.transcribe = hear_tone
    transcribe.model_ready = lambda: True
    capture.start = start_stream_file
    live.resolve = lambda url, height=720: {"urls": [str(STREAM_FILE)], "title": "Test stream",
        "uploader": "Tester"}
    live.Session._ai_check = lambda self, window=None, why=None: None
    brain.describe = lambda text, title="", uploader="": {"score": 0, "category": "other",
        "hook": "A CLIP", "title": "A clip", "description": "", "hashtags": [],
        "highlight_words": [], "reason": "By hand."}
    alerts.notify = lambda *a, **k: None

    def finish_clip(job, clip, words):
        clip.update(status="done")
        jobs.save(job)
    jobs.render_one = finish_clip
    read_state = lambda jid: capture._read(capture.folder() / f'{jid}.state.json')
    report = {}
    try:
        if phase == "1":
            owner, _ = auth._create("live@example.com", "live", password_hash="x")
            with ctx.as_user(owner.id):
                c = creators.create({"name": "Tester", "channel": CHANNEL_URL})
                job = live.start_session(c, CHANNEL_URL)
            s = live.SESSIONS[job["id"]]
            report["recording"] = wait_until(lambda: s.samples >= 16 * 16000 and len(s.words) >= 2,
                60)
            s.clip_last(8)
            read_job = lambda: json.loads((Path(job["dir"]) / "job.json").read_text(
                encoding="utf-8"))
            report["clip_queued"] = wait_until(lambda: any((k.get(
                "status") == "queued" for k in read_job().get("clips", []))), 30)
            time.sleep(2.5)
            capture_id = job["id"]
            report.update(jid=job["id"], fid=capture_id, cap=type(s.cap).__name__,
                samples=s.samples, t_done=s.t_done, words=len(s.words),
                pid=read_state(capture_id).get("pid"),
                running=read_state(capture_id).get("running"))
        else:
            phase1_data = json.loads((config.DATA_DIR / "phase1.json").read_text(encoding="utf-8"))
            jid, capture_id = (phase1_data["jid"], phase1_data["fid"])
            jobs.load_all()
            threading.Thread(target=jobs._live_worker, daemon=True).start()
            live.start()
            s = live.SESSIONS.get(jid)
            report["attached"] = bool(s)
            report["jobs"] = len(jobs.all_jobs())
            if s:
                job = s.job
                report["picked_up_at"] = s.pending_base / 16000
                report["carried_on"] = wait_until(lambda: s.t_done >= phase1_data["t_done"] + 14,
                    60)
                report["clip_done"] = wait_until(lambda: all((k.get(
                    "status") == "done" for k in job["clips"])), 60)
                audio = sorted(s.buf.glob("p*_a*.pcm"))
                report.update(stage=job.get("stage"), status=job.get("status"), words=[[w["w"],
                    w["s"], w["e"]] for w in s.words], t_done=s.t_done,
                    pid=read_state(capture_id).get("pid"),
                    running=read_state(capture_id).get("running"), clips=[[k["id"], k.get("status"),
                    bool(k.get("src") and Path(k["src"]).is_file())] for k in job["clips"]],
                    audio_files=len(audio),
                    audio_bytes=sum((audio_file.stat().st_size for audio_file in audio)),
                    video_pieces=len(list(s.buf.glob("p*_*.ts"))), loudness=len(s.db),
                    seconds=s.samples / 16000)
                s.stop()
                report["finished"] = wait_until(lambda: s.finished, 40)
                report["stopped"] = wait_until(lambda: capture.running(capture_id) is None, 20)
                recorder_files = lambda: sorted((audio_file.name for audio_file in capture.folder(
                    ).glob(f'{capture_id}*')))
                wait_until(lambda: not recorder_files(), 8)
                wait_until(lambda: not s.buf.exists() or not any(s.buf.glob("*")), 15)
                time.sleep(2.5)
                report.update(end_status=job.get("status"), end_stage=job.get("stage"),
                    buffer_left=len(list(s.buf.glob("*"))) if s.buf.exists() else 0,
                    recorder_left=recorder_files())
    except Exception as e:
        import traceback
        report["error"] = f'{e}\n{traceback.format_exc()[-1500:]}'
    capture._write(config.DATA_DIR / f'phase{phase}.json', report)
    if phase == "1":
        time.sleep(600)


if APP_MODE:
    run_app_phase(sys.argv[2])
    sys.exit(0)
problems = []

def verify(label, actual, expected=True):
    matched = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if matched else "FAIL ") + label + ("" if matched else f"   got {actual!r}"))
    if not matched:
        problems.append(label)


subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10", "-f",
    "lavfi", "-i", "aevalsrc=0.5*sin(2*PI*(300*t+5*t*t)):s=44100", "-t", "170", "-c:v", "libx264",
    "-preset", "ultrafast", "-g", "10", "-c:a", "aac", str(STREAM_FILE)], check=True)
child_env = {**os.environ}
child_procs = []
recorder_proc = subprocess.Popen([sys.executable, "-m", "studio.recorder"], env=child_env,
    stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
try:
    # Bring the recorder up, then start the first life of the app.
    verify("the recorder is up", wait_until(capture.recorder_up, 20))
    first_app = subprocess.Popen([sys.executable, __file__, "app", "1"], env=child_env)
    child_procs.append(first_app)
    phase1_file = config.DATA_DIR / "phase1.json"
    wait_until(phase1_file.exists, 120)
    a = capture._read(phase1_file)
    if a.get("error"):
        print(a["error"])
    jid, capture_id = (a.get("jid", ""), a.get("fid", ""))
    verify("app 1: the recording runs in the recorder, not in the app", (a.get("cap"),
        a.get("running")), ("Remote", True))
    verify("app 1: it recorded and transcribed", (a.get("recording"), (a.get("words") or 0) >= 2),
        (True, True))
    verify("app 1: a clip is waiting to be made", a.get("clip_queued"))
    first_app.kill()
    first_app.wait()
    buffer_dir = next(config.DATA_DIR.glob(f'users/*/creators/*/live/{jid}/buffer'),
        None) or Path("missing")
    audio_bytes = lambda: sum((audio_file.stat().st_size for audio_file in buffer_dir.glob(
        "p*_a*.pcm")))
    bytes_before = audio_bytes()
    time.sleep(4)
    recorder_state = capture._read(capture.folder() / f'{capture_id}.state.json')
    # Kill the app mid-recording: ffmpeg and the audio must carry on.
    verify("with the app gone, the same ffmpeg is still recording", (recorder_state.get("running"),
        recorder_state.get("pid"), time.time() - recorder_state.get("beat", 0) < 10), (True,
        a.get("pid"), True))
    verify("...and sound is still coming in", audio_bytes() > bytes_before + 2 * 32000, True)
    second_app = subprocess.Popen([sys.executable, __file__, "app", "2"], env=child_env)
    child_procs.append(second_app)
    phase2_file = config.DATA_DIR / "phase2.json"
    wait_until(phase2_file.exists, 200)
    phase2 = capture._read(phase2_file)
    if phase2.get("error"):
        print(phase2["error"])
    # The second life adopts the same recording and transcript.
    verify("app 2: it picked the recording up, as the same recording", (phase2.get("attached"),
        phase2.get("jobs"), phase2.get("stage")), (True, 1, "Recording"))
    verify("app 2: the same ffmpeg, never restarted", (phase2.get("pid"), phase2.get("running")),
        (a.get("pid"), True))
    verify("app 2: it started from where the transcript had got to", phase2.get("picked_up_at"),
        lambda t: t is not None and abs(t - a["t_done"]) < 8)
    verify("app 2: the transcript carried on", phase2.get("carried_on"))
    words = phase2.get("words") or []
    verify("the words from before the restart are still there", len(words) > (a.get("words") or
        0) >= 2)
    join_gaps = [round(words[i + 1][1] - words[i][2], 2) for i in range(len(words) - 1)]
    verify("no gap and no repeat in the transcript: each piece starts where the last ended",
        [j for j in join_gaps if abs(j) > 0.02], [])
    offsets = [round(float(w) - (s + e) / 2, 2) for w, s, e in words]
    verify("every piece of sound is from the moment the clock says, before and after the restart",
        [offset for offset in offsets if abs(offset) > 0.5], [])
    verify("the transcript reaches well past the restart", phase2.get("t_done",
        0) >= a.get("t_done", 0) + 14)
    # Queued work, buffer tidying and a clean Stop on the adopted session.
    verify("the clip that was waiting got its footage and was made", phase2.get("clips"),
        lambda c: bool(c) and all((k[1] == "done" and k[2] for k in c)))
    verify("transcribed sound is deleted as it goes", (phase2.get("audio_files"),
        phase2.get("seconds", 0) > 30), lambda v: v[0] is not None and v[0] <= 5 and v[1])
    verify("loudness is still one value a second", (phase2.get("loudness"), phase2.get("seconds")),
        lambda v: v[0] is not None and abs(v[0] - v[1]) < 2)
    verify("Stop works on a picked-up recording", (phase2.get("finished"), phase2.get("stopped"),
        phase2.get("end_status"), phase2.get("end_stage")), (True, True, "done", "Stopped by you"))
    verify("nothing is left behind: the buffer and the recorder's files are gone",
        (phase2.get("buffer_left"), phase2.get("recorder_left")), (0, []))
finally:
    for proc in child_procs:
        if proc.poll() is None:
            proc.kill()
    for audio_file in capture.folder().glob("*.json"):
        if not audio_file.name.endswith(".state.json"):
            audio_file.unlink(missing_ok=True)
    time.sleep(3)
    recorder_proc.terminate()
    try:
        recorder_proc.wait(15)
    except subprocess.TimeoutExpired:
        recorder_proc.kill()
print("ALL PASSED" if not problems else f'{len(problems)} FAILED')
sys.exit(1 if problems else 0)
