# ClipVault Studio

Turn long videos and live streams into captioned vertical clips, ready to post. Free and open source:
run it on your own computer or server, with your own AI key.

Paste a YouTube, Twitch or Kick link (or upload a file) and ClipVault Studio finds the moments worth
clipping, cuts them to 9:16, adds word-by-word captions and a hook, and can post them to your
connected accounts. It can also record a creator's live stream and clip the highlights while the
stream is still running.

## What it does

- **Clips from any video.** Transcribes the audio, asks an AI which moments would hold a stranger's
  attention, and renders each one with captions in one of three styles.
- **Live clipping.** Records a stream into a rolling buffer and clips as it happens, using loudness,
  chat activity and the transcript.
- **Workspaces per creator.** Channels, clip settings, posting rules and an activity log for each
  creator you clip.
- **Posting.** Connect YouTube, Instagram, TikTok, X, LinkedIn and Threads with your own developer
  apps, then queue or auto-post finished clips, with spacing and daily caps.
- **No sign-in on your own computer.** It opens straight into the dashboard. On a shared server,
  switch accounts on (`CLIPVAULT_STUDIO_ACCOUNTS=1`) for email or Google sign-in and an admin
  dashboard.
- **Your own AI.** Gemini, OpenAI, Grok, Groq, OpenRouter, Claude, a local model through Ollama, or
  anything that speaks the OpenAI chat format. A working AI key is needed: without one, no clips
  are made. You pay your AI provider directly; ClipVault Studio adds nothing on top.

## Quick start (your own machine)

You need Python 3.10 or newer and `ffmpeg`. On Windows: `winget install Gyan.FFmpeg`. On a Mac:
`brew install ffmpeg`. On Linux: `sudo apt install ffmpeg`.

```bash
git clone https://github.com/sattuuv/clipvault-studio.git
cd clipvault-studio
pip install -r requirements.txt
python -m studio.server
```

The first start downloads the speech model by itself (about 480 MB, once). Then open
http://127.0.0.1:8765 — there is no sign-in on your own computer. Add your AI key on the **AI** page
in the dashboard (choose the service, paste the key, press **Save and test**), or put it in `.env`
(see `.env.example`).

## Run it on a server (Docker)

ClipVault Studio runs as three containers on one Linux server: the app, PostgreSQL, and Caddy for
HTTPS. Clipping is CPU work: plan on **8+ CPU cores, 16 GB RAM and 200+ GB of disk** if several
people will use it; a small server is fine for one person.

```bash
cp .env.example .env   # fill in your AI key, domain and a database password
docker compose up -d --build
```

Full steps, including Google sign-in, email and connecting YouTube/Instagram/TikTok, are in
[DEPLOY.md](DEPLOY.md).

## Settings

All settings are environment variables with the `CLIPVAULT_STUDIO_` prefix, documented in
[`.env.example`](.env.example). If you are upgrading from the original project this is based on, the
old `PEAKCUT_*` names are still read as a fallback, so existing `.env` files keep working.

## Roadmap

- ClipVault campaign integration: pick a live ClipVault campaign inside Studio and submit finished
  clips straight to it.
- A hosted version for people who don't want to run their own server.

## Licence and credits

MIT — see [LICENSE](LICENSE). ClipVault Studio is based on the open-source
[PeakCut](https://github.com/haziqahmedqasmi/peakcut) project by Haziq Qasmi; see
[NOTICE.md](NOTICE.md). The ClipVault Studio name and logo are not covered by the MIT licence —
see [TRADEMARKS.md](TRADEMARKS.md).
