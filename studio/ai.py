"""The one place that talks to an AI service. Bring your own key.

The service and model are chosen on the dashboard's AI page (saved to
``ai.json`` in the data folder, which wins) or in ``.env``:

    CLIPVAULT_STUDIO_AI_PROVIDER   gemini | openai | xai | groq | openrouter |
                                   anthropic | ollama | custom | ... (PROVIDERS)
    CLIPVAULT_STUDIO_AI_MODELS     model ids, comma separated, tried in order
    CLIPVAULT_STUDIO_AI_KEY        your key (or ..._AI_KEY_FILE, a file holding it)
    CLIPVAULT_STUDIO_AI_BASE_URL   for "custom" (any OpenAI-chat service), or override

Every service is asked for the same thing -- JSON following a small schema.
Gemini takes the schema natively; chat services are told the schema in the
prompt and asked for a JSON object, which any chat model can do. Answers are
read leniently (code fences, a sentence around the JSON, a trailing comma)
because a discarded answer still cost tokens and still leaves the user
fixing clips by hand.

Two optional senses, both degrading to "it did not look/listen" rather than
an error: one picture (`see`, how the webcam is found) and, on Gemini only,
sound (`hear`, `word_times`) for exact cuts/captions. These extra .env
settings apply only while the service in use is the one .env names:

    CLIPVAULT_STUDIO_AI_AUDIO_MODELS   models that listen (default: usual models)
    CLIPVAULT_STUDIO_AI_FIX_MODELS     cheaper models for proofreading captions
    CLIPVAULT_STUDIO_AI_FIX_THINKING   Gemini thinking budget/level for those
    CLIPVAULT_STUDIO_AI_TIMING_MODEL   Gemini word-timing model (off when empty)

Key handling: the key is read from the dashboard file or the environment,
sent only to the chosen service in its documented header, never returned to
the browser (only whether one exists, plus its last four characters), never
written anywhere except ``ai.json`` with owner-only permissions, and scrubbed
out of error text before that text is shown or logged.
"""
import base64
import hashlib
import json
import os
import re
import threading

import httpx

from . import config

# name -> (label shown on the pages, address, how it is spoken to,
#          where to get a key, an example model id -- usually blank:
#          model ids are detected live from the service, never hardcoded,
#          because a written-down id is a retired id waiting to happen)
# Adding a provider that speaks the OpenAI chat format is one row here.
PROVIDERS = {
    "gemini": ("Gemini", "https://generativelanguage.googleapis.com/v1beta/models", "gemini", "https://aistudio.google.com/apikey", ""),
    "openai": ("OpenAI", "https://api.openai.com/v1", "openai", "https://platform.openai.com/api-keys", ""),
    "xai": ("Grok", "https://api.x.ai/v1", "openai", "https://console.x.ai", ""),
    "groq": ("Groq", "https://api.groq.com/openai/v1", "openai", "https://console.groq.com/keys", ""),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1", "openai", "https://openrouter.ai/keys", ""),
    "anthropic": ("Claude", "https://api.anthropic.com/v1", "anthropic", "https://console.anthropic.com", ""),
    "deepseek": ("DeepSeek", "https://api.deepseek.com/v1", "openai", "https://platform.deepseek.com/api_keys", ""),
    "mistral": ("Mistral", "https://api.mistral.ai/v1", "openai", "https://console.mistral.ai/api-keys", ""),
    "together": ("Together AI", "https://api.together.xyz/v1", "openai", "https://api.together.ai/settings/api-keys", ""),
    "fireworks": ("Fireworks AI", "https://api.fireworks.ai/inference/v1", "openai", "https://fireworks.ai/account/api-keys", ""),
    "cerebras": ("Cerebras", "https://api.cerebras.ai/v1", "openai", "https://cloud.cerebras.ai", ""),
    "nvidia": ("NVIDIA", "https://integrate.api.nvidia.com/v1", "openai", "https://build.nvidia.com", ""),
    "moonshot": ("Moonshot (Kimi)", "https://api.moonshot.ai/v1", "openai", "https://platform.moonshot.ai/console/api-keys", ""),
    "qwen": ("Qwen (Alibaba)", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "openai", "https://bailian.console.alibabacloud.com", ""),
    "lmstudio": ("LM Studio (on this machine)", "http://127.0.0.1:1234/v1", "openai", "https://lmstudio.ai", ""),
    "ollama": ("Ollama (on this machine)", "http://127.0.0.1:11434/v1", "openai", "https://ollama.com", "llama3.1"),
    "custom": ("Custom (OpenAI-compatible)", "", "openai", "", ""),
}
ALIASES = {"google": "gemini", "grok": "xai", "claude": "anthropic", "local": "ollama"}
NO_KEY = {"ollama", "lmstudio", "custom"}       # a model on your own machine needs no key

# Room for a model answering about one picture. The visible answer is one
# short line, but a thinking model may spend a few hundred tokens first; a
# limit set just above the visible answer would cut the answer off entirely.
SEE_TOKENS = 3000


def _canonical(provider_id) -> str:
    name = str(provider_id or "").strip().lower()
    return ALIASES.get(name, name)


# ------------------------------------------------------------------ settings in use
_lock = threading.Lock()
_saved = {"at": None, "data": {}}


def _file():
    return config.DATA_DIR / "ai.json"


def _from_dashboard() -> dict:
    """What was saved from the dashboard, re-read only when the file changes."""
    path = _file()
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        stamp = 0
    if _saved["at"] != stamp:
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if stamp else {}
        except (OSError, ValueError):
            data = {}
        _saved.update(at=stamp, data=data if isinstance(data, dict) else {})
    return _saved["data"]


def current() -> dict:
    """Provider, models, address and key: dashboard first, else .env."""
    saved = _from_dashboard()
    from_dashboard = bool(saved.get("provider"))
    if from_dashboard:
        models_saved = saved.get("models")
        # A hand-edited/corrupt file must not turn "a,b" into ['a', ',', 'b'].
        models = list(models_saved) if isinstance(models_saved, list) else list(config.AI_MODELS)
        return {"provider": _canonical(saved.get("provider")),
                "models": models,
                "base_url": str(saved.get("base_url") or "").rstrip("/"),
                "key": str(saved["key"]) if "key" in saved else config.ai_key()}
    return {"provider": _canonical(config.AI_PROVIDER),
            "models": list(config.AI_MODELS),
            "base_url": config.AI_BASE_URL.rstrip("/"),
            "key": config.ai_key()}


def provider() -> str:
    return current()["provider"]


def models() -> list:
    return current()["models"]


def key() -> str:
    return current()["key"]


def label() -> str:
    return PROVIDERS.get(provider(), ("",))[0]


def base_url() -> str:
    settings = current()
    return settings["base_url"] or PROVIDERS.get(settings["provider"], ("", ""))[1]


def ready() -> bool:
    settings = current()
    return bool(settings["provider"] in PROVIDERS and settings["models"] and base_url()
                and (settings["key"] or settings["provider"] in NO_KEY))


def public() -> dict:
    """What the settings page may see: never the key itself, only that there
    is one and its last four characters so the owner can tell which it is."""
    settings = current()
    secret = settings["key"]
    return {"provider": settings["provider"], "models": settings["models"],
            "base_url": settings["base_url"], "has_key": bool(secret),
            "key_hint": secret[-4:] if len(secret) >= 12 else "",
            "ready": ready(), "label": label(),
            "saved_here": bool(_from_dashboard().get("provider")),
            "providers": [{"id": name, "label": row[0], "address": row[1],
                           "needs_key": name not in NO_KEY,
                           "key_url": row[3], "example": row[4]}
                          for name, row in PROVIDERS.items()]}


def _write_saved(payload: dict) -> None:
    """Atomically replace ai.json, owner-only (it may hold the key)."""
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload), encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)       # the key is only for whoever runs the server
    except OSError:
        pass
    temporary.replace(path)
    _saved["at"] = None


def save(provider_id: str, model_ids, address: str = "", new_key=None) -> dict:
    """Save the dashboard's choice. ``new_key`` None keeps the existing key
    (the page never has it to send back); an empty string removes it."""
    chosen = _canonical(provider_id)
    if chosen not in PROVIDERS:
        raise ValueError("Choose one of the AI services in the list.")
    if isinstance(model_ids, str):
        model_ids = model_ids.split(",")
    chosen_models = [str(m).strip()[:120] for m in (model_ids or []) if str(m).strip()][:5]
    if not chosen_models:
        raise ValueError("Enter the model to use.")
    if any(not re.fullmatch(r"[\w.\-:/@]+", m) for m in chosen_models):
        raise ValueError("A model id has letters, digits and . - : / only.")
    address = str(address or "").strip().rstrip("/")[:300]
    if address and not re.fullmatch(r"https?://[^\s]+", address):
        raise ValueError("The address has to start with http:// or https://")
    if chosen == "custom" and not address:
        raise ValueError("A custom service needs its address, for example http://127.0.0.1:1234/v1")
    previous = current()
    secret = (previous["key"] if new_key is None and previous["provider"] == chosen
              else str(new_key or "").strip()[:400])
    if not secret and chosen not in NO_KEY:
        raise ValueError("Paste the key for this service.")
    with _lock:
        _write_saved({"provider": chosen, "models": chosen_models,
                      "base_url": address, "key": secret})
    return public()


def remove_key() -> dict:
    """Forget the key. Service and model stay chosen; an empty key is saved
    so a key in .env is not silently used either."""
    settings = current()
    with _lock:
        _write_saved({"provider": settings["provider"], "models": settings["models"],
                      "base_url": settings["base_url"], "key": ""})
        _checked.clear()
        _listed.clear()
    clear_problem()
    return public()


# ------------------------------------------------------------------ discovering models
_listed: dict = {}           # (provider, address, hashed key) -> (when, model ids)
LIST_FOR = 3600              # a live list is reused for an hour, then asked again


def list_models(provider_id=None, address=None, with_key=None) -> list:
    """Model ids a service offers right now, so the settings page can offer
    a list. Detected live from the service (its /models address) with the
    key in use -- no model id is hardcoded here, so a provider retiring a
    model cannot strand anyone on a dead default."""
    return list_models_detailed(provider_id, address, with_key)["models"]


def list_models_detailed(provider_id=None, address=None, with_key=None) -> dict:
    """As list_models, plus where the list came from: "live" (just asked),
    "cache" (asked within the hour) or "stale" (the service could not be
    reached, so the last list it gave is offered instead of an error).
    With no earlier list a failure still raises, and the page then lets the
    model be typed -- saved settings are never touched either way."""
    import time
    settings = current()
    chosen = _canonical(provider_id or settings["provider"])
    if chosen not in PROVIDERS:
        raise ValueError("Choose one of the AI services in the list.")
    secret = str(with_key or "").strip() or (settings["key"] if settings["provider"] == chosen else "")
    base = (str(address or "").strip().rstrip("/")
            or (settings["base_url"] if settings["provider"] == chosen else "")
            or PROVIDERS[chosen][1])
    if not base:
        raise ValueError("Enter the service's address first.")
    # The key itself is never the cache key, only its fingerprint.
    mark = (chosen, base, hashlib.sha256(secret.encode()).hexdigest())
    cached = _listed.get(mark)
    if cached and time.time() - cached[0] < LIST_FOR:
        return {"models": list(cached[1]), "source": "cache"}
    try:
        found = _fetch_models(chosen, base, secret)
    except Exception:
        if cached:
            return {"models": list(cached[1]), "source": "stale"}
        raise
    _listed[mark] = (time.time(), list(found))
    return {"models": found, "source": "live"}


def _fetch_models(chosen: str, base: str, secret: str) -> list:
    """One live ask of a service's model list, text models only, best first."""
    how = PROVIDERS[chosen][2]
    if how == "gemini":
        reply = httpx.get(base, params={"pageSize": 200},
                          headers={"x-goog-api-key": secret}, timeout=10)
    elif how == "anthropic":
        reply = httpx.get(f"{base}/models", params={"limit": 200}, timeout=20,
                          headers={"x-api-key": secret, "anthropic-version": "2023-06-01"})
    else:
        reply = httpx.get(f"{base}/models", timeout=20,
                          headers={"Authorization": f"Bearer {secret}"} if secret else {})
    if reply.status_code != 200:
        raise AIError(f"HTTP {reply.status_code} {reply.text[:200].replace(secret or chr(0), '<key>')}")
    data = reply.json()
    free = set()                 # ids the service itself prices at nothing
    if how == "gemini":
        found = []
        for row in data.get("models", []):
            if "generateContent" not in (row.get("supportedGenerationMethods") or []):
                continue
            model_id = row.get("name", "").split("/")[-1]
            lowered = model_id.lower()
            if model_id and lowered != "aqa" and not any(
                    tag in lowered for tag in ("-tts", "-image", "imagen-", "veo-",
                                               "lyria-", "embedding")):
                found.append(model_id)
    else:
        rows = data if isinstance(data, list) else data.get("data", [])
        found = []
        for row in rows:
            if not isinstance(row, dict) or row.get("active") is False:
                continue         # some services list switched-off models too
            model_id = str(row.get("id") or "")
            if not model_id:
                continue
            found.append(model_id)
            pricing = row.get("pricing") or {}
            try:
                if float(pricing.get("prompt") or 0) == 0 and float(pricing.get("completion") or 0) == 0 \
                        and pricing:
                    free.add(model_id)
            except (TypeError, ValueError):
                pass
    # Free models first (where the service says so), then the usual order.
    found = sorted({m for m in found if m and _writes_text(m)},
                   key=lambda m: (m not in free, _rank(m)))[:400]
    return _usable(found, base, secret) if how == "gemini" and secret else found

_checked: dict = {}          # (address, hashed key) -> (when, models that answered)
CHECK_FOR = 3600
CHECK_WAIT = 6               # seconds the page waits for models to answer


def _usable(found: list, base: str, k: str) -> list:
    """Only the listed Gemini models this key can actually use.

    Google lists retired, paid-only and wrong-kind models alongside usable
    ones. Each is asked for a single word; those that answer, or are merely
    busy, are offered. Results are cached per (address, key) for an hour so
    a page visit does not ask again -- the key itself is never the cache key.
    """
    import time
    from concurrent.futures import ThreadPoolExecutor, wait
    mark = (base, hashlib.sha256(k.encode()).hexdigest())
    cached = _checked.get(mark)
    if cached and time.time() - cached[0] < CHECK_FOR:
        return cached[1]

    def ask(model_id):
        try:
            reply = _post(f"{base}/{_gem(model_id)}:generateContent",
                          {"contents": [{"parts": [{"text": "ok"}]}],
                           "generationConfig": {"maxOutputTokens": 1}},
                          {"x-goog-api-key": k}, _deadline(CHECK_WAIT, CHECK_WAIT))
            return reply.status_code
        except (httpx.HTTPError, AIError):
            return 0                     # slow is not proof it cannot be used

    pool = ThreadPoolExecutor(32)
    asked = [pool.submit(ask, m) for m in found[:60]]
    done = wait(asked, timeout=CHECK_WAIT).done
    pool.shutdown(wait=False, cancel_futures=True)   # stragglers are not waited for
    codes = [future.result() if future in done else 0 for future in asked]
    good = [m for m, code in zip(found, codes) if code == 200]
    busy = [m for m, code in zip(found, codes) if code == 0 or code >= 500]
    if not good and not busy and 429 in codes:
        raise AIError("HTTP 429 The key has hit its limit for now.")
    offered = good + busy
    _checked[mark] = (time.time(), offered)
    return offered


# Listed models that cannot write the text asked for (speech, pictures,
# video, embeddings, safety checks...): left out so nobody picks one.
_NOT_TEXT = ("whisper", "tts", "transcribe", "speech", "audio", "realtime", "dall-e", "image", "imagen", "veo-", "sora",
             "lyria", "banana", "robotics", "embed", "moderation", "guard", "rerank", "babbage", "davinci", "-search", "computer-use", "aqa")


def _writes_text(model_id: str) -> bool:
    lowered = model_id.lower()
    return not any(tag in lowered for tag in _NOT_TEXT)


def _rank(model_id: str):
    """Offer order: finished before preview/experimental, fast/inexpensive
    kinds first (what clipping needs), newer versions before older."""
    lowered = model_id.lower()
    parts = set(re.split(r"[-_/:.@\s]+", lowered))   # whole parts: "gemini" is not "mini"
    unfinished = bool(parts & {"preview", "exp", "experimental", "beta", "alpha"})
    if "flash-lite" in lowered or parts & {"mini", "haiku", "nano", "small", "instant", "lite", "8b"}:
        cheap = 0
    elif parts & {"flash", "fast", "turbo"}:
        cheap = 1
    else:
        cheap = 2
    numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", lowered)[:2]] or [0.0]
    return (unfinished, cheap, [-n for n in numbers], lowered)


def recommended(found: list) -> str:
    """The model to suggest from a service's list: the first in offer order."""
    return found[0] if found else ""


def test() -> dict:
    """One tiny request with the settings in use, proving key/address/model."""
    chosen_models = models()
    if not ready():
        raise ValueError("Save a service, a model and a key first.")
    import time
    for attempt in (1, 2):
        try:
            out, sent, wrote = call(
                chosen_models[0],
                'Answer with a JSON array that holds the single string "ok".',
                {"type": "ARRAY", "items": {"type": "STRING"}})
            break
        except Exception as error:
            if is_busy(error):
                if attempt == 1:
                    time.sleep(2)
                    continue
                clear_problem()          # it answered: key fine, model busy
                return {"ok": True, "busy": True, "model": chosen_models[0],
                        "tokens": 0, "answer": ""}
            note_problem(error)          # the dashboard warning says why
            raise
    clear_problem()
    return {"ok": True, "model": chosen_models[0],
            "tokens": sent + wrote, "answer": str(out)[:80]}


# ------------------------------------------------------------------ failures, in plain words
class AIError(RuntimeError):
    """A failed AI call. ``wait`` is how long the service asked us to wait
    (Retry-After / Gemini retryDelay); ``daily`` means the limit is for the
    whole day, so waiting a minute will not help."""

    def __init__(self, message, wait=None, daily=False):
        super().__init__(message)
        self.wait = wait
        self.daily = daily


class Unreadable(AIError):
    """The AI answered (tokens count) but the answer cannot be used:
    cut off, blocked, or broken."""

    def __init__(self, message, sent=0, wrote=0):
        super().__init__(message)
        self.sent, self.wrote = sent, wrote


problem = {"text": "", "at": 0.0}        # why the AI last failed, for the dashboard


class Busy(RuntimeError):
    """The local AI was busy with other live streams for the whole wait.
    Not a fault: that check is skipped, with no dashboard warning."""


# Ollama answers only as many questions at once as it has slots; sending more
# just queues inside Ollama until the live timeout cuts them off, looking
# like "couldn't reach Ollama". Live questions therefore wait for a slot
# here, and one that cannot get a slot in time is skipped, not failed.
_local_gate = threading.BoundedSemaphore(config.LOCAL_AI_SLOTS)


def is_busy(e) -> bool:
    """The service is overloaded/down for the moment (HTTP 5xx): setup is fine."""
    return bool(re.search(r"\bHTTP 5\d\d\b", str(e)))


def explain(e, about: str = "") -> str:
    """What went wrong, in words the owner can act on ("" when unknown)."""
    if isinstance(e, Busy):
        return ""
    text, lowered = str(e), str(e).lower()
    who = _canonical(about) if about else provider()
    service = PROVIDERS.get(who, ("The AI service",))[0]
    if who == "ollama" and isinstance(e, httpx.ReadTimeout):
        # Reached and answering, just too slow for this much work at once.
        return ("Ollama is running but answers too slowly for this many recordings at once. Record fewer streams, "
                "pick a smaller model on the AI page, or allow a longer wait (CLIPVAULT_STUDIO_LIVE_AI_TIMEOUT).")
    name = (models() or ["?"])[0]
    status_match = re.match(r"HTTP (\d{3})\b", text)
    status = status_match.group(1) if status_match else ""
    if is_busy(e):
        return f"{service} is very busy right now. Try again in a minute, or pick another model."
    if status in ("401", "403") or any(
            phrase in lowered for phrase in
            ("api key", "api_key", "unauthorized", "permission")):
        return f"{service} refused the key. Paste a working key on the AI page."
    # A complaint about one request setting is not a retired model.
    refused_setting = bool(re.search(
        r"\b(temperature|top_p|top_k|max_tokens|stop_sequences|response_format|tool_choice|"
        r"frequency_penalty|presence_penalty|thinking)\b", lowered))
    if not refused_setting and any(
            phrase in lowered for phrase in
            ("no longer available", "deprecated", "retired", "discontinued")):
        return (f"{service} has retired \"{name}\" (or it isn't available to new keys). "
                "Open the AI page, press Find models and pick a newer model.")
    # Only a 404 about a model means the model is unknown; a 400 "API key not
    # found" or a stray 404 inside another message must not be reported so.
    if ((status == "404" and "model" in lowered)
            or (not status and any(phrase in text or phrase in lowered for phrase in
                                   ("404", "not found", "does not exist",
                                    "unknown model", "not_found")))
            or (status and "is not found for api version" in lowered)):
        return (f"{service} doesn't know the model \"{name}\". "
                "Open the AI page, press Find models and pick one from the list.")
    if "429" in text or any(phrase in lowered for phrase in
                             ("quota", "rate limit", "exhausted")):
        return (f"{service} says the key has hit its limit or has no credit left. "
                f"Check the account with {service}, or try again later.")
    if any(phrase in lowered for phrase in
           ("connect", "timed out", "timeout", "getaddrinfo", "refused", "nodename",
            "servname", "nameresolutionerror", "name resolution")):
        return (f"ClipVault Studio couldn't reach {service}. Check the internet connection"
                + (" and that Ollama is running." if who == "ollama" else "."))
    return ""


def note_problem(e):
    import time
    why = explain(e)
    if why:
        problem.update(text=why, at=time.time())


def clear_problem():
    problem.update(text="", at=0.0)


def asked_wait(r) -> float | None:
    """Seconds the service asked us to wait, or None when it did not say."""
    try:
        header = (r.headers.get("retry-after") or "").strip()
        if header:
            return max(0.0, float(header))
    except (ValueError, AttributeError):
        pass
    match = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', getattr(r, "text", "") or "")
    return float(match.group(1)) if match else None


def _fail(r, model):
    """Raise for a non-200 reply, with the key scrubbed from the text."""
    text = r.text[:300].replace(key() or "\0", "<key>")
    limited = r.status_code in (429, 503)
    raise AIError(f"HTTP {r.status_code} {text}",
                  wait=asked_wait(r) if limited else None,
                  daily=limited and bool(re.search(r"PerDay|per day|daily", r.text or "", re.I)))


# ------------------------------------------------------------------ one total deadline
# httpx's timeout bounds each socket operation separately, so a service
# that drips one chunk just inside the read timeout can hold a call far
# past the budget the caller asked for -- and every retry (a refused
# optional setting, a schema-less re-ask) used to start a fresh full
# timeout, multiplying a 45s live budget several times over. Every AI
# answer is therefore streamed against ONE monotonic deadline shared by
# all attempts of that call, and capped: an answer is JSON, not a film.
_MAX_ANSWER = 16_000_000


class _Answer:
    """The parts of an httpx reply the callers use, already read."""

    def __init__(self, status_code, headers, text):
        self.status_code, self.headers, self.text = status_code, headers, text

    def json(self):
        return json.loads(self.text)


def _post(url, body, headers, deadline):
    """POST ``body`` as JSON, answer fully read by ``deadline``
    (monotonic) or httpx.ReadTimeout. The per-operation timeout handed
    to httpx is whatever budget remains, so connect/write/read each
    shrink as the deadline approaches instead of restarting."""
    import time
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise httpx.ReadTimeout("The AI service took too long to answer.")
    with httpx.stream("POST", url, json=body, headers=headers,
                      timeout=remaining) as reply:
        pieces, got = [], 0
        for chunk in reply.iter_bytes(65536):
            if time.monotonic() > deadline:
                raise httpx.ReadTimeout("The AI service took too long to answer.")
            pieces.append(chunk)
            got += len(chunk)
            if got > _MAX_ANSWER:
                raise AIError("The AI service sent an unexpectedly large answer.")
        return _Answer(reply.status_code, reply.headers,
                       b"".join(pieces).decode("utf-8", "replace"))


def _deadline(timeout, default):
    import time
    return time.monotonic() + (timeout or default)


# ------------------------------------------------------------------ reading JSON answers
def _json_schema(s):
    """Gemini's schema spelling (ARRAY, OBJECT...) as ordinary JSON Schema."""
    if isinstance(s, dict):
        return {name: (value.lower() if name == "type" and isinstance(value, str)
                       else _json_schema(value)) for name, value in s.items()}
    if isinstance(s, list):
        return [_json_schema(item) for item in s]
    return s


def _wrapped(prompt, schema):
    return (prompt + "\n\nAnswer with JSON only, no other text and no code fences: one object with a single key "
            "\"items\", whose value follows this JSON Schema:\n" + json.dumps(_json_schema(schema)))


def _json_chunks(text: str):
    """Every balanced {...} or [...] in the text, in order (string-aware)."""
    chunks, depth, start, in_string, escaped = [], 0, None, False, False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            if depth == 0:
                start = index
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0 and start is not None:
                chunks.append(text[start:index + 1])
                start = None
            elif depth < 0:
                depth = 0
    return chunks


def _loads(text):
    """json.loads, forgiving one common slip: a trailing comma."""
    try:
        return json.loads(text)
    except ValueError:
        repaired = re.sub(r",\s*([}\]])", r"\1", text)
        if repaired == text:
            raise
        return json.loads(repaired)


def _parse(text):
    """The JSON in an answer, even wrapped in a fence or a sentence.

    Models put a sentence in front, a second object after, or forget a comma.
    The JSON is looked for inside the answer rather than demanded of it --
    the tokens were spent either way, and discarding a usable pick is what
    sends the user back to fixing clips by hand.
    """
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    try:
        out = _loads(text)
    except ValueError:
        out = None
        for chunk in _json_chunks(text):
            try:
                out = _loads(chunk)
                break
            except ValueError:
                continue
        if out is None:
            match = re.search(r"[\[{].*[\]}]", text, re.S)
            if not match:
                raise AIError("The AI did not answer with JSON.")
            try:
                out = _loads(match.group(0))
            except ValueError:
                raise AIError("The AI did not answer with JSON.")
    if isinstance(out, dict) and "items" in out:
        out = out["items"]
    return out


# ------------------------------------------------------------------ one call
def call(model: str, prompt: str, schema: dict, timeout: float | None = None,
         temperature: float = 0.4, images=None, thinking: str = ""):
    """Ask one model: (parsed JSON answer, tokens sent, tokens written).

    ``timeout`` bounds one answer (live passes a short one). ``images`` are
    (bytes, type) pictures for models that can look. ``thinking`` is Gemini
    only (a number is a budget, a word a level) and omitted elsewhere.
    """
    how = PROVIDERS[provider()][2]
    if how == "gemini":
        return _gemini(model, prompt, schema, timeout, temperature,
                       images=images, thinking=thinking)
    return {"openai": _openai, "anthropic": _anthropic}[how](
        model, prompt, schema, timeout, temperature, images=images)


# ------------------------------------------------------------------ Gemini-only senses
def _env_list(name: str) -> list:
    return [item.strip() for item in os.environ.get(name, "").split(",") if item.strip()]


def _env_is_current() -> bool:
    """Extra .env model settings belong to the service .env names; once
    another is picked on the dashboard they no longer apply."""
    return provider() == _canonical(config.AI_PROVIDER)


def can_hear() -> bool:
    """Can the AI in use listen to audio? Only Gemini can."""
    return ready() and provider() == "gemini"


def audio_models() -> list:
    """Models that listen, else the usual ones. Empty when it cannot hear."""
    if not can_hear():
        return []
    return (_env_list("CLIPVAULT_STUDIO_AI_AUDIO_MODELS") if _env_is_current() else []) or models()


def fix_models() -> list:
    """Models for small jobs like proofreading captions, else the usual ones."""
    return (_env_list("CLIPVAULT_STUDIO_AI_FIX_MODELS") if _env_is_current() else []) or models()


def fix_thinking() -> str:
    """Gemini thinking for those small jobs; nothing for other services."""
    if provider() == "gemini" and _env_is_current():
        return os.environ.get("CLIPVAULT_STUDIO_AI_FIX_THINKING", "").strip()
    return ""


def timing_model() -> str:
    """Gemini's per-word timing model, or "" when not in use."""
    if can_hear() and _env_is_current():
        return os.environ.get("CLIPVAULT_STUDIO_AI_TIMING_MODEL", "").strip()
    return ""


def hear(model: str, prompt: str, audio: tuple, schema: dict,
         timeout: float | None = None, temperature: float = 0.4):
    """Ask a Gemini model about sound (bytes, type), or None when the service
    in use cannot listen (the local transcript is then used as it is)."""
    if not can_hear() or not audio:
        return None
    return _gemini(model, prompt, schema, timeout, temperature, audio=audio)


def word_times(audio: tuple, lang: str = "", timeout: float = 180):
    """Each word with start/end from Gemini's timing model:
    ([{"w", "s", "e"}], tokens sent, tokens written), or None."""
    model = timing_model()
    if not model or not audio:
        return None
    transcription = {"mode": {"type": "verbatim", "timestamp_granularities": ["word"]}}
    if re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]{2})?", lang or ""):
        transcription["language_codes"] = [lang]
    body = {"model": "models/" + _gem(model),
            "generation_config": {"transcription_config": transcription},
            "input": [{"type": "audio",
                       "data": base64.b64encode(audio[0]).decode(),
                       "mime_type": audio[1]}]}
    url = (os.environ.get("CLIPVAULT_STUDIO_AI_INTERACTIONS", "").strip()
           or base_url().rsplit("/models", 1)[0] + "/interactions")
    reply = _post(url, body, {"x-goog-api-key": key()}, _deadline(timeout, 180))
    if reply.status_code != 200:
        _fail(reply, model)
    data = reply.json()
    usage = data.get("usage") or {}
    sent = int(usage.get("total_input_tokens") or 0)
    wrote = int(usage.get("total_output_tokens") or 0) + int(usage.get("total_thought_tokens") or 0)

    def seconds(value):
        return float(str(value or "0").rstrip("s") or 0)

    words = [{"w": re.sub(r"[\x00-\x1f\x7f]+", " ", str(item.get("text") or "")).strip()[:60],
              "s": round(seconds(item.get("start_offset")), 2),
              "e": round(seconds(item.get("end_offset")), 2)}
             for step in data.get("steps") or []
             for part in step.get("content") or []
             for item in part.get("annotations") or []
             if item.get("type") == "word_info" and str(item.get("text") or "").strip()]
    return words, sent, wrote


def _gemini_text(data):
    """Text in a Gemini answer, or "" when there is none (safety block, or
    cut off before it began: no candidates/content/parts)."""
    candidates = data.get("candidates") or []
    if not candidates:
        return ""
    parts = (candidates[0].get("content") or {}).get("parts") or []
    return "".join(part.get("text", "") for part in parts)


def see(prompt: str, image: bytes, timeout: float | None = None) -> tuple[str, int, int]:
    """Ask one model about one JPEG picture: (text, tokens in, tokens out).

    A service/model that cannot look simply answers empty or unintelligibly
    and the caller carries on without it -- that is not an error here.
    """
    if not ready() or not image or not models():
        return "", 0, 0
    model = models()[0]
    encoded = base64.b64encode(image).decode()
    how = PROVIDERS[provider()][2]
    if how == "gemini":
        body = {"contents": [{"role": "user", "parts": [
            {"text": prompt},
            {"inline_data": {"mimeType": "image/jpeg", "data": encoded}}]}]}
        reply = _post(f"{base_url()}/{_gem(model)}:generateContent", body,
                      {"x-goog-api-key": key()}, _deadline(timeout, 120))
        if reply.status_code != 200:
            _fail(reply, model)
        data = reply.json()
        usage = data.get("usageMetadata", {})
        sent = int(usage.get("promptTokenCount") or 0)
        return _gemini_text(data), sent, max(0, int(usage.get("totalTokenCount") or 0) - sent)
    if how == "anthropic":
        body = {"model": model, "max_tokens": SEE_TOKENS,
                "messages": [{"role": "user", "content": [
                    {"type": "image",
                     "source": {"type": "base64", "media_type": "image/jpeg", "data": encoded}},
                    {"type": "text", "text": prompt}]}]}
        reply = _post(f"{base_url()}/messages", body,
                      {"x-api-key": key(), "anthropic-version": "2023-06-01"},
                      _deadline(timeout, 120))
        if reply.status_code != 200:
            _fail(reply, model)
        data = reply.json()
        text = "".join(part.get("text", "") for part in data.get("content") or []
                       if part.get("type") == "text")
        usage = data.get("usage") or {}
        return text, int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
    headers = {"Authorization": f"Bearer {key()}"} if key() else {}
    body = {"model": model, "stream": False,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url",
                 "image_url": {"url": "data:image/jpeg;base64," + encoded}}]}]}
    reply = _post(f"{base_url()}/chat/completions", body, headers,
                  _deadline(timeout, 120))
    if reply.status_code != 200:
        _fail(reply, model)
    data = _openai_body(reply)
    choices = data.get("choices") or []
    text = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
    usage = data.get("usage") or {}
    return text, int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)


# ------------------------------------------------------------------ Gemini wire format
def _gem(model: str) -> str:
    """Bare model id: the address already ends in /models."""
    return model.removeprefix("models/")


def _media_parts(images=None, audio=None) -> list:
    """Pictures and sound as Gemini parts, in order, before the words."""
    parts = [{"inlineData": {"mimeType": kind, "data": base64.b64encode(raw).decode()}}
             for raw, kind in (images or [])]
    if audio:
        parts.append({"inlineData": {"mimeType": audio[1],
                                     "data": base64.b64encode(audio[0]).decode()}})
    return parts


def _gemini(model, prompt, schema, timeout=None, temperature=0.4,
            images=None, audio=None, thinking=""):
    url = f"{base_url()}/{_gem(model)}:generateContent"
    headers = {"x-goog-api-key": key()}
    media = _media_parts(images, audio)
    generation = {"temperature": temperature, "responseMimeType": "application/json",
                  "responseSchema": schema}
    if thinking:                 # number = thinking budget, word = thinking level
        generation["thinkingConfig"] = (
            {"thinkingBudget": int(thinking)} if str(thinking).isdigit()
            else {"thinkingLevel": str(thinking)})
    body = {"contents": [{"role": "user", "parts": media + [{"text": prompt}]}],
            "generationConfig": generation}
    deadline = _deadline(timeout, 120)
    reply = _post(url, body, headers, deadline)
    used_plain = False
    if (reply.status_code in (400, 422)
            and "api key" not in reply.text.lower()
            and "api_key" not in reply.text.lower()):
        # Some listed models (e.g. Gemma) do generateContent without a schema:
        # ask again with the schema spelled out in the prompt instead.
        plain = {"contents": [{"role": "user",
                               "parts": media + [{"text": _wrapped(prompt, schema)}]}]}
        reply = _post(url, plain, headers, deadline)
        used_plain = True
    if reply.status_code != 200:
        _fail(reply, model)
    data = reply.json()
    usage = data.get("usageMetadata", {})
    sent = int(usage.get("promptTokenCount") or 0)
    wrote = max(0, int(usage.get("totalTokenCount") or 0) - sent)   # incl. thinking
    try:
        text = "".join(part.get("text", "")
                       for part in data["candidates"][0]["content"]["parts"])
        parsed = _parse(text) if used_plain else json.loads(text)
    except (KeyError, IndexError, TypeError, ValueError, AIError) as error:
        raise Unreadable("The AI's answer could not be read.", sent, wrote) from error
    return parsed, sent, wrote


def _content_text(content) -> str:
    """The text of an answer, whether it arrived as one string or as a
    list of parts (some OpenAI-compatible servers answer that way)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text") or part.get("content") or "")
                       for part in content if isinstance(part, dict))
    return ""


def _token_count(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


# ------------------------------------------------------------------ OpenAI-compatible wire format
def _openai_body(r):
    """The answer whether plain JSON or an event stream arrived.

    Some compatible servers stream unless told otherwise, and a model may
    answer with a tool call whose arguments hold the JSON; both are read.
    """
    try:
        data = r.json()
    except ValueError:
        data = _from_events(r.text)
    for choice in data.get("choices") or []:
        message = choice.get("message") or {}
        if _content_text(message.get("content")).strip():
            continue
        for tool_call in message.get("tool_calls") or []:
            arguments = (tool_call.get("function") or {}).get("arguments")
            if arguments:
                message["content"] = arguments
                break
    return data


def _from_events(text: str) -> dict:
    """Read an answer out of a server-sent event stream."""
    pieces, usage, calls = [], {}, {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        chunk = line[5:].strip()
        if not chunk or chunk == "[DONE]":
            continue
        try:
            event = json.loads(chunk)
        except ValueError:
            continue
        usage = event.get("usage") or usage
        for choice in event.get("choices") or []:
            for piece in ((choice.get("message") or {}), (choice.get("delta") or {})):
                if piece.get("content"):
                    pieces.append(piece["content"])
                for tool_call in piece.get("tool_calls") or []:
                    index = tool_call.get("index", 0)
                    calls[index] = calls.get(index, "") + (
                        (tool_call.get("function") or {}).get("arguments") or "")
    message = {"content": "".join(pieces)}
    if not message["content"] and calls:
        message["content"] = "".join(calls.values())
    return {"choices": [{"message": message}], "usage": usage}


LOCAL_THINKERS = {"ollama", "lmstudio"}
LOCAL_ANSWER_TOKENS = 8192


def _without_thinking(text) -> str:
    """Answer without a local model's written-out <think>...</think>."""
    text = re.sub(r"(?is)<think>.*?</think>", "", str(text or ""))
    return re.sub(r"(?is)^.*</think>", "", text).strip()


def _openai(model, prompt, schema, timeout=None, temperature=0.4, images=None):
    headers = {"Authorization": f"Bearer {key()}"} if key() else {}
    content = _wrapped(prompt, schema)
    if images:
        content = [{"type": "text", "text": content}] + [
            {"type": "image_url",
             "image_url": {"url": f"data:{kind};base64," + base64.b64encode(raw).decode()}}
            for raw, kind in images]
    body = {"model": model, "messages": [{"role": "user", "content": content}],
            "stream": False}
    # Most services accept these extras; a few models refuse one, so they are
    # dropped one at a time on a refusal and the question asked again.
    extras = [{"temperature": temperature, "response_format": {"type": "json_object"}},
              {"response_format": {"type": "json_object"}}, {}]
    if provider() in LOCAL_THINKERS:
        # A local thinking model (Qwen 3, DeepSeek R1...) can spend its whole
        # allowance thinking and return nothing: thinking off, room to answer.
        room = {"max_tokens": LOCAL_ANSWER_TOKENS, "reasoning_effort": "none", "think": False}
        extras = [{**room, **extra} for extra in extras[:2]] + extras
    reply = None
    budget = timeout or 180
    # Only a live call (its own short timeout) waits for an Ollama slot; an
    # ordinary video never does.
    gated = provider() == "ollama" and timeout is not None
    if gated:
        import time
        # Wait only while enough time remains for the answer itself; starting
        # with less gets cut off halfway and slows every other stream.
        reserve = min(budget, config.LOCAL_AI_ANSWER_SECS)
        began = time.monotonic()
        if not _local_gate.acquire(timeout=max(budget - reserve, 0.01)):
            raise Busy("The AI on this machine was busy with other streams, so this check was skipped.")
        budget = max(budget - (time.monotonic() - began), reserve)
    deadline = _deadline(budget, 180)
    try:
        for extra in extras:
            reply = _post(f"{base_url()}/chat/completions",
                          {**body, **extra}, headers, deadline)
            if reply.status_code not in (400, 422):
                break
    finally:
        if gated:
            _local_gate.release()
    if reply.status_code != 200:
        _fail(reply, model)
    data = _openai_body(reply)
    usage = data.get("usage") or {}
    sent = _token_count(usage.get("prompt_tokens"))
    wrote = _token_count(usage.get("completion_tokens"))
    first = (data.get("choices") or [{}])[0]
    text = _without_thinking(_content_text((first.get("message") or {}).get("content")))
    if not text:
        if first.get("finish_reason") == "length":
            raise Unreadable(
                "The model ran out of room before it answered (it may be a model that thinks first). "
                "Choose a model that doesn't, such as qwen2.5 or llama3.1, on the AI page.",
                sent, wrote)
        raise Unreadable("The model sent back an empty answer.", sent, wrote)
    try:
        return _parse(text), sent, wrote
    except AIError as error:
        # It answered and the tokens were spent: say so, so the usage
        # record counts them instead of showing a free failure.
        raise Unreadable(str(error), sent, wrote) from error


# ------------------------------------------------------------------ Anthropic wire format
def _anthropic(model, prompt, schema, timeout=None, temperature=0.4, images=None):
    content = [{"type": "image",
                "source": {"type": "base64", "media_type": kind,
                           "data": base64.b64encode(raw).decode()}}
               for raw, kind in (images or [])]
    content.append({"type": "text", "text": _wrapped(prompt, schema)})
    body = {"model": model, "max_tokens": 8192,
            "messages": [{"role": "user", "content": content}]}
    reply = None
    deadline = _deadline(timeout, 180)
    # Some models refuse temperature; drop it on a refusal and ask again.
    for extra in ({"temperature": temperature}, {}):
        reply = _post(f"{base_url()}/messages", {**body, **extra},
                      {"x-api-key": key(), "anthropic-version": "2023-06-01"}, deadline)
        if reply.status_code not in (400, 422):
            break
    if reply.status_code != 200:
        _fail(reply, model)
    data = reply.json()
    text = "".join(str(block.get("text") or "") for block in data.get("content", [])
                   if isinstance(block, dict) and block.get("type") == "text")
    usage = data.get("usage") or {}
    sent, wrote = _token_count(usage.get("input_tokens")), _token_count(usage.get("output_tokens"))
    try:
        return _parse(text), sent, wrote
    except AIError as error:
        raise Unreadable(str(error), sent, wrote) from error
