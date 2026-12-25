"""Every setting for ClipVault Studio, gathered in one place.

Values come from environment variables, optionally seeded from a ``.env``
file sitting beside the project. That is what lets one codebase run
unchanged on a personal laptop and on a rented server: the machine
describes itself, the code just listens. Nothing in here is tied to a
particular computer, account, or deployment.

A few conventions worth knowing before editing:

* Boolean-ish switches are not all spelled the same way, on purpose.
  Features that should stay on unless somebody deliberately turns them
  off test ``!= "0"``; features that should stay off unless somebody
  deliberately turns them on test ``== "1"``. Flipping one of those
  comparisons quietly changes what a fresh install does.
* A limit of ``0`` means "no limit" (see :func:`_limit`).
* Secrets may be given directly or through a ``*_FILE`` companion
  variable pointing at a file that holds the secret, which is how
  container secret mounts usually arrive.
"""
import json
import os
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Seed the environment from ``ROOT/.env`` without overriding it.

    Real environment variables always win: the file only fills gaps
    (``setdefault``). Blank lines and ``#`` comments are ignored, a
    leading ``export `` is tolerated so the same file can be sourced by
    a shell, and one layer of surrounding quotes is peeled off values.
    """
    dotenv = ROOT / ".env"
    if not dotenv.exists():
        return
    for raw_line in dotenv.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        name, _, value = line.partition("=")
        os.environ.setdefault(name.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()
from . import envcompat as _envcompat  # noqa: F401  (legacy PEAKCUT_* aliases)

_envcompat.apply()
env = os.environ.get


# --------------------------------------------------------------------------
# Small readers shared by the settings below
# --------------------------------------------------------------------------

_kept: dict = {}


def _keep(key, make, seconds=60):
    """Memoise a file-backed setting for a minute at a time.

    API keys and the Google client live in files an operator may rotate
    while the app is running. Re-reading them on every request would be
    wasteful; never re-reading them would need a restart to pick up a
    rotation. A minute is the compromise.
    """
    cached = _kept.get(key)
    if cached is None or time.time() - cached[0] > seconds:
        cached = _kept[key] = (time.time(), make())
    return cached[1]


def _read_secret(var: str, file_var: str, pattern: str) -> str:
    """One secret, from ``var`` itself or from the file ``file_var`` names.

    Secret files in the wild are rarely a bare token: they may carry a
    label, quotes, or a trailing newline. The pattern picks the first
    token-shaped run out of the file; if nothing matches, the whole
    trimmed contents are used as-is.
    """
    direct = env(var)
    if direct:
        return direct.strip()
    path = env(file_var)
    if path and Path(path).exists():
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
        match = re.search(pattern, text)
        return match.group(0) if match else text.strip().strip('"')
    return ""


def _secret(var: str, file_var: str, pattern: str = r"\S{16,}") -> str:
    """Cached wrapper around :func:`_read_secret` (see :func:`_keep`)."""
    return _keep(("secret", var, file_var), lambda: _read_secret(var, file_var, pattern))


def _on_unless_zero(name: str) -> bool:
    """A switch that defaults on: only an explicit ``0`` turns it off."""
    return env(name, "1") != "0"


def _off_unless_one(name: str) -> bool:
    """A switch that defaults off: only an explicit ``1`` turns it on."""
    return env(name, "0") == "1"


def _on_only_as_one(name: str) -> bool:
    """A switch that defaults on, but only the exact value ``1`` is on.

    Distinct from :func:`_on_unless_zero`: here ``yes``/``true``/empty
    all count as off, matching how these two switches have always read.
    """
    return env(name, "1") == "1"


def _csv(name: str, default: str = "") -> list:
    """A comma-separated setting as a list of trimmed, non-empty items."""
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


# --------------------------------------------------------------------------
# Where things live
# --------------------------------------------------------------------------
# Everything ClipVault Studio keeps sits in one data folder. Which folder
# is decided, in order, by: CLIPVAULT_STUDIO_DATA in the environment, the
# folder the owner picked under Settings -> Storage (remembered in
# storage.json), or a plain "data" folder inside the project.
STORAGE_FILE = Path(env("CLIPVAULT_STUDIO_STORAGE_FILE") or ROOT / "storage.json")


def _move_folder(old: Path, new: Path) -> bool:
    """Carry everything from ``old`` into ``new``, once, at start-up.

    Runs before anything has the files open. Returns True when nothing
    was left behind; anything that could not be moved stays put and is
    retried on the next start, so a half-finished move is never fatal.
    A destination folder that already exists (created empty, or left by
    an earlier partial move) is filled rather than treated as a clash.
    """
    import shutil

    if not old.is_dir() or old.resolve() == new.resolve():
        return True
    items = list(old.iterdir())
    if items:
        print(f"\n  Moving ClipVault Studio's folder to {new} ({len(items)} things). "
              "This is done once and can take a while...", flush=True)
    complete = True
    for item in items:
        target = new / item.name
        try:
            if target.exists() and item.is_dir():
                for child in item.iterdir():
                    if not (target / child.name).exists():
                        shutil.move(str(child), str(target / child.name))
                if any(item.iterdir()):
                    complete = False
                else:
                    item.rmdir()
            elif not target.exists():
                shutil.move(str(item), str(target))
            else:
                complete = False
        except OSError as exc:
            print(f"  Could not move {item.name}: {exc}", flush=True)
            complete = False
    if complete:
        try:
            old.rmdir()
        except OSError:
            pass
        print("  Moved.\n", flush=True)
    return complete


def _data_folder():
    """Resolve ``(folder, source)`` where source is env/chosen/default."""
    from_env = env("CLIPVAULT_STUDIO_DATA")
    if from_env:
        return Path(from_env), "env"
    try:
        chosen = json.loads(STORAGE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        chosen = {}
    if not chosen.get("path"):
        return ROOT / "data", "default"
    folder = Path(chosen["path"])
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise SystemExit(
            f"\n  ClipVault Studio's folder is set to {folder}, and that can't be reached right now.\n"
            f"  Connect that drive and start ClipVault Studio again, or delete {STORAGE_FILE} to go back to the\n"
            "  folder inside ClipVault Studio (your videos and clips stay where they are).\n"
        )
    previous = chosen.get("move_from")
    if previous and _move_folder(Path(previous), folder):
        # Move finished: forget where it came from so it is not retried.
        STORAGE_FILE.write_text(json.dumps({"path": str(folder)}, indent=1), encoding="utf-8")
    return folder, "chosen"


DATA_DIR, DATA_FROM = _data_folder()
USERS_DIR = DATA_DIR / "users"          # users/<user id>/{creators,jobs,accounts}
MODELS_DIR = Path(env("CLIPVAULT_STUDIO_MODELS") or DATA_DIR / "models")
TMP_DIR = DATA_DIR / "tmp"
FONTS_DIR = DATA_DIR / "fonts"          # caption fonts, copied from studio/fonts so every server renders alike

# YouTube already holds a word-by-word transcript of most videos. With
# this on, that transcript is what the AI reads to find clips (seconds
# instead of transcribing hours) and our own speech model runs only on
# the clips themselves.
YT_TRANSCRIPT = _on_unless_zero("CLIPVAULT_STUDIO_YT_TRANSCRIPT")
# Optional extra routes to YouTube for when it refuses this machine
# (proxies you run yourself, comma separated, e.g. http://10.0.0.4:8888).
# Tried in order after this machine's own ways. Empty means none.
YT_PROXIES = _csv("CLIPVAULT_STUDIO_YT_PROXIES")

# Speech models. The compact build suits processors; a machine with a
# graphics card points CLIPVAULT_STUDIO_ASR_MODEL at the full-precision one.
ASR_MODEL_NAME = env("CLIPVAULT_STUDIO_ASR_MODEL", "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8")
ASR_MODEL_DIR = MODELS_DIR / ASR_MODEL_NAME
# Arabic uses NVIDIA's FastConformer, converted for ClipVault Studio with
# tools/export_arabic_model.py, and is downloaded only when asked for.
ASR_MODEL_AR = env("CLIPVAULT_STUDIO_ASR_MODEL_AR", "sherpa-onnx-nemo-fastconformer-ar-int8")
# The download address names one fixed version of the file (a commit),
# not "the latest", and its SHA-256 fingerprint is checked before it is
# unpacked, so what arrives cannot change unless this code changes. A
# mirror set through CLIPVAULT_STUDIO_ASR_MODEL_AR_URL must hold the very
# same file; a different model needs its own ..._SHA256 to match.
ASR_MODEL_AR_URL = env("CLIPVAULT_STUDIO_ASR_MODEL_AR_URL") or (
    "https://huggingface.co/madwezza/peakcut-arabic-speech/resolve/"
    f"3ae1fba562d68ce5299ea32659e5973cf464e034/{ASR_MODEL_AR}.tar.bz2"
)
ASR_MODEL_AR_SHA256 = (
    env("CLIPVAULT_STUDIO_ASR_MODEL_AR_SHA256")
    or "033ac7d886b3a4f04f66f3b8959456d7f4aa28ad4dae9da96a9cc716448efff9"
).strip().lower()
# Hindi uses AI4Bharat's IndicConformer (MIT licence), the CTC branch
# exported for sherpa-onnx and int8-quantised by the community
# (ngiftsun/indicconformer-hi-int8-sherpa, CC-BY-4.0 repackaging; the
# MatMul-only int8 build, which keeps Hinglish accuracy where the
# all-int8 build drops words). It is not a transducer like English and
# Arabic: one model file plus its word list, fetched as two files, each
# from a fixed revision and checked against its SHA-256 fingerprint
# before use, exactly like the Arabic archive. Mirrors set through the
# *_URL variables must hold the very same files.
ASR_MODEL_HI = env("CLIPVAULT_STUDIO_ASR_MODEL_HI", "sherpa-onnx-indicconformer-hi-ctc-int8")
_HI_BASE = ("https://huggingface.co/ngiftsun/indicconformer-hi-int8-sherpa/resolve/"
            "7c3806fe01eb9b50784f09fe22cfeabf642c218e/")
ASR_MODEL_HI_URL = env("CLIPVAULT_STUDIO_ASR_MODEL_HI_URL") or (_HI_BASE + "model.int8-matmul.onnx")
ASR_MODEL_HI_TOKENS_URL = env("CLIPVAULT_STUDIO_ASR_MODEL_HI_TOKENS_URL") or (_HI_BASE + "tokens.txt")
ASR_MODEL_HI_SHA256 = (
    env("CLIPVAULT_STUDIO_ASR_MODEL_HI_SHA256")
    or "0782be8f731c97cb212d5416390e5c8129afec56ae0b2a785cb641cb13d12575"
).strip().lower()
ASR_MODEL_HI_TOKENS_SHA256 = (
    env("CLIPVAULT_STUDIO_ASR_MODEL_HI_TOKENS_SHA256")
    or "ee60967630213f31951817ac8b402b92ec18cce80718a24a49b388e56672dfb2"
).strip().lower()

DATABASE_URL = env("DATABASE_URL") or f"sqlite:///{(DATA_DIR / 'clipvault-studio.db').as_posix()}"

# Commercials and "be right back" screens are stitched into streams, and
# a clip taken from one is worthless, so those seconds can be detected
# and left out. Off by default: it reads the whole video once, which is
# not free, and a video that is meant to be still must not lose clips.
# The threshold is the mean luma difference between frames; under it,
# nothing moved.
SKIP_STATIC = _off_unless_one("CLIPVAULT_STUDIO_SKIP_STATIC")
STATIC_THRESHOLD = float(env("CLIPVAULT_STUDIO_STATIC_THRESHOLD", "0.4"))
STATIC_MIN_SECONDS = float(env("CLIPVAULT_STUDIO_STATIC_MIN_SECONDS", "6"))

# How long one AI answer may take on a live stream. Short on purpose:
# while the AI thinks, the recording carries on, so a slow answer costs
# a check, not the stream.
LIVE_AI_TIMEOUT = float(env("CLIPVAULT_STUDIO_LIVE_AI_TIMEOUT", "45"))
# Ollama answers only as many questions at once as it has slots
# (OLLAMA_NUM_PARALLEL, 4 unless set otherwise). On a live stream
# ClipVault Studio waits for a slot itself, and only while enough time
# would still be left for the answer (a local model takes 20-35s).
# Ordinary videos never wait for a slot.
LOCAL_AI_SLOTS = max(1, int(env("CLIPVAULT_STUDIO_LOCAL_AI_SLOTS") or env("OLLAMA_NUM_PARALLEL") or "4"))
LOCAL_AI_ANSWER_SECS = float(env("CLIPVAULT_STUDIO_LOCAL_AI_ANSWER_SECS", "35"))

for _folder in (USERS_DIR, MODELS_DIR, TMP_DIR, FONTS_DIR):
    _folder.mkdir(parents=True, exist_ok=True)
del _folder


def user_dir(uid: str) -> Path:
    """The private folder for one user; rejects anything path-like."""
    if not re.fullmatch(r"[A-Za-z0-9_]{6,40}", uid or ""):
        raise ValueError("bad user id")
    return USERS_DIR / uid


# --------------------------------------------------------------------------
# The site itself
# --------------------------------------------------------------------------
HOST = env("CLIPVAULT_STUDIO_HOST", "127.0.0.1")
PORT = int(env("CLIPVAULT_STUDIO_PORT") or "8765")
PUBLIC_URL = (env("CLIPVAULT_STUDIO_PUBLIC_URL") or f"http://127.0.0.1:{PORT}").rstrip("/")
HTTPS = PUBLIC_URL.startswith("https://")
SESSION_DAYS = int(env("CLIPVAULT_STUDIO_SESSION_DAYS", "30"))
# Accounts are off by default: ClipVault Studio opens straight into the
# dashboard with no sign-in, which is what you want on your own computer.
# On a server other people can reach, set CLIPVAULT_STUDIO_ACCOUNTS=1 and
# everyone signs up, signs in, and sees only their own videos.
ACCOUNTS = _off_unless_one("CLIPVAULT_STUDIO_ACCOUNTS")
# Links along the top of the dashboard. Set any to an empty value to hide
# it, or point them at your own pages in a fork.
REPO_URL = env("CLIPVAULT_STUDIO_REPO_URL", "https://github.com/sattuuv/clipvault-studio").strip()
SUPPORT_URL = env("CLIPVAULT_STUDIO_SUPPORT_URL", "https://clipvaultclippings.com").strip()
FOLLOW_URL = env("CLIPVAULT_STUDIO_FOLLOW_URL", "https://clipvaultclippings.com").strip()


# --------------------------------------------------------------------------
# Limits, per user and for the whole server
# --------------------------------------------------------------------------
# Your own install has no limits unless you set them: 0 (the default for
# most) means "none". The machine still protects itself separately --
# new work waits while processor, memory, or disk are nearly full
# (see load.py).
_NONE = 10 ** 7  # what "no limit" becomes: beyond anything real, still a plain number


def _limit(name: str, default: str = "0"):
    value = float(env(name) or default)
    return _NONE if value <= 0 else value


_CPUS = os.cpu_count() or 4

MAX_UPLOAD_MB = int(_limit("CLIPVAULT_STUDIO_MAX_UPLOAD_MB"))
# Big files arrive in pieces of this size and are joined here, because
# web servers and CDNs in front of the app refuse very large single
# requests (Cloudflare stops at 100 MB).
UPLOAD_PART_MB = max(5, int(env("CLIPVAULT_STUDIO_UPLOAD_PART_MB", "40")))
# The most videos that may ever run at once. How many actually run is
# decided by how busy the machine is (load.py).
JOB_WORKERS = int(env("CLIPVAULT_STUDIO_JOB_WORKERS") or max(2, _CPUS))
MAX_ACTIVE_JOBS_PER_USER = int(_limit("CLIPVAULT_STUDIO_MAX_JOBS_PER_USER", "5"))
MAX_LIVE_TOTAL = int(env("CLIPVAULT_STUDIO_MAX_LIVE") or max(4, 2 * _CPUS))  # ceiling; real load decides below it
MAX_LIVE_PER_USER = int(_limit("CLIPVAULT_STUDIO_MAX_LIVE_PER_USER"))
# Live clips are rendered by this many workers at once; one for everybody
# let clips wait past the buffer.
LIVE_RENDER_WORKERS = int(env("CLIPVAULT_STUDIO_LIVE_RENDER_WORKERS") or max(2, min(4, _CPUS // 4)))
MAX_VIDEO_HOURS = _limit("CLIPVAULT_STUDIO_MAX_VIDEO_HOURS")   # longest video (or chosen part) processed
MAX_LIVE_HOURS = _limit("CLIPVAULT_STUDIO_MAX_LIVE_HOURS")     # a recording stops by itself after this long
MAX_USER_GB = _limit("CLIPVAULT_STUDIO_MAX_USER_GB")           # disk space one account may fill
MAX_CREATORS = int(_limit("CLIPVAULT_STUDIO_MAX_CREATORS"))    # creators one account may add
# 1 on a server running the recorder service (docker-compose.yml): live
# recordings live there and survive app updates.
RECORDER = _off_unless_one("CLIPVAULT_STUDIO_RECORDER")
# Whole videos and stream recordings are kept after their clips are made.
# On a server short of disk, CLIPVAULT_STUDIO_KEEP_SOURCE=0 deletes each
# whole video once its clips exist; only the clips stay, each with a few
# seconds either side so it can still be re-trimmed.
KEEP_SOURCE = _on_unless_zero("CLIPVAULT_STUDIO_KEEP_SOURCE")
# Tidying, for a server short on disk. Off by default: nothing of yours
# is deleted or re-encoded without asking. With CLIPVAULT_STUDIO_TIDY=1,
# whole videos go once their clips are made and kept stretches above
# 1080p are made smaller.
TIDY = _off_unless_one("CLIPVAULT_STUDIO_TIDY")
ALLOWED_SITES = tuple(site.lower() for site in _csv(
    "CLIPVAULT_STUDIO_ALLOWED_SITES", "youtube.com,youtu.be,twitch.tv,kick.com"))


# --------------------------------------------------------------------------
# AI (bring your own key; see studio/ai.py)
# --------------------------------------------------------------------------
# Starting values only: whatever is saved from the dashboard's AI page
# is used instead once it exists.
AI_PROVIDER = env("CLIPVAULT_STUDIO_AI_PROVIDER", "gemini").strip().lower()
AI_MODELS = _csv("CLIPVAULT_STUDIO_AI_MODELS")  # tried in this order
AI_BASE_URL = env("CLIPVAULT_STUDIO_AI_BASE_URL", "").rstrip("/")  # for "custom", or to override a provider
# Listening: once a clip is decided, the AI hears just that stretch of
# audio to set the exact cut and write the captions. Only Gemini can
# take audio; with any other provider the step is skipped. 0 turns it off.
LISTEN = _on_only_as_one("CLIPVAULT_STUDIO_LISTEN")
# Emoji on clip headings are drawn from this folder of pictures (one PNG
# per emoji, named by code points, like 1f62d.png): Microsoft's Fluent
# Emoji 3D (MIT licence, studio/emoji/LICENSE), shipped with the code so
# every machine draws the same ones. An emoji missing from it falls back
# to the machine's emoji font.
EMOJI_DIR = env("CLIPVAULT_STUDIO_EMOJI_DIR", "") or str(ROOT / "studio" / "emoji")


def ai_key() -> str:
    return _secret("CLIPVAULT_STUDIO_AI_KEY", "CLIPVAULT_STUDIO_AI_KEY_FILE", r"\S{8,}")


def ai_ready() -> bool:
    from . import ai

    return ai.ready()


# --------------------------------------------------------------------------
# Account email (see mailer.py) and legal pages
# --------------------------------------------------------------------------
SMTP_HOST = env("CLIPVAULT_STUDIO_SMTP_HOST", "")
SMTP_PORT = int(env("CLIPVAULT_STUDIO_SMTP_PORT", "587"))
SMTP_USER = env("CLIPVAULT_STUDIO_SMTP_USER", "")
MAIL_FROM = env("CLIPVAULT_STUDIO_MAIL_FROM", "")
CONTACT_EMAIL = env("CLIPVAULT_STUDIO_CONTACT_EMAIL", "")
LEGAL_NAME = env("CLIPVAULT_STUDIO_LEGAL_NAME", "")        # the business running this install
LEGAL_COUNTRY = env("CLIPVAULT_STUDIO_LEGAL_COUNTRY", "")  # whose law applies, for the terms
# Set to 1 on a public site with email set up: password sign-ups must
# then confirm their address before clipping.
VERIFY_EMAIL = _off_unless_one("CLIPVAULT_STUDIO_VERIFY_EMAIL")


def smtp_password() -> str:
    return _secret("CLIPVAULT_STUDIO_SMTP_PASSWORD", "CLIPVAULT_STUDIO_SMTP_PASSWORD_FILE", r"\S{4,}")


# --------------------------------------------------------------------------
# Google (sign-in, and connecting YouTube)
# --------------------------------------------------------------------------
def _read_google_client() -> tuple:
    if env("GOOGLE_CLIENT_ID") and env("GOOGLE_CLIENT_SECRET"):
        return env("GOOGLE_CLIENT_ID").strip(), env("GOOGLE_CLIENT_SECRET").strip()
    path = env("GOOGLE_CLIENT_FILE")
    if path and Path(path).exists():
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except ValueError:
            return "", ""
        web = data.get("web") or data.get("installed") or {}
        return web.get("client_id", ""), web.get("client_secret", "")
    return "", ""


def google_client() -> tuple:
    """``(client id, client secret)``, cached for a minute.

    Either GOOGLE_CLIENT_ID/GOOGLE_CLIENT_SECRET directly, or
    GOOGLE_CLIENT_FILE naming the JSON file Google lets you download.
    """
    return _keep("google", _read_google_client)


# LinkedIn asks every request which month's version of its API it was
# written for (YYYYMM). Each version works for at least a year; set a
# newer one here if LinkedIn says this one has ended.
LINKEDIN_VERSION = (env("CLIPVAULT_STUDIO_LINKEDIN_VERSION") or "202611").strip()


# --------------------------------------------------------------------------
# Video output and release identity
# --------------------------------------------------------------------------
MAX_SOURCE_HEIGHT = 1080
OUT_W, OUT_H, OUT_FPS = 1080, 1920, 30

# The release people are told about: the What's new pop-up (web/index.html
# WN_VER is the same string), the bell notice every account gets once,
# and the "new version" note an open page shows when it is older.
RELEASE = "2026-12-25"
RELEASE_NOTICE = _on_only_as_one("CLIPVAULT_STUDIO_RELEASE_NOTICE")

# HTTPS served by ClipVault Studio itself, without a web server in front:
# both files set and the site answers on https (Meta only sends people
# back to https addresses after they connect Instagram). Leave both
# empty for plain http.
SSL_CERT = env("CLIPVAULT_STUDIO_SSL_CERT", "")
SSL_KEY = env("CLIPVAULT_STUDIO_SSL_KEY", "")
