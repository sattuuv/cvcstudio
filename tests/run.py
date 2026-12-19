"""Run the test suite against a throwaway copy of the app.

    python tests/run.py

Starts ClipVault Studio on a spare port with an empty, temporary data folder, runs the tests against it, then stops it and
deletes the folder. Your real data and your running server are never touched. No AI key is needed: the tests cover accounts, permissions, limits and the queue, not clip quality."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("CLIPVAULT_STUDIO_TEST_PORT", "8799"))
BASE = f"http://127.0.0.1:{PORT}"


def main() -> int:
    data = Path(tempfile.mkdtemp(prefix="clipvault-studio-test-"))
    env = {**os.environ, "CLIPVAULT_STUDIO_DATA": str(data), "CLIPVAULT_STUDIO_PORT": str(PORT), "CLIPVAULT_STUDIO_PUBLIC_URL": BASE,
           "CLIPVAULT_STUDIO_HOST": "127.0.0.1", "CLIPVAULT_STUDIO_AUTO_RELOAD": "0", "DATABASE_URL": "",
           "CLIPVAULT_STUDIO_ACCOUNTS": "1", "CLIPVAULT_STUDIO_FETCH_MODEL": "0", "CLIPVAULT_STUDIO_UPDATE_CHECK": "0",                   # these tests are about people signing in; tests/test_local.py covers the default
           # nothing outside this machine is contacted: no AI, no email, no Google sign-in
           "CLIPVAULT_STUDIO_SMTP_HOST": "", "CLIPVAULT_STUDIO_VERIFY_EMAIL": "1",   # the tests cover the confirm-your-email rule
           "GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": "", "GOOGLE_CLIENT_FILE": "", "PYTHONUNBUFFERED": "1",
           "CLIPVAULT_STUDIO_AI_KEY": "", "CLIPVAULT_STUDIO_AI_KEY_FILE": "", "CLIPVAULT_STUDIO_AI_MODELS": "",
           "CLIPVAULT_STUDIO_UPLOAD_PART_MB": "5", "CLIPVAULT_STUDIO_MAX_UPLOAD_MB": "64"}
    log = data / "server.log"
    failed = []
    with log.open("w", encoding="utf-8") as out:
        # a stand-in AI: videos are only accepted with one set up, and nothing listens at this address
        stand_in = {"CLIPVAULT_STUDIO_AI_PROVIDER": "ollama", "CLIPVAULT_STUDIO_AI_MODELS": "test-model", "CLIPVAULT_STUDIO_AI_BASE_URL": "http://127.0.0.1:9/v1"}
        server = subprocess.Popen([sys.executable, "-m", "studio.server"], cwd=ROOT, env={**env, **stand_in}, stdout=out, stderr=subprocess.STDOUT)
    try:
        for _ in range(90):
            try:
                urllib.request.urlopen(BASE + "/healthz", timeout=2)
                break
            except Exception:  # noqa: BLE001
                if server.poll() is not None:
                    print(log.read_text(encoding="utf-8", errors="replace")[-2000:])
                    return 1
                time.sleep(1)
        else:
            print("The test server did not start.")
            return 1
        runs = [("permissions", ["tests/test_permissions.py", BASE, str(ROOT), sys.executable]),
                ("abuse and limits", ["tests/test_abuse.py", BASE, str(ROOT)]),
                ("queue under load", ["tests/test_load_queue.py", str(ROOT)]),
                ("a day-long video in little memory", ["tests/test_longvideo.py"]),
                ("deleting and bulk actions", ["tests/test_delete.py"]),
                ("saving a video when Windows says busy", ["tests/test_jobsave.py"]),
                ("your own big text on the clips", ["tests/test_bigtext.py"]),
                ("hashtags made without an AI", ["tests/test_hashtags.py"]),
                ("big uploads in pieces", ["tests/test_upload_parts.py", BASE]),
                ("AI services", ["tests/test_ai.py"]),
                ("no sign-in, and the AI key from the dashboard", ["tests/test_local.py"]),
                ("Hindi and Urdu captions in Roman letters", ["tests/test_roman.py"]),
                ("turning captions off and back on", ["tests/test_captions.py"]),
                ("ASS subtitle rendering", ["tests/test_render.py"]),
                ("connecting YouTube, Instagram and TikTok", ["tests/test_connect.py"]),
                ("the new-version notice", ["tests/test_updates.py"]),
                ("no limits by default", ["tests/test_limits.py"]),
                ("captions never overlap, stuck clips, sentence endings", ["tests/test_stuck.py"]),
                ("ad breaks and frozen screens", ["tests/test_static.py"]),
                ("answers that are not quite right", ["tests/test_answer.py"]),
                ("waiting out AI rate limits", ["tests/test_retry.py"]),
                ("knowing which game a stream is", ["tests/test_games.py"]),
                ("finding the facecam in a gaming stream", ["tests/test_facecam.py"]),
                ("a small facecam in a busy game, wherever it is", ["tests/test_facecam_positions.py"]),
                ("recording time: the buffer knows where each piece sits", ["tests/test_live_times.py"]),
                ("fresh installs: ffmpeg, the speech model, AI errors", ["tests/test_tools.py"]),
                ("the storage folder: full drive, open, move", ["tests/test_storage.py"]),
                ("security: visitor address, email addresses, Google sign-in, prompts", ["tests/test_hardening.py"]),
                ("long logs, the machine monitor, failed recordings, admin day totals", ["tests/test_robustness.py"]),
                ("speech models for other languages: Arabic, downloads, the second machine", ["tests/test_speech.py"]),
                ("post text: write again with AI, edit, post without re-making", ["tests/test_post_text.py"]),
                ("live recording stops and empty stream URLs", ["tests/test_live.py"]),
                ("deleting keeps what was not asked for; a stopped stream is skipped", ["tests/test_keep_on_delete.py"]),
                ("content schedule: by day, moved, posted now, owner only", ["tests/test_schedule.py"]),
                ("a campaign posts its clips by itself: score, gap, daily limit", ["tests/test_campaign_autopost.py"]),
                ("templates: ready-made and own, picked per video or streamer, old looks kept", ["tests/test_templates.py"]),
                ("podcast split screen: two people stacked, one full, switching with the camera", ["tests/test_split.py"]),
                ("Twitch ads are left out of recordings", ["tests/test_adskip.py"]),
                ("a YouTube post is posted once YouTube has processed it", ["tests/test_youtube_processing.py"]),
                ("caption language: picked per video or streamer, translated line by line in sync", ["tests/test_caption_lang.py"]),
                ("a style without captions or heading: never asked of the AI", ["tests/test_style_parts.py"]),
                ("YouTube limits wait instead of failing; videos gone from YouTube stop showing as posted", ["tests/test_yt_limits.py"]),
                ("video quality follows the style", ["tests/test_quality.py"]),
                ("the streamer's cam found by the AI on real frames, checked", ["tests/test_facecam_ai.py"]),
                ("admin account list, any size", ["tests/test_admin_users.py"]),
                ("feedback: seen on view, removable", ["tests/test_feedback.py"]),
                ("channel links and auto-record back-off", ["tests/test_channel_links.py"]),
                ("live always gives a clip, hand clips always titled", ["tests/test_live_floor.py"]),
                ("live now: find a streamer, clip 24/7", ["tests/test_discover.py"]),
                ("rising now: your streamers' fastest-growing new videos", ["tests/test_rising.py"]),
                ("clip anyway when nothing was found", ["tests/test_clip_anyway.py"]),
                ("yt-dlp errors in plain words", ["tests/test_friendly_errors.py"]),
                ("live clips keep their footage while waiting", ["tests/test_live_buffer.py"]),
                ("buffered quality review of live recordings", ["tests/test_live_review.py"]),
                ("the recorder service runs ffmpeg apart from the app", ["tests/test_recorder.py"]),
                ("a live recording carries on through an app restart", ["tests/test_recorder_restart.py"]),
                ("live recording without the recorder: drop, reconnect, end", ["tests/test_recorder_local.py"]),
                ("a restart carries the same recording on: clock, transcript, clips", ["tests/test_recorder_resume.py"]),
                ("campaign logo, tags and sentence titles", ["tests/test_campaign.py"]),
                ("campaigns to earn from, read from Content Rewards", ["tests/test_campaigns.py"]),
                ("each campaign's own result rules", ["tests/test_campaign_rules.py"]),
                ("YouTube keeps working when it refuses this server", ["tests/test_youtube_routes.py"]),
                ("cancelling a video while it is being made", ["tests/test_cancel.py"]),
                ("the speech machine starts fresh when its memory fills", ["tests/test_asr_worker.py"]),
                ("the AI hears each decided clip (Gemini only); chat speed on Kick too", ["tests/test_listen.py"]),
                ("live recording gets past the opening ad, and says when it is stuck", ["tests/test_live_recovery.py"]),
                ("updating from an older ClipVault Studio: everything is still there", ["tests/test_upgrade.py"]),
                ("the app icon and the updated message", ["tests/test_app_icon.py"]),
                ("no working AI key, no clipping", ["tests/test_need_key.py"]),
                ("models on this machine that think first; downloads retry a locked file", ["tests/test_local_models.py"]),
                ("clip timestamps stay in order before ffmpeg runs", ["tests/test_clip_timestamps.py"]),
                ("one clip out of a long HLS video (Twitch)", ["tests/test_hls_section.py"]),
                ("a clip starts where it was cut, not on a repeated frame", ["tests/test_clip_start.py"]),
                ("posting to X, LinkedIn and Threads with your own apps", ["tests/test_networks.py"]),
                ("a clip's stretch that came back as a scrap is never cut into a clip", ["tests/test_piece_check.py"]),
                ("Auto brand kit: the AI picks one ready-made look for a whole video", ["tests/test_autostyle.py"]),
                ("TikTok: drafts, or a post with the person's own choices", ["tests/test_tiktok_choices.py"]),
                ("a YouTube live stream that is refused is recorded from the streamer's Twitch or Kick", ["tests/test_live_elsewhere.py"]),
                ("a re-trim inside the seconds drawn around a clip is only a cut", ["tests/test_quick_trim.py"]),
                ("headings that move and tilt, and every ready-made brand kit draws", ["tests/test_heading_moves.py"]),
                ("Tell AI: a note on a video or a live recording steers which moments are clipped", ["tests/test_tell_ai.py"]),
                ("The live timeline: a part marked by hand is clipped; Pause AI", ["tests/test_live_timeline.py"]),
                ("Clip it yourself: a part of a finished video marked by hand becomes a clip", ["tests/test_clip_by_hand.py"]),
                ("the Studio: music, cuts, text and captions drawn onto a made clip", ["tests/test_studio.py"]),
                ("Full videos deleted after a set time, keeping each clip's stretch", ["tests/test_keep_videos.py"]),
                ("Clips ready sooner: drawn in pieces on idle processors, the same as in one go", ["tests/test_pieces.py"])]
        for name, args in runs:
            print(f"\n=== {name} ===", flush=True)
            r = subprocess.run([sys.executable, *args], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
            lines = (r.stdout + r.stderr).splitlines()
            passed = sum(1 for x in lines if x.startswith("PASS"))
            for x in lines:
                if not x.startswith("PASS") and x.strip():
                    print("  " + x)
            print(f"  {passed} checks passed")
            if r.returncode != 0 or any(x.startswith("FAIL") for x in lines):
                failed.append(name)
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
        shutil.rmtree(data, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failed) if failed else "\nAll tests passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
