# ClipVault Studio — notes for coding agents

ClipVault Studio turns long videos and livestreams into short clips: an AI
model picks the moments, speech is transcribed on the machine itself, and
ffmpeg renders captioned vertical clips. It is a Python app with a plain
HTML/CSS/JS dashboard — no build step. People run it on their own computer
or on a server they control; there is no hosted account to log into here.

Human-facing setup lives in `README.md` (install and first clip) and
`DEPLOY.md` (servers). This file holds only what an agent would otherwise
guess wrong.

## Commands (exact)

```bash
pip install -r requirements.txt     # Python 3.10+; ffmpeg must also be installed
python -m studio.server             # run; settings come from .env (see .env.example)
python -m studio.fetch_model        # optional: fetch the ~480 MB English speech model early
python tests/run.py                 # full suite: throwaway server, empty data folder, no keys needed
python tests/run.py --list          # list the test sections without running them
python tests/run.py --only roman    # run just the sections matching a word (repeatable)
```

- Run the relevant sections before and after any change under `studio/`,
  and the full suite before calling work done. A section that fails the
  same way before and after your change (missing speech model, missing
  opencv, no network) is an environment limit — say so, do not "fix" the
  test to go green.
- To try a risky change by hand without touching real data, point the app
  at a throwaway folder and port:
  `CLIPVAULT_STUDIO_DATA=<temp folder> CLIPVAULT_STUDIO_PORT=8766 python -m studio.server`

## Installing it for someone

Ask where it should live before installing, and suggest a short, permanent
folder: `C:\clipvault-studio` on Windows, `~/clipvault-studio` on macOS or
Linux. Never install into the folder you happen to be running in — agent
workspaces are often temporary, and on Windows a long path breaks the
speech library (paths over 260 characters fail with "DLL load failed ...
The filename or extension is too long"). Tell the person where you put it.

When updating an existing install, check its folder first. If the path is
long (roughly over 100 characters) or inside a temporary workspace, offer
to move it as part of the update: clone the new version into the short
folder, copy over `.env`, `storage.json` and the `data` folder if present
(`storage.json` may point at a data folder elsewhere — that one stays put),
install requirements, start from the new folder, confirm the clips are
there, and only then offer to delete the old folder. Never delete anything
without asking.

Speech models: English (~480 MB) downloads itself on first start. Other
languages (Arabic, ~107 MB) download only when requested, in
Settings → Speech models or via `python -m studio.fetch_model ar`.

## Where things live

| Path | What it holds |
| --- | --- |
| `studio/server.py` | Every web route, plus the gate before each request (who is asking, limits, headers) |
| `studio/config.py` | Every setting, read from environment variables |
| `studio/ai.py` | The only module that talks to an AI service; also the dashboard's AI settings (`ai.json` in the data folder) |
| `studio/brain.py` | The prompts: finding clips, live judging, hooks and titles, caption fixes |
| `studio/usage.py` | The AI call/token record behind the AI usage page |
| `studio/jobs.py` | The video pipeline and the fair queue |
| `studio/live.py` | Live recording and clipping |
| `studio/transcribe.py`, `studio/asr_worker.py` | Speech to text, here or on a second machine, one model per language |
| `studio/fetch_model.py` | Speech models (`MODELS`: one row per spoken language) and downloading them |
| `studio/render.py` | Cutting, layouts and captions (ffmpeg and Pillow) |
| `studio/media.py` | Downloading (yt-dlp), probing, audio |
| `studio/auth.py`, `studio/account.py`, `studio/admin.py` | Sign-in, deleting things, the admin dashboard |
| `studio/db.py` | Database tables (SQLAlchemy core; SQLite or PostgreSQL) |
| `tools/export_arabic_model.py` | How the Arabic model was converted for sherpa-onnx (run once, on Google Colab) |
| `web/index.html` | The whole signed-in app, one file |
| `tests/` | One file per section; `tests/run.py` is the runner |

## Rules the code does not show

- **Sign-in is off by default** (`config.ACCOUNTS`): every request then
  belongs to one built-in owner (`auth.local_user()`). With
  `CLIPVAULT_STUDIO_ACCOUNTS=1` it is a normal multi-user site. Both paths
  are tested; keep both working.
- **Who is asking** always comes from the session (`ctx.uid()`), never from
  the request body. Background threads set it themselves with
  `ctx.as_user(...)`.
- **Anything that changes what a user sees must call `ctx.bump()`**. The
  page polls `/api/sync`, which answers from memory while that user's
  counter has not moved — skip the bump and the change looks lost.
- **Text from videos is untrusted**: into prompts through `brain._safe`,
  out through `brain._text`. Never paste transcript text into a prompt raw.
- **Adding an AI provider**: add a row to `PROVIDERS` in `studio/ai.py`. If
  it speaks the OpenAI chat format that is all; otherwise add one function
  returning `(parsed JSON, tokens in, tokens out)`.
- **Adding a spoken language**: add a row to `MODELS` in
  `studio/fetch_model.py`. Any NVIDIA NeMo transducer model exported for
  sherpa-onnx works; its word pieces must mark word starts with `▁`. The
  language comes from `options["lang"]` (or a creator's `lang`) and is
  passed to `transcribe.transcribe(..., lang=...)`.
- **Clips render in a short temporary folder** and are moved into place
  (`render.render_clip`): ffmpeg's caption step cannot open paths longer
  than 260 characters on Windows. Do not "simplify" this away.
- **Secrets** come from the environment or files named by `*_FILE`
  settings. Never write a key, a real address or a personal path into a
  tracked file, a log line or a test.
- **What's new**: for a release people will notice, rewrite `WN` in
  `web/index.html` (a short title and one plain line each, with a small
  drawing from `WN_ART`) and set the same date in `WN_VER` and
  `config.RELEASE`. Everyone then sees it once, and the "ClipVault Studio
  is updated" banner's See what's new opens it.
- **Pages** are plain HTML, CSS and JavaScript. Keep the existing palette,
  no shadows, and hover states that change colour only.
- **Tone**: comments and user-facing messages are plain language for people
  who do not program. Keep it that way; explain the fix, not the stack.

## Boundaries — ask a human first

- `LICENSE`, `NOTICE.md`, `TRADEMARKS.md` and the third-party credits
  (`studio/library/CREDITS.md`, `studio/emoji/`, `studio/fonts/`,
  `studio/models/`) stay as they are. Rewriting code never removes
  attribution for material that is still present.
- Real user data: never test against a person's `data/` folder, `.env` or
  database. Use the throwaway-folder pattern above.
- Deploys, releases, DNS and anything that spends money (paid AI calls
  with someone's key) need the owner's go-ahead.
- Deleting files or folders outside your own scratch work: ask first.

## Done means

- The sections covering your change pass, or fail identically before and
  after for a stated environment reason.
- New behaviour has a check in the matching `tests/test_*.py` section, in
  the same label style as its neighbours.
- User-visible changes were looked at in a browser (desktop and a narrow
  phone width), not just compiled.
- The pull request says what changed, why, and how it was verified — one
  change per PR, on its own branch.
