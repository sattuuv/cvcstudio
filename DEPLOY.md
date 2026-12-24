# Running ClipVault Studio on a server

One Linux server, three containers: the app, PostgreSQL, and Caddy terminating HTTPS.
This guide assumes Docker is already installed and you can edit a text file on the server.

## Before you start

- **Size the box for CPU work.** Clipping is processor-bound. One person is fine on a small
  server; several active users want **8+ CPU cores, 16 GB RAM and 200+ GB of disk**.
  Transcription runs at roughly ten times real time per video on four cores.
- **A domain** with an `A` record pointing at the server, if you want public HTTPS.
- **An AI key** (or a local Ollama model — see the Docker note below). Optional extras: a Google
  "Web application" OAuth client for sign-in/YouTube, and any SMTP service for email.

## Bring it up

1. Get the code onto the server: `git clone https://github.com/sattuuv/cvcstudio.git`
2. `cp .env.example .env`, then fill in the AI lines, `CLIPVAULT_STUDIO_DOMAIN`,
   `POSTGRES_PASSWORD`, and `COMPOSE_PROFILES=own-https` when this server exists only for
   Studio. Key files, if you use them, live in `./secrets/` — never commit `.env` or `secrets/`.
3. `docker compose up -d --build`. The first start downloads the speech model (about 480 MB)
   and creates the tables, so the first minutes are not representative.
4. Open `https://your-domain` and sign up. Docker turns accounts on
   (`CLIPVAULT_STUDIO_ACCOUNTS=1`), so everyone signs in; every new account starts as a normal
   user.
5. Promote yourself from the server shell:
   `docker compose exec app python -m studio.admin grant you@example.com`
   The admin page is then at `https://your-domain/admin`. It answers "not found" to everyone
   else, and no web request can grant admin — only that command can.
6. Sign in as admin, open **Settings → AI**, and save your key there (or keep it in `.env`).

**Using Ollama on the host?** From inside the container, `localhost` means the container, not
your server. Point Studio at the host address (for example `host.docker.internal`) and make
sure Ollama accepts connections from the container network. This is the single most common
"works on my machine, dead in Docker" report for self-hosted clippers.

## Connect posting accounts

Each person connects their own accounts in **Settings → Connected apps**: Connect, sign in on
the platform's own page, done. The server needs one developer app per platform; an admin can
register it from that same panel (**Set up** shows the steps and the exact redirect address to
paste, with a Copy button) or through `.env`.

- **YouTube** — Google Cloud OAuth client (Web application) with YouTube Data API v3 enabled.
  Until Google verifies the app, users see a warning screen and uploads stay private; public
  posting needs Google's API audit.
- **Instagram** — Meta for Developers Business app with Instagram login. Creator/Business
  accounts only. Until Meta reviews the app, only tester accounts can connect. Instagram pulls
  each clip from a one-hour signed link, so the site must be reachable over public HTTPS.
- **TikTok** — Login Kit plus Content Posting API (Direct Post), scopes `user.info.basic` and
  `video.publish`. Until TikTok audits the app, posts land as private; Studio does that itself
  and labels the account so nobody is surprised.

Instagram and TikTok refuse non-HTTPS redirect addresses, so finish the domain/HTTPS step first.

## Google sign-in

One Web-application OAuth client covers both sign-in and YouTube. Register both redirect URIs:

- `https://your-domain/auth/google/callback`
- `https://your-domain/oauth/youtube/callback`

## Email

Password resets and address confirmation need SMTP: set the `CLIPVAULT_STUDIO_SMTP_*` lines and
`CLIPVAULT_STUDIO_MAIL_FROM`. On a public site also set `CLIPVAULT_STUDIO_VERIFY_EMAIL=1` so
people prove the address before clipping. No SMTP on an HTTPS site means no reset emails — plan
for that before locking yourself out.

## Running it day to day

- **Back up both volumes**: `pgdata` (accounts, AI usage) and `data` (videos, clips).
  `docker compose exec db pg_dump -U clipvault-studio clipvault-studio > backup.sql` dumps the
  database; copy the `data` volume alongside it. A backup you have never restored is a hope,
  not a backup — test one restore.
- **Capacity knobs**: `CLIPVAULT_STUDIO_JOB_WORKERS` (videos processed at once) and
  `CLIPVAULT_STUDIO_MAX_LIVE` (live streams recorded at once). Raise only as far as CPU allows;
  over-subscribing makes every job slower, not more jobs finish.
- **One app copy only.** Jobs and live recordings run inside the app process. Never start a
  second copy against the same data.
- **YouTube refusing the server.** Data-centre addresses sometimes get "confirm you're not a
  bot". Links then fail on the server while working at home — that is the address, not your
  install. Studio pauses YouTube links for a few minutes and says so; uploads and Twitch/Kick
  keep working.
- **Updates**: `git pull && docker compose up -d --build`. Restarts pause in-progress videos
  (they resume) and live recordings (clips already found finish from the saved stream).
- **Open sign-up spends your key.** Anyone who can reach the site can register and use your AI
  key. On a public address keep the `.env` limits sensible, or put the site behind your own
  access control.

## Sharing a server with other sites

Leave `COMPOSE_PROFILES=own-https` out of `.env`. Studio then listens on `127.0.0.1:8765` only,
and your existing web server forwards the domain: `deploy/nginx-clipvault-studio.conf` for
nginx, `deploy/docker-compose.traefik.yml` for Traefik.

## Behind Cloudflare

With the record proxied (orange cloud):

- Set `CLIPVAULT_STUDIO_CLIENT_IP_HEADER=CF-Connecting-IP` so rate limits see visitors, not
  Cloudflare. The header is trusted only from Cloudflare's own address ranges.
- `/brand/` and `/assets/` are cached by Cloudflare automatically; signed-in pages, clips and
  the API send `private`/`no-store` and are never cached.
- Use SSL/TLS **Full (strict)** with a Cloudflare origin certificate in `secrets/` and
  `CLIPVAULT_STUDIO_CADDYFILE=Caddyfile.origin`.
- Standard Cloudflare plans refuse requests over 100 MB; Studio uploads big files in pieces
  (`CLIPVAULT_STUDIO_UPLOAD_PART_MB`, 40 by default), so large files still get through.

## Faster speech-to-text on a GPU box

Optional: `deploy/gpu/docker-compose.yml` runs transcription on a second machine with an NVIDIA
card. Point the main server at it with `CLIPVAULT_STUDIO_ASR_URL` and
`CLIPVAULT_STUDIO_ASR_TOKEN`, keep its port closed to the internet, and know the fallback: if
the GPU box is unreachable, the main server transcribes on its own CPU.

> Upgrading from the original project: old `PEAKCUT_*` variables are still read as a fallback,
> so an existing `.env` keeps working. New setups should use `CLIPVAULT_STUDIO_*`.
