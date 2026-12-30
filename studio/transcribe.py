"""Speech to text with word timestamps, via sherpa-onnx.

English runs on Parakeet 0.6b; every other spoken language has its own
model (see ``MODELS`` in fetch_model.py), because caption accuracy is a
per-language property -- a model that hears English well can still
mangle Arabic or Hindi, and captions in the wrong language are worse
than none. Hindi's model is a CTC network rather than a transducer, but
it answers with the same timed word pieces, so everything after loading
is shared.
Each language keeps its own copies of its model in memory; one that has
not been used for a while is put away to free the memory (English
stays, since it is the common case).

The work happens in one of two places. On this machine's processors by
default, or -- when CLIPVAULT_STUDIO_ASR_URL is set -- on a separate
machine with a graphics card (studio/asr_worker.py) that does the same
work many times faster. If that machine cannot be reached, or has no
model for the language being heard, the pieces are done here instead:
transcription never stops because the fast machine is away.
"""
import os

from . import envcompat as _envcompat  # noqa: F401  (legacy PEAKCUT_* aliases, before env is read)

import queue
import re
import threading
import time

import numpy as np

from . import fetch_model

_lock = threading.Lock()


def _env_int(name: str, fallback) -> int:
    """An integer setting, or ``fallback`` when unset/empty/not a number.
    A typo in the environment must never stop the app importing."""
    try:
        return int(os.environ.get(name) or fallback)
    except (TypeError, ValueError):
        return int(fallback)


# Several copies of the speech model, each on a few cores, instead of one
# copy on all of them: one copy cannot keep a big machine busy, and
# several videos transcribing at once would queue behind each other
# inside it. On a small machine (under 8 cores) this is still one copy.
_CPUS = os.cpu_count() or 4
PROVIDER = os.environ.get("CLIPVAULT_STUDIO_ASR_PROVIDER", "cpu").strip().lower() or "cpu"
THREADS = max(1, _env_int("CLIPVAULT_STUDIO_ASR_THREADS", 4 if _CPUS >= 8 else max(2, _CPUS - 2)))
# With a graphics-card machine configured, this machine's processors only
# stand in while it is away: one copy, so captions here never take more
# than a few cores from recordings and the website. Without one, use
# every core this machine can spare.
_STAND_IN_ONLY = PROVIDER != "cpu" or bool(os.environ.get("CLIPVAULT_STUDIO_ASR_URL", "").strip())
# At least one copy, always: zero copies can never be made, so every
# transcription would wait for one for ever.
COPIES = max(1, _env_int(
    "CLIPVAULT_STUDIO_ASR_COPIES",
    1 if _STAND_IN_ONLY else max(1, _CPUS // THREADS) if _CPUS >= 8 else 1,
))
IDLE = max(0, _env_int("CLIPVAULT_STUDIO_ASR_IDLE_MINUTES", 15)) * 60  # unused this long: put away

# Pieces decoded together locally. Measured: no faster on CPU, since each
# piece already uses every core, so one at a time -- which also keeps the
# words exactly as they were.
BATCH = _env_int("CLIPVAULT_STUDIO_ASR_BATCH", 1)


# --------------------------------------------------------------------------
# Model copies, one pool per language
# --------------------------------------------------------------------------

class _Pool:
    """The copies of one language's model.

    Idle copies wait in ``free``; ``made`` counts every copy that exists,
    idle or busy, so the pool knows whether it may make another.
    """

    def __init__(self):
        self.free: "queue.LifoQueue" = queue.LifoQueue()
        self.made = 0
        self.used = time.time()


_pools: dict = {}


def _pool(lang: str) -> _Pool:
    """This language's pool, putting away idle languages on the way.

    A language other than the one being asked for (and other than the
    default) whose copies are all idle and untouched for ``IDLE``
    seconds is dropped, freeing its memory for whatever comes next.
    """
    now = time.time()
    with _lock:
        for other, pool in list(_pools.items()):
            if (other not in (lang, fetch_model.DEFAULT)
                    and now - pool.used > IDLE
                    and pool.free.qsize() >= pool.made):
                del _pools[other]
        pool = _pools.get(lang)
        if pool is None:
            pool = _pools[lang] = _Pool()
        pool.used = now
        return pool


def unload(lang: str) -> bool:
    """Forget a language's copies (before its model is deleted).

    False when a copy is in use right now, so the caller waits rather
    than pulling a model out from under a running transcription.
    """
    with _lock:
        pool = _pools.get(lang)
        if pool is not None:
            if pool.free.qsize() < pool.made:
                return False
            del _pools[lang]
    return True


def model_ready(lang: str = fetch_model.DEFAULT) -> bool:
    return fetch_model.ready(lang)


def _model_files(d) -> dict:
    """The model's three parts, in the precision this machine wants.

    A graphics card wants the full-precision files; processors the
    compact ones. Either way the plain and remaining variants are
    accepted, in that order, when the preferred set is absent.
    """
    kinds = ("fp16", "", "int8") if PROVIDER != "cpu" else ("int8", "", "fp16")
    for kind in kinds:
        names = {
            part: d / (f"{part}.{kind}.onnx" if kind else f"{part}.onnx")
            for part in ("encoder", "decoder", "joiner")
        }
        if all(path.is_file() for path in names.values()):
            return {part: str(path) for part, path in names.items()}
    raise FileNotFoundError(f"No speech model files in {d}")


# --------------------------------------------------------------------------
# Loading the speech library (with the Windows long-path workaround)
# --------------------------------------------------------------------------

_lib = {"mod": None}
_lib_lock = threading.Lock()


def _sherpa():
    """The speech library, loaded once, under a lock.

    Several copies of the model start on parallel threads; two threads
    loading the library at the same moment would trip over each other.
    """
    with _lib_lock:
        if _lib["mod"] is None:
            _lib["mod"] = _load_sherpa()
        return _lib["mod"]


def _load_sherpa():
    """Import sherpa_onnx, working around Windows' 260-character limit.

    When ClipVault Studio sits in a deep folder, Windows cannot load the
    library's files ("DLL load failed ... The filename or extension is
    too long"). Then it is loaded through the folder's short name
    (C:\\Users\\...\\SITE-P~1), which points at the same files, or else
    from a copy in a short folder (AppData\\Local\\ClipVault Studio\\lib),
    made once and refreshed when the installed library changes.
    """
    import sys

    try:
        import sherpa_onnx

        return sherpa_onnx
    except ImportError as exc:
        if os.name != "nt" or "too long" not in str(exc).lower():
            raise
        first_error = exc

    import ctypes
    import importlib
    import importlib.util
    import shutil
    from pathlib import Path

    def forget():
        for name in [m for m in sys.modules if m == "sherpa_onnx" or m.startswith("sherpa_onnx.")]:
            del sys.modules[name]
        importlib.invalidate_caches()

    def load_from(folder: str):
        forget()
        sys.path.insert(0, folder)  # stays first: the library's own imports look here too
        try:
            return importlib.import_module("sherpa_onnx")
        except ImportError:
            sys.path.remove(folder)
            forget()
            return None

    forget()
    spec = importlib.util.find_spec("sherpa_onnx")
    package = Path(spec.origin).parent if spec and spec.origin else None
    if package is None:
        raise first_error

    buffer = ctypes.create_unicode_buffer(1024)
    short_len = ctypes.windll.kernel32.GetShortPathNameW(str(package.parent), buffer, 1024)
    if short_len and len(buffer.value) < len(str(package.parent)):
        module = load_from(buffer.value)
        if module:
            return module

    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ClipVault Studio" / "lib"
    stamp = base / "sherpa_onnx.from"
    wanted = f"{package}|{(package / '__init__.py').stat().st_mtime_ns}"
    try:
        if (not (base / "sherpa_onnx").is_dir() or not stamp.is_file()
                or stamp.read_text(encoding="utf-8") != wanted):
            shutil.rmtree(base / "sherpa_onnx", ignore_errors=True)
            shutil.copytree(package, base / "sherpa_onnx")
            stamp.write_text(wanted, encoding="utf-8")
        module = load_from(str(base))
        if module:
            return module
    except OSError:
        pass
    raise RuntimeError(
        "ClipVault Studio is in a folder too deep for Windows to load the speech model from. "
        "Move the ClipVault Studio folder somewhere short, like C:\\clipvault-studio, and start it again."
    ) from first_error


def _new(lang: str = fetch_model.DEFAULT):
    """One fresh copy of a language's model.

    English is downloaded here, once, if it was never fetched. Other
    languages are only ever downloaded when someone asks for them; here
    we merely wait for a download already running.
    """
    sherpa_onnx = _sherpa()
    fetch_model.ensure(lang, start=lang == fetch_model.DEFAULT)
    folder = fetch_model.folder(lang)
    if fetch_model.kind(lang) == "nemo_ctc":
        model = folder / "model.int8.onnx"
        if not model.is_file():
            found = sorted(folder.glob("model*.onnx"))
            if not found:
                raise FileNotFoundError(f"No speech model files in {folder}")
            model = found[0]
        return sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
            model=str(model),
            tokens=str(folder / "tokens.txt"),
            num_threads=THREADS,
            sample_rate=16000,
            feature_dim=80,
            decoding_method="greedy_search",
            provider=PROVIDER,
        )
    return sherpa_onnx.OfflineRecognizer.from_transducer(
        **_model_files(folder),
        tokens=str(folder / "tokens.txt"),
        num_threads=THREADS,
        sample_rate=16000,
        feature_dim=80,
        decoding_method="greedy_search",
        model_type="nemo_transducer",
        provider=PROVIDER,
    )


def _take(lang: str = fetch_model.DEFAULT, wait: bool = True):
    """A free copy of the language's model.

    An idle copy if there is one, a newly made one while the pool has
    room, otherwise wait for one to come back -- or, with
    ``wait=False``, None so the caller can try something else first.
    """
    pool = _pool(lang)
    try:
        return pool.free.get_nowait()
    except queue.Empty:
        pass
    with _lock:
        make = pool.made < COPIES
        if make:
            pool.made += 1
    if make:
        try:
            return _new(lang)
        except Exception:
            with _lock:
                pool.made -= 1
            raise
    return pool.free.get() if wait else None


def _take_now(lang: str = fetch_model.DEFAULT):
    """A copy if one is free (or can still be made) this instant, else None."""
    return _take(lang, wait=False)


def _give_back(rec, lang: str):
    _pool(lang).free.put(rec)


def _recognizer(lang: str = fetch_model.DEFAULT):
    """Kept for callers that only need the model loaded (warm-up)."""
    rec = _take(lang)
    _give_back(rec, lang)
    return rec


# --------------------------------------------------------------------------
# Cutting audio into pieces, and pieces into words
# --------------------------------------------------------------------------

def _chunks(audio: np.ndarray, lo=12.0, hi=24.0):
    """Yield ``(start, end)`` sample ranges of roughly ``lo``-``hi`` seconds.

    Each cut lands on the quietest 50ms frame in the window, so words
    are not sliced in half at piece boundaries.
    """
    sample_rate, hop = 16000, 800  # 50 ms frames
    total = len(audio)
    frames = total // hop
    if frames == 0:
        return
    framed = audio[: frames * hop].reshape(frames, hop).astype(np.float32)
    loudness = np.sqrt((framed ** 2).mean(axis=1))
    pos = 0
    while pos < total:
        if total - pos <= hi * sample_rate:
            yield pos, total
            return
        first = (pos + int(lo * sample_rate)) // hop
        last = (pos + int(hi * sample_rate)) // hop
        cut = (first + int(np.argmin(loudness[first:last]))) * hop + hop // 2
        yield pos, cut
        pos = cut


ARABIC_MARKS = re.compile(r"[ً-ْٰـ]")  # vowel marks and the stretching line (tatweel)


def _words(tokens, timestamps, a: int, b: int) -> list:
    """Assemble one piece's tokens into timed words.

    Word pieces mark their starts with a space or ``▁``; punctuation
    attaches to the word before it rather than starting its own; a
    space token on its own means the next piece starts a new word
    ("in" "120", never "in120"). Arabic vowel marks are stripped so
    captions read the way people type. Times are offset by where the
    piece sat in the whole audio, and the last word is not allowed to
    run past the piece's end.
    """
    cleaned = [ARABIC_MARKS.sub("", token) for token in tokens]
    offset, segment_end = a / 16000.0, b / 16000.0
    words = []
    current = None
    gap = False
    for token, stamp in zip(cleaned, timestamps):
        starts_word = token.startswith((" ", "▁")) or gap
        piece = token.replace("▁", " ").strip()
        if not piece:
            gap = True
            continue
        gap = False
        is_punctuation = all(not char.isalnum() for char in piece)
        if current is None or (starts_word and not is_punctuation):
            if current:
                words.append(current)
            current = {"w": piece, "s": round(offset + stamp, 2),
                       "e": round(offset + stamp + 0.12, 2)}
        else:
            current["w"] += piece
            current["e"] = round(offset + stamp + 0.12, 2)
    if current:
        current["e"] = min(current["e"], round(segment_end, 2))
        words.append(current)
    return words


def decode_pieces(pieces: list, rec=None, lang: str = fetch_model.DEFAULT) -> list:
    """``[(tokens, timestamps), ...]`` for float32 pieces, decoded here.

    One copy of the model is held only for these pieces, so videos
    transcribing at once take turns fairly; it is handed back even
    when decoding fails, and even when the caller supplied it.
    """
    recognizer = rec or _take(lang)
    streams = []
    try:
        for segment in pieces:
            stream = recognizer.create_stream()
            stream.accept_waveform(16000, segment)
            streams.append(stream)
        recognizer.decode_streams(streams)
    finally:
        _give_back(recognizer, lang)
    return [(list(stream.result.tokens), [float(t) for t in stream.result.timestamps])
            for stream in streams]


# --------------------------------------------------------------------------
# The graphics-card machine, when there is one
# --------------------------------------------------------------------------

REMOTE = os.environ.get("CLIPVAULT_STUDIO_ASR_URL", "").strip().rstrip("/")
REMOTE_TOKEN = os.environ.get("CLIPVAULT_STUDIO_ASR_TOKEN", "").strip()
REMOTE_BATCH = _env_int("CLIPVAULT_STUDIO_ASR_REMOTE_BATCH", 8)        # pieces sent together
REMOTE_PARALLEL = _env_int("CLIPVAULT_STUDIO_ASR_REMOTE_PARALLEL", 4)  # pieces of one video at once
# The card has a ceiling: beyond a few requests at once it gets no
# faster. Only this many go to it at a time (all videos together); the
# rest is done on this machine's processors at the same moment, so both
# are used rather than one idling while the other queues.
REMOTE_SLOTS = threading.BoundedSemaphore(
    max(1, _env_int("CLIPVAULT_STUDIO_ASR_REMOTE_INFLIGHT", 6)))
_remote_down_until = 0.0
_remote_lacks: dict = {}  # language -> until when: no model there, do it here


class RemoteLacks(Exception):
    """The card's machine has no model for this language.

    Also raised for an older machine that only knows English and would
    silently answer in the wrong language.
    """


def _remote_ok(lang: str = fetch_model.DEFAULT) -> bool:
    now = time.time()
    return bool(REMOTE) and now >= max(_remote_down_until, _remote_lacks.get(lang, 0.0))


def _decode_remote(pieces: list, lang: str = fetch_model.DEFAULT) -> list:
    """The same decoding, on the graphics-card machine.

    Audio goes as 16-bit sound with each piece's length in a header;
    the answer comes back as token text. The reply must name the
    language it was made in -- an older machine ignores the language
    and would answer in English, which must never be trusted for
    another language's captions. (English is safe either way: that is
    what an older machine has.)
    """
    import httpx

    raw = [np.clip(segment * 32768.0, -32768, 32767).astype("<i2") for segment in pieces]
    response = httpx.post(
        REMOTE + "/decode",
        content=b"".join(chunk.tobytes() for chunk in raw),
        timeout=httpx.Timeout(120, connect=4),
        headers={
            "Authorization": "Bearer " + REMOTE_TOKEN,
            "X-Lens": ",".join(str(len(chunk)) for chunk in raw),
            "X-Lang": lang,
            "Content-Type": "application/octet-stream",
        },
    )
    if response.status_code == 409:
        raise RemoteLacks(lang)
    response.raise_for_status()
    body = response.json()
    if body.get("lang", fetch_model.DEFAULT) != lang:
        raise RemoteLacks(lang)
    got = body["pieces"]
    if len(got) != len(pieces):
        raise ValueError("wrong number of pieces came back")
    # The shape is checked here, inside the caller's fallback: a reply
    # with broken pieces must mean "decode here instead", not a crash
    # later when the words are built from it.
    checked = []
    for piece in got:
        tokens, stamps = piece["tokens"], piece["timestamps"]
        if not isinstance(tokens, list) or not isinstance(stamps, list) \
                or not all(isinstance(t, str) for t in tokens) \
                or not all(isinstance(s, (int, float)) and s == s and abs(s) != float("inf")
                           for s in stamps):
            raise ValueError("the other machine sent back broken pieces")
        checked.append((tokens, stamps))
    return checked


# --------------------------------------------------------------------------
# The whole job
# --------------------------------------------------------------------------

def _audible_pieces(audio: np.ndarray) -> list:
    """``[(start, end, float32 audio)]`` with silence left out.

    Silent pieces are skipped entirely: it saves time, and a speech
    model given silence tends to invent words to fill it.
    """
    pieces = []
    for start, end in _chunks(audio):
        segment = audio[start:end].astype(np.float32) / 32768.0
        if len(segment) < 4800 or float(np.sqrt((segment ** 2).mean())) < 0.003:
            continue
        pieces.append((start, end, segment))
    return pieces


def transcribe(audio: np.ndarray, on_progress=None, lang: str = fetch_model.DEFAULT) -> list:
    """``[{'w': word, 's': start, 'e': end}, ...]`` for the whole audio.

    Speech is cut at quiet moments into 12-24s pieces, silent pieces
    are skipped, and each group of pieces goes to whichever is free
    first -- a slot on the graphics-card machine or a model copy here.
    An unknown language falls back to the default rather than failing.
    """
    global _remote_down_until

    if not fetch_model.known(lang):
        lang = fetch_model.DEFAULT
    todo = _audible_pieces(audio)
    remote = _remote_ok(lang)
    size = max(1, REMOTE_BATCH if remote else BATCH)
    groups = [todo[i:i + size] for i in range(0, len(todo), size)]
    finished = [0]

    def decode(group):
        global _remote_down_until

        segments = [segment for _, _, segment in group]
        got = None
        while got is None:
            # Whichever is free first: the card, or a copy here.
            if remote and _remote_ok(lang) and REMOTE_SLOTS.acquire(blocking=False):
                try:
                    got = _decode_remote(segments, lang)
                except RemoteLacks:
                    # No model there for this language: done here for a
                    # while; English on the card is unaffected.
                    _remote_lacks[lang] = time.time() + 600
                except Exception:  # noqa: BLE001 - card away/busy: done here
                    _remote_down_until = time.time() + 60
                finally:
                    REMOTE_SLOTS.release()
                continue
            rec = _take_now(lang)
            if rec is None and not (remote and _remote_ok(lang)):
                rec = _take(lang)  # nothing else to wait for: wait here
            if rec is not None:
                got = []
                step = max(1, BATCH)
                try:
                    for i in range(0, len(segments), step):
                        got += decode_pieces(segments[i:i + step], rec, lang)
                        rec = None if i + step >= len(segments) else _take(lang)
                except Exception:
                    got = None
                    raise
                continue
            time.sleep(0.02)
        words = [_words(tokens, stamps, start, end)
                 for (start, end, _), (tokens, stamps) in zip(group, got)]
        finished[0] += 1
        if on_progress:
            on_progress(finished[0] / len(groups))
        return words

    # Pieces are independent, so they go to every free copy/slot: one
    # video alone uses the whole machine, several share it piece by
    # piece. Results are reassembled in order regardless.
    workers = REMOTE_PARALLEL if remote else COPIES
    if workers > 1 and len(groups) > 1:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(min(workers, len(groups)), thread_name_prefix="asr") as executor:
            results = list(executor.map(decode, groups))
    else:
        results = [decode(group) for group in groups]

    words = []
    for group_words in results:
        for piece_words in group_words:
            for word in piece_words:
                if words and words[-1]["w"] == word["w"] and words[-1]["s"] == word["s"]:
                    continue  # the model sometimes repeats a word at the same moment
                words.append(word)
    # A word lasts until the next one starts, capped so pauses stay pauses.
    for index, word in enumerate(words):
        following = words[index + 1]["s"] if index + 1 < len(words) else word["e"] + 0.4
        word["e"] = round(max(word["s"] + 0.08, min(following, max(word["e"], word["s"] + 0.6))), 2)
    return words
