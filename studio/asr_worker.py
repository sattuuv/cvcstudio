"""Speech-to-text worker: a stateless decode service for a GPU machine.

The main ClipVault Studio server sends short pieces of audio here and gets
tokens with timestamps back (client side in studio/transcribe.py).  Run it
with ``python -m studio.asr_worker`` and configure it through the
environment:

* ``CLIPVAULT_STUDIO_ASR_TOKEN`` -- shared secret; required, the worker
  refuses to start without one and rejects unauthenticated requests.
* ``CLIPVAULT_STUDIO_ASR_PORT`` -- listen port (default 9000).
* ``CLIPVAULT_STUDIO_ASR_BATCH`` -- pieces decoded together (default 16).
* ``CLIPVAULT_STUDIO_ASR_LANGS`` -- languages with local models, e.g.
  ``"en,ar,hi"`` (default ``"en"``).  Other languages get a 409 so the main
  server decodes them itself rather than with the wrong model.
* ``CLIPVAULT_STUDIO_ASR_PROVIDER`` -- ``cuda`` on a graphics card.

It stores nothing -- no accounts, files or database -- which is what makes
the self-restart below safe.
"""

from __future__ import annotations

import hmac
import os

from . import envcompat as _envcompat  # noqa: F401  (legacy env names)
import threading
import time

import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException, Request

from . import fetch_model, transcribe

TOKEN = os.environ.get("CLIPVAULT_STUDIO_ASR_TOKEN", "").strip()
PORT = int(os.environ.get("CLIPVAULT_STUDIO_ASR_PORT", "9000"))
CARD_BATCH = int(os.environ.get("CLIPVAULT_STUDIO_ASR_BATCH", "16"))
MAX_BODY = 64 * 1024 * 1024   # ~33 min of audio; far above any real request
MAX_PIECE = 16000 * 40        # pieces run 12-24s; 40s is the ceiling
LANGS = [lang for lang in
         (part.strip() for part in
          os.environ.get("CLIPVAULT_STUDIO_ASR_LANGS", "en").split(","))
         if fetch_model.known(lang)] or ["en"]

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_stats = {"pieces": 0, "audio_s": 0.0, "busy_s": 0.0, "since": time.time()}
_slock = threading.Lock()
_busy = [0]  # decode requests currently in flight

# The speech library retains scratch memory for every batch shape it sees,
# so card memory creeps up over days until requests start failing.  The
# worker therefore restarts itself (the container supervisor brings it
# back; the model reloads in ~20s and nothing is lost) once memory is
# nearly full while idle, or immediately after an out-of-memory failure.
# Meanwhile the main server decodes on its own processors.
MEM_FULL = float(os.environ.get("CLIPVAULT_STUDIO_ASR_MEM_FULL", "0.85"))
_CARD_ERRORS = ("cuda", "cublas", "cudnn", "out of memory",
                "allocation failed", "allocate")


def _restart(why: str) -> None:
    print(f"Speech machine restarting: {why}", flush=True)
    # Slight delay so the current response reaches the caller first.
    threading.Timer(0.3, lambda: os._exit(1)).start()


def _card_share():
    """Fraction of GPU memory in use (0..1), or None when unreadable."""
    try:
        import ctypes

        nvml = ctypes.CDLL("libnvidia-ml.so.1")
        if nvml.nvmlInit_v2() != 0:
            return None
        handle = ctypes.c_void_p()
        if nvml.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0:
            return None

        class MemoryInfo(ctypes.Structure):
            _fields_ = [("total", ctypes.c_ulonglong),
                        ("free", ctypes.c_ulonglong),
                        ("used", ctypes.c_ulonglong)]

        info = MemoryInfo()
        if nvml.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(info)) != 0 \
                or not info.total:
            return None
        return info.used / info.total
    except Exception:  # noqa: BLE001 - no card/driver: report unknown
        return None


@app.get("/healthz")
def healthz():
    with _slock:
        stats = dict(_stats)
    share = _card_share()
    return {
        "ok": True,
        "provider": transcribe.PROVIDER,
        "langs": LANGS,
        "pieces": stats["pieces"],
        "audio_hours": round(stats["audio_s"] / 3600, 2),
        "speed": (round(stats["audio_s"] / stats["busy_s"], 1)
                  if stats["busy_s"] else None),
        "card_memory": round(share, 2) if share is not None else None,
    }


def _authorised(request: Request) -> bool:
    presented = request.headers.get("authorization", "")
    return bool(TOKEN) and hmac.compare_digest(presented, "Bearer " + TOKEN)


def _parse_lengths(request: Request) -> list:
    try:
        lengths = [int(part) for part in
                   request.headers.get("x-lens", "").split(",") if part]
    except ValueError:
        raise HTTPException(400, "bad lengths") from None
    if (not lengths or len(lengths) > 256
            or any(n <= 0 or n > MAX_PIECE for n in lengths)):
        raise HTTPException(400, "bad lengths")
    return lengths


def _split_audio(body: bytes, lengths: list) -> list:
    """Cut the int16 PCM body into float32 pieces of the declared lengths."""
    audio = np.frombuffer(body, dtype="<i2").astype(np.float32) / 32768.0
    pieces, offset = [], 0
    for length in lengths:
        pieces.append(audio[offset:offset + length])
        offset += length
    return pieces


def _decode_all(pieces: list, lang: str, lengths: list) -> list:
    started = time.time()
    results = []
    step = max(1, CARD_BATCH)
    for index in range(0, len(pieces), step):
        results += transcribe.decode_pieces(
            pieces[index:index + step], lang=lang)
    with _slock:
        _stats["pieces"] += len(pieces)
        _stats["audio_s"] += sum(lengths) / 16000
        _stats["busy_s"] += time.time() - started
    return results


@app.post("/decode")
async def decode(request: Request):
    if not _authorised(request):
        raise HTTPException(401, "no")
    lang = request.headers.get("x-lang", "").strip() or fetch_model.DEFAULT
    if lang not in LANGS or not fetch_model.ready(lang):
        raise HTTPException(409, "no model for that language here")
    lengths = _parse_lengths(request)
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > MAX_BODY:
        raise HTTPException(413, "too much")
    # Read it in pieces with the cap enforced as it arrives: a chunked
    # body with no declared length must not be buffered whole first.
    chunks, got = [], 0
    async for chunk in request.stream():
        got += len(chunk)
        if got > MAX_BODY:
            raise HTTPException(413, "too much")
        chunks.append(chunk)
    body = b"".join(chunks)
    if len(body) != 2 * sum(lengths) or len(body) > MAX_BODY:
        raise HTTPException(400, "lengths do not match the audio")
    pieces = _split_audio(body, lengths)

    import anyio

    with _slock:
        _busy[0] += 1
    try:
        decoded = await anyio.to_thread.run_sync(
            lambda: _decode_all(pieces, lang, lengths))
    except Exception as error:  # noqa: BLE001
        if any(marker in str(error).lower() for marker in _CARD_ERRORS):
            _restart("the card ran out of memory")
            raise HTTPException(503, "restarting") from None
        raise
    finally:
        with _slock:
            _busy[0] -= 1
            idle = _busy[0] == 0
    if idle:
        share = _card_share()
        if share is not None and share >= MEM_FULL:
            _restart(f"card memory {share:.0%} in use")
    return {"lang": lang,
            "pieces": [{"tokens": tokens, "timestamps": stamps}
                       for tokens, stamps in decoded]}


def main() -> None:
    if not TOKEN:
        raise SystemExit(
            "Set CLIPVAULT_STUDIO_ASR_TOKEN: the speech machine refuses to "
            "start without a shared secret.")
    # Fetch and load every configured model now, so the first request is
    # not the slow one.
    for lang in LANGS:
        fetch_model.ensure(lang)
        transcribe._recognizer(lang)
    print(f"Speech machine ready on port {PORT} "
          f"({transcribe.PROVIDER}, {', '.join(LANGS)})", flush=True)
    uvicorn.run(app,
                host=os.environ.get("CLIPVAULT_STUDIO_ASR_HOST", "0.0.0.0"),
                port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
