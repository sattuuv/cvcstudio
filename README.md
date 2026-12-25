# ClipVault Studio

Long video in, captioned vertical clips out — on hardware you control, with an AI key you chose.
ClipVault Studio is free and open source. There are no credits to buy, no watermark on exports,
and no deadline after which your clips stop being downloadable: the files sit in your own data
folder until you delete them.

Give it a YouTube, Twitch or Kick link, or upload a file. It transcribes the speech on your
machine, asks your AI service which stretches would hold a stranger's attention, cuts those
moments to 9:16, burns in word-by-word captions and a hook line, and can queue the results to
accounts you connect. Point it at a live channel and it records a rolling buffer instead, so
highlights can be clipped while the stream is still running.

## What you get

- **English, Arabic and Hindi speech.** English is built in; add Arabic or Hindi in
  Settings → Speech models (one download each), then pick the spoken language per video or
  per creator. Hindi captions are written in Roman letters (Hinglish), timed word by word.
  The Hindi model is AI4Bharat's IndicConformer (MIT licence), running on your own machine.
- **Clips from recordings.** Link or upload; every suggestion comes back as a rendered clip you
  can trim, restyle and re-caption before anything is posted. Nothing publishes itself unless
  you turn auto-posting on for a creator.
- **Ready to submit, not just rendered.** Each clip shows why the AI picked it. A campaign clip
  is checked against its brief before posting (missing hashtags, length, captions off, posting
  the same clip twice). Downloading clips as a zip gives an export pack: the video, its
  captions as an `.srt` file, its post text as `.txt`, and a `manifest.csv` for the bundle.
- **Tighten, review first.** A clip's window can find its long pauses and filler words
  ("um", "uh", "matlab" — your list, your minimum pause). Every proposed cut is listed with
  its time and what it saves; tick the ones you want and a tightened copy is made beside the
  original, captions in sync. Nothing is ever cut without your tick, and the original stays.
- **Clips from live streams.** Loudness, chat activity and the running transcript decide when to
  look closer. See [GAMING.md](GAMING.md) for how game streams are handled.
- **A workspace per creator.** Each creator carries their own channels, clip settings, posting
  rules and activity log, so a podcast and a game streamer never share settings by accident.
- **Posting with your own apps.** YouTube, Instagram, TikTok, X, LinkedIn and Threads connect
  through developer apps registered to you, with spacing between posts and daily caps you set.
- **Sign-in only where it belongs.** On your own computer the dashboard opens directly. On a
  shared server, `CLIPVAULT_STUDIO_ACCOUNTS=1` turns on email/Google accounts and an admin page.
- **Your AI, your bill.** Gemini, OpenAI, Grok, Groq, OpenRouter, Claude, a local Ollama model,
  or any service speaking the OpenAI chat format. Without a working key no clips are made —
  that is deliberate, and the dashboard says so instead of failing quietly. You pay the provider
  directly; this project adds no markup and sees no cut.

## What it actually costs to run

Open source means the code is free, not that running it is. Honestly:

| Piece | Cost |
|---|---|
| This software | ₹0 / $0, MIT licence |
| Speech-to-text | ₹0 — runs locally on CPU; the English model (~480 MB) downloads once on first start, Arabic (~107 MB) and Hindi (~198 MB) only when you add them in Settings → Speech models |
| Clip picking | Whatever your AI provider charges for transcript text, or ₹0 with a local Ollama model |
| The machine | Your own computer, or a small Linux server for one person; several users want 8+ cores, 16 GB RAM, 200+ GB disk |
| Your time | Installing and updating are yours. The troubleshooting list below covers the usual traps |

Only transcript text (and, for facecam detection, one small frame) goes to the AI service.
Video and audio never leave the machine except to platforms you post to.

## Quick start on your own machine

You need Python 3.10 or newer and a full `ffmpeg` build:

- Windows: `winget install Gyan.FFmpeg` (the full build, not the Essentials one)
- Mac: `brew install ffmpeg`
- Linux: `sudo apt install ffmpeg`

```bash
git clone https://github.com/sattuuv/cvcstudio.git
cd cvcstudio
pip install -r requirements.txt
python -m studio.server
```

Open http://127.0.0.1:8765 — no sign-in locally. The first start fetches the speech model by
itself (about 480 MB, once), so give it a few minutes before judging the speed. Then open the
**AI** page, pick a service, paste a key and press **Save and test**; or put the key in `.env`
(see [`.env.example`](.env.example)).

**First-clip checklist:** use a short video you have rights to, with clear speech. If the clip
list comes back empty, the usual causes are no AI key saved, a video with almost no talking, or
the speech model still downloading — the job log names which one it was.

## Run it on a server

Three containers on one Linux box: the app, PostgreSQL, and Caddy for HTTPS.

```bash
cp .env.example .env   # AI key, domain, database password
docker compose up -d --build
```

[DEPLOY.md](DEPLOY.md) walks through domains, Google sign-in, email, connecting each platform,
backups and the traps that bite on rented servers.

## Troubleshooting the common traps

- **Windows: speech library fails to load, or "filename or extension is too long".** The folder
  path is too deep. Clone into a short folder such as `C:\clipvault-studio` instead of a Desktop
  or Documents subfolder, and start it from there.
- **Captions missing or renders failing after a clean ffmpeg install.** You probably have a
  reduced ffmpeg build without the caption/encoder pieces. Install the full build named above,
  then reopen the terminal so the new `ffmpeg` is the one on PATH.
- **Ollama works on the host but not from Docker.** Inside the container, `localhost` is the
  container. Point the app at the host (for example `host.docker.internal`) and make sure Ollama
  is listening beyond its own loopback if your setup requires it.
- **YouTube links fail on a server but work at home.** YouTube sometimes refuses downloads from
  data-centre addresses ("confirm you're not a bot"). Studio pauses YouTube links briefly and
  says so; uploads and Twitch/Kick links keep working. This is the server's address, not your
  install.
- **A clip's captions have a wrong name or a mangled mixed-language line.** Automatic captions
  slip exactly there. Read every caption before posting; the editor lets you fix words and line
  breaks, and Hindi/Urdu speech can be shown in Roman letters for captions.
- **Scores are a shortlist, not a promise.** A high score means "worth your look", not "will go
  viral". Paid tools get criticised for scores that don't predict; here you stay the editor.

## Settings

Every setting is an environment variable with the `CLIPVAULT_STUDIO_` prefix, documented in
[`.env.example`](.env.example). Coming from the project this is based on? The old `PEAKCUT_*`
names are still read as a fallback, so an existing `.env` keeps working.

## Roadmap

- Pick a live ClipVault campaign inside Studio and submit finished clips straight to it.
- A hosted version for people who would rather not run a server.

## Licence and credits

MIT — see [LICENSE](LICENSE). ClipVault Studio is based on the open-source
[PeakCut](https://github.com/haziqahmedqasmi/peakcut) project by Haziq Qasmi; see
[NOTICE.md](NOTICE.md). The ClipVault Studio name and logo are not covered by the MIT licence —
see [TRADEMARKS.md](TRADEMARKS.md).
