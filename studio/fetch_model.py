"""Speech-to-text models: one per spoken language, each downloaded once.

English is the default and arrives by itself the first time it is needed
(about 480 MB). Other languages are fetched only when somebody asks --
Settings -> Speech models, adding a video in that language, or
``python -m studio.fetch_model ar`` ahead of time. Adding a language is
adding a row to MODELS: any NVIDIA NeMo transducer model exported for
sherpa-onnx behaves the same way, provided its word pieces mark word
starts with the SentencePiece marker.

A download can never leave half a model behind. The archive lands beside
its final home, its SHA-256 fingerprint is checked when one is known, it
is unpacked into a scratch folder, and only a whole model is moved into
place. Anything that fails cleans up after itself and says, in plain
words, what to do next.
"""
import hashlib
import shutil
import ssl
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import PurePosixPath

from . import config, safe

_SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"

# language -> (label shown on the pages, folder name, download address,
#              size in MB, credit, archive SHA-256 or "" when unchecked)
# The folder name must also be the single folder inside the .tar.bz2.
# Callers read these rows by position (label 0, folder 1, address 2,
# size 3, credit 4, fingerprint 5), so the order is part of the contract.
MODELS = {
    "en": ("English", config.ASR_MODEL_NAME, _SHERPA + config.ASR_MODEL_NAME + ".tar.bz2", 480,
           "Parakeet TDT 0.6b v2 by NVIDIA (CC-BY-4.0)", ""),
    "ar": ("Arabic", config.ASR_MODEL_AR, config.ASR_MODEL_AR_URL, 107,
           "FastConformer Arabic by NVIDIA (CC-BY-4.0)", config.ASR_MODEL_AR_SHA256),
}
DEFAULT = "en"
WAIT = 60   # seconds of silence from the connection before giving up, so a stalled download cannot hang everything

_locks = {lang: threading.Lock() for lang in MODELS}
# Progress the pages poll: is it downloading, how far, and the last error
# in words a person can act on.
state = {lang: {"doing": False, "percent": 0, "error": ""} for lang in MODELS}


class WrongFile(Exception):
    """The downloaded archive is not the expected one (fingerprint mismatch)."""


def known(lang) -> bool:
    return lang in MODELS


def label(lang) -> str:
    return MODELS[lang][0] if lang in MODELS else str(lang)


def folder(lang: str = DEFAULT):
    return config.MODELS_DIR / MODELS[lang][1]


def ready(lang: str = DEFAULT) -> bool:
    """Is the whole model on disk: the word list and all three networks?"""
    home = folder(lang)
    if not (home / "tokens.txt").is_file():
        return False
    return all(any(home.glob(f"{part}*.onnx")) for part in ("encoder", "decoder", "joiner"))


def status(lang: str) -> str:
    """'ready', 'downloading' or 'missing' -- what the pages display."""
    if ready(lang):
        return "ready"
    return "downloading" if state[lang]["doing"] else "missing"


def ensure(lang: str = DEFAULT, start: bool = True) -> None:
    """Make sure the model is here, downloading it if it is not.

    One download per language at a time: anything else that needs the
    model meanwhile waits here for the same download rather than starting
    a second one. With start=False nothing new is fetched -- this only
    waits for a download already running, then explains how to add the
    model if it still is not there. That is how non-default languages
    stay opt-in even though jobs ask for them by name.
    """
    if ready(lang):
        return
    if not start:
        while state[lang]["doing"] and not ready(lang):
            time.sleep(1)
        if ready(lang):
            return
        raise RuntimeError(f"{label(lang)} needs its speech model, which isn't on this computer yet. "
                           "Add it in Settings → Speech models (an admin can do this), then try again.")
    with _locks[lang]:
        if not ready(lang):      # another waiter may have fetched it while we queued
            _fetch(lang)


def _ssl_context() -> ssl.SSLContext:
    """System certificates plus certifi's bundle when available, so HTTPS
    still verifies on machines whose own root store is incomplete."""
    context = ssl.create_default_context()
    try:
        import certifi
        context.load_verify_locations(cafile=certifi.where())
    except (ImportError, OSError):
        pass
    return context


def _save(lang: str, dest) -> str:
    """Stream the archive to dest, reporting progress, and return its
    SHA-256. The connection timeout (WAIT) is per read, so a slow but
    living download survives and a silent one does not."""
    progress, digest = state[lang], hashlib.sha256()
    with urllib.request.urlopen(MODELS[lang][2], timeout=WAIT, context=_ssl_context()) as reply, \
            open(dest, "wb") as out:
        try:
            total = int(reply.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            total = 0
        got = 0
        while chunk := reply.read(1 << 20):
            out.write(chunk)
            digest.update(chunk)
            got += len(chunk)
            if total > 0:
                progress["percent"] = min(99, got * 100 // total)
    return digest.hexdigest()


def _unpack(archive, into) -> None:
    """Unpack plain files and folders that stay inside `into`, nothing else.

    Links, devices and paths that climb out are skipped rather than
    followed: the archive comes from the network, so its table of
    contents is not trusted even after the fingerprint check (English
    has no fingerprint to check against).
    """
    root = into.resolve()
    with tarfile.open(archive, "r:bz2") as bundle:
        for member in bundle.getmembers():
            parts = PurePosixPath(member.name).parts
            if not parts or not (member.isfile() or member.isdir()):
                continue
            if member.name.startswith(("/", "\\")) or ".." in parts or ":" in parts[0]:
                continue
            target = (root / member.name).resolve()
            if target != root and root not in target.parents:
                continue
            bundle.extract(member, into)


def _fetch(lang: str) -> None:
    """Download, verify, unpack and move one model into place.

    Callers hold the language's lock. Every failure leaves the previous
    state untouched -- no archive, no scratch folder, no half model --
    and raises a RuntimeError written for the person who asked.
    """
    _label, name, _url, size, _credit, want = MODELS[lang]
    progress = state[lang]
    progress.update(doing=True, percent=0, error="")
    print(f"\n  Downloading the {label(lang)} speech model (one time, about {size} MB)...\n", flush=True)
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    archive = config.MODELS_DIR / f"speech-model-{lang}.tar.bz2"
    scratch = config.MODELS_DIR / f"speech-model-{lang}.unpacking"
    try:
        got_sha = _save(lang, archive)
        if want and got_sha != want:
            raise WrongFile(f"its fingerprint (SHA-256) is {got_sha}, but ClipVault Studio expects {want}")
        shutil.rmtree(scratch, ignore_errors=True)
        scratch.mkdir()
        _unpack(archive, scratch)
        unpacked = scratch / name
        if not unpacked.is_dir():
            raise OSError("the download did not contain the model")
        shutil.rmtree(folder(lang), ignore_errors=True)   # a half-finished one from before
        unpacked.rename(folder(lang))
        progress["percent"] = 100
        print(f"  {label(lang)} speech model ready.\n", flush=True)
    except WrongFile as exc:
        progress["error"] = f"The downloaded file is not the expected one: {exc}."
        raise RuntimeError(f"ClipVault Studio downloaded the {label(lang)} speech model, but the file is not the one it expects, "
                           "so it was not used: it may have been changed or damaged on the way. Nothing was unpacked. "
                           "Try again later. If a different download address was set (a mirror), it must hold the very "
                           f"same file. Details: {exc}.") from exc
    except Exception as exc:  # noqa: BLE001 - turned into plain words below
        progress["error"] = safe.friendly(exc, 200)
        raise RuntimeError(f"ClipVault Studio couldn't download its {label(lang)} speech model (about {size} MB, needed once). "
                           "Check the internet connection and free disk space, then try again, or run "
                           f"python -m studio.fetch_model {lang} to see what goes wrong. What it reported: {progress['error']}") from exc
    finally:
        progress["doing"] = False
        archive.unlink(missing_ok=True)
        shutil.rmtree(scratch, ignore_errors=True)


def start(lang: str) -> None:
    """Begin downloading in the background (from the pages); progress is
    in state[lang]. Asking twice, or for a model already here, is a no-op."""
    if ready(lang) or state[lang]["doing"]:
        return
    state[lang].update(doing=True, percent=0, error="")   # shown as downloading straight away

    def run():
        try:
            with _locks[lang]:
                if not ready(lang):
                    _fetch(lang)
        except Exception:  # noqa: BLE001 - the reason is kept in state[lang]["error"]
            pass
        finally:
            state[lang]["doing"] = False

    threading.Thread(target=run, daemon=True, name=f"fetch-{lang}").start()


def remove(lang: str) -> None:
    """Delete a downloaded model to free the space. English stays: it is
    what ClipVault Studio uses by default, so removing it would only make
    the next video download it again."""
    from . import transcribe
    if lang == DEFAULT:
        raise ValueError("The English speech model is always kept.")
    with _locks[lang]:
        if state[lang]["doing"]:
            raise RuntimeError(f"The {label(lang)} speech model is still downloading.")
        if not transcribe.unload(lang):
            raise RuntimeError(f"The {label(lang)} speech model is being used right now. Try again when the videos "
                               "in that language are done.")
        try:
            shutil.rmtree(folder(lang))
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise RuntimeError(f"Couldn't delete the {label(lang)} speech model: {exc}") from exc
        state[lang].update(percent=0, error="")


def main() -> None:
    lang = sys.argv[1] if len(sys.argv) > 1 else DEFAULT
    if lang not in MODELS:
        raise SystemExit(f"Unknown language {lang!r}. Known: {', '.join(MODELS)}")
    if ready(lang):
        print(f"{label(lang)} speech model already present.")
        return
    ensure(lang)


if __name__ == "__main__":
    main()
