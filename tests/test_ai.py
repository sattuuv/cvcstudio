"""The AI provider layer with the network stubbed out.

Each provider family (Gemini, the OpenAI-shaped services, Anthropic, custom
endpoints and Ollama) must be asked in its own dialect and have its answer
and token counts read back correctly, including retries when a model
refuses an optional setting. Also covered: model discovery, error wording,
empty answers, per-user usage accounting and Ollama's local slots.
"""
import json
import os
import sys
import tempfile
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-ai-")
os.environ["DATABASE_URL"] = ""
os.environ.update(CLIPVAULT_STUDIO_AI_PROVIDER="gemini",
    CLIPVAULT_STUDIO_AI_MODELS="model-a, model-b", CLIPVAULT_STUDIO_AI_KEY="test-key-123456",
    CLIPVAULT_STUDIO_AI_BASE_URL="")
sys.path.insert(0, ".")
from studio import ai, auth, brain, config, ctx, db, usage
db.init()
problems = []

def verify(label, condition, detail=""):
    status = "PASS " if condition else "FAIL "
    suffix = f"  {detail}" if detail and not condition else ""
    print(status + label + suffix)
    if not condition:
        problems.append(label)


class StubReply:

    def __init__(self, status, data):
        self.status_code, self._data, self.text = (status, data, json.dumps(data))

    def json(self):
        return self._data

    # ai._post streams answers against one total deadline; the stub
    # answers whole, in one piece.
    headers = {}

    def iter_bytes(self, chunk_size=None):
        yield self.text.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


CLIP_ANSWER = {"start": 1, "end": 20, "score": 80, "hook": "WOW", "title": "t", "description": "d",
    "hashtags": ["a"], "reason": "r"}
requests_seen = []

def stub_post(url, json=None, headers=None, timeout=None, **_k):
    requests_seen.append((url, json, headers or {}))
    if url.endswith(":generateContent"):
        return StubReply(200,
            {"candidates": [{"content": {"parts": [{"text": globals()["json_text"]([
            CLIP_ANSWER])}]}}], "usageMetadata": {"promptTokenCount": 100, "totalTokenCount": 130}})
    if url.endswith("/chat/completions"):
        if "temperature" in json:
            return StubReply(400, {"error": {"message": "temperature is not supported"}})
        return StubReply(200,
            {"choices": [{"message": {"content": '```json\n' + globals()["json_text"]({"items": [
            CLIP_ANSWER]}) + '\n```'}}], "usage": {"prompt_tokens": 90, "completion_tokens": 20}})
    if url.endswith("/messages"):
        if "temperature" in json:
            return StubReply(400, {"type": "error",
                "error": {"message": "`temperature` is deprecated for this model."}})
        return StubReply(200, {"content": [{"type": "text",
            "text": "Here you go: " + globals()["json_text"]({"items": [CLIP_ANSWER]})}],
            "usage": {"input_tokens": 70, "output_tokens": 10}})
    return StubReply(404, {})

def json_text(x):
    return json.dumps(x)


ai.httpx.post = stub_post
# Streamed answers (ai._post) delegate to whichever post stub is set.
ai.httpx.stream = lambda method, url, **k: ai.httpx.post(url, **k)

def select_provider(provider, base=""):
    config.AI_PROVIDER, config.AI_BASE_URL = (provider, base)
    requests_seen.clear()


select_provider("gemini")
answer, input_tokens, output_tokens = ai.call("model-a", "hello", brain.SCHEMA)

# Gemini first, then every OpenAI-shaped provider in turn.
verify("gemini: answer and tokens", answer == [CLIP_ANSWER] and (input_tokens,
    output_tokens) == (100, 30), str((answer, input_tokens, output_tokens)))
verify("gemini: key in the header, schema passed as is",
    requests_seen[0][2].get("x-goog-api-key") == "test-key-123456" and
    requests_seen[0][1]["generationConfig"]["responseSchema"] is brain.SCHEMA and
    requests_seen[0][0].endswith("/model-a:generateContent"))
for name, host_name in (("openai", "api.openai.com"), ("xai", "api.x.ai"), ("grok", "api.x.ai"),
    ("groq", "api.groq.com"), ("openrouter", "openrouter.ai")):
    select_provider(name)
    answer, input_tokens, output_tokens = ai.call("model-a", "hello", brain.SCHEMA)
    verify(f'{name}: answer unwrapped from a code fence, tokens read', answer == [CLIP_ANSWER] and
        (input_tokens, output_tokens) == (90, 20), str((answer, input_tokens, output_tokens)))
    verify(f'{name}: right address, key as a bearer token', host_name in requests_seen[0][0] and
        requests_seen[0][2].get("Authorization") == "Bearer test-key-123456")
verify("a refused extra setting is dropped and asked again", len(requests_seen) == 2 and
    "temperature" not in requests_seen[1][1])
verify("the schema is told in the prompt for chat models",
    '"type": "array"' in requests_seen[1][1]["messages"][0]["content"])
select_provider("anthropic")
answer, input_tokens, output_tokens = ai.call("model-a", "hello", brain.SCHEMA)

# Anthropic's own dialect and its refused-temperature retry.
verify("anthropic: answer found inside a sentence, tokens read", answer == [CLIP_ANSWER] and
    (input_tokens, output_tokens) == (70, 10), str((answer, input_tokens, output_tokens)))
verify("anthropic: key and version headers",
    requests_seen[0][2].get("x-api-key") == "test-key-123456" and
    "anthropic-version" in requests_seen[0][2])
verify("anthropic: a refused temperature is dropped and asked again", len(requests_seen) == 2 and
    "temperature" in requests_seen[0][1] and ("temperature" not in requests_seen[1][1]))
select_provider("custom", "http://127.0.0.1:1234/v1")
answer, _s, _w = ai.call("model-a", "hello", brain.SCHEMA)

# Custom endpoints, unknown providers and keyless Ollama.
verify("custom: uses the address from settings",
    requests_seen[0][0] == "http://127.0.0.1:1234/v1/chat/completions" and answer == [CLIP_ANSWER])
select_provider("custom")
verify("custom without an address is not ready", not ai.ready())
select_provider("nonsense")
verify("an unknown provider is not ready", not ai.ready())
select_provider("ollama")
os.environ["CLIPVAULT_STUDIO_AI_KEY"] = ""
config._kept.clear()
verify("ollama needs no key", ai.ready() and ai.label().startswith("Ollama"))
answer, _s, _w = ai.call("model-a", "hello", brain.SCHEMA)
verify("ollama: no key header is sent", "Authorization" not in requests_seen[0][2] and
    answer == [CLIP_ANSWER])
select_provider("gemini")
verify("gemini without a key is not ready", not ai.ready())
os.environ["CLIPVAULT_STUDIO_AI_KEY"] = "test-key-123456"
config._kept.clear()
first_user, _ = auth._create("ai-one@example.com", "One", password_hash="x")
second_user, _ = auth._create("ai-two@example.com", "Two", password_hash="x")
transcript_words = [{"w": f'word{index}', "s": index * 0.5,
    "e": index * 0.5 + 0.4} for index in range(120)]
with ctx.as_user(first_user.id):
    usage.set_context(None, "A test video")
    import numpy as np
    found_clips, find_info = brain.find_clips(transcript_words, np.zeros(60), 60.0, title="T",
        uploader="U")
    # End to end: a call lands in the caller's usage and nobody else's.
    verify("clips come back through the whole path", len(found_clips) == 1 and
        found_clips[0]["hook"] == "Wow" and (find_info["model"] == "model-a"), str((found_clips,
        find_info)))
    usage_summary = usage.summary({})
    verify("the call is in this user's usage", usage_summary["calls_total"] == 1 and
        usage_summary["tokens_total"] == 130 and
        (usage_summary["recent"][0]["where"] == "A test video"), str(usage_summary))
    verify("usage says which AI is set", usage_summary["ready"] and
        usage_summary["provider"] == "Gemini" and (usage_summary["model"] == "model-a"))
with ctx.as_user(second_user.id):
    verify("another user sees none of it", usage.summary({})["calls_total"] == 0)
GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
MODEL_LISTING = {"models": [{"name": "models/gemini-2.5-flash",
    "supportedGenerationMethods": ["generateContent", "countTokens"]},
    {"name": "models/gemma-3-27b-it", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-2.5-flash-preview-tts",
    "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-2.5-flash-image-preview",
    "supportedGenerationMethods": ["generateContent"]}, {"name": "models/aqa",
    "supportedGenerationMethods": ["generateContent"]}, {"name": "models/embedding-001",
    "supportedGenerationMethods": ["embedContent"]}, {"name": "models/imagen-4.0-generate-001",
    "supportedGenerationMethods": ["predict"]}]}
select_provider("gemini")
saved_get, saved_post = (ai.httpx.get, ai.httpx.post)
ai.httpx.get = lambda url, **k: StubReply(200, MODEL_LISTING)
discovered = ai.list_models("gemini", with_key="test-key-123456")

# Discovering Gemini models, then saving and testing one.
verify("gemini discovery lists only text generation models, bare ids",
    discovered == ["gemini-2.5-flash", "gemma-3-27b-it"], str(discovered))
ai.save("gemini", discovered[0], "", "test-key-123456")
requests_seen.clear()
ai.httpx.post = stub_post
test_result = ai.test()
verify("save and test with a discovered gemini model reaches the same /v1beta/models/<id> address",
    test_result["ok"] and
    requests_seen[0][0] == f'{GEMINI_MODELS_URL}/gemini-2.5-flash:generateContent',
    str((test_result, requests_seen[:1])))
ai.save("gemini", "models/gemini-2.5-flash", "", None)
requests_seen.clear()
ai.test()
verify("a models/ prefix is not doubled in the address",
    requests_seen[0][0] == f'{GEMINI_MODELS_URL}/gemini-2.5-flash:generateContent',
    requests_seen[0][0])
gemma_calls = []

def stub_gemma_post(url, json=None, headers=None, timeout=None):
    gemma_calls.append(json)
    if "generationConfig" in (json or {}):
        return StubReply(400, {"error": {"code": 400,
            "message": "JSON mode is not enabled for models/gemma-3-27b-it"}})
    return StubReply(200, {"candidates": [{"content": {"parts": [{"text": '{"items": ["ok"]}'}]}}],
        "usageMetadata": {"promptTokenCount": 8, "totalTokenCount": 12}})


ai.save("gemini", "gemma-3-27b-it", "", None)
ai.httpx.post = stub_gemma_post
gemma_result = ai.test()

# Models that reject responseSchema fall back to prompt JSON.
verify("discovered gemini model without responseSchema support succeeds via prompt JSON fallback",
    gemma_result["ok"] and len(gemma_calls) == 2, str((gemma_result, len(gemma_calls))))

def explain_error(text):
    return ai.explain(ai.AIError(text))


# Error wording: unknown, retired, bad key, quota -- kept apart.
verify("a real unknown model (404) still names the model",
    "doesn't know the model" in explain_error(
    "HTTP 404 models/gemini-old is not found for API version v1beta, or is not supported for generateContent"))
verify("a retired or new-user-restricted model (404) says it is retired rather than unknown",
    "retired" in explain_error(
    "HTTP 404 This model models/gemini-2.0-flash is no longer available to new users. Please update your code to use a newer model."))
verify("a 400 'API key not found' is a key problem, not an unknown model",
    "refused the key" in explain_error(
    'HTTP 400 {"error": {"code": 400, "message": "API key not found. Please pass a valid API key.", "status": "INVALID_ARGUMENT"}}'))
verify("a stray 404 inside another error is not an unknown model",
    "doesn't know" not in explain_error(
    'HTTP 400 {"error": {"message": "Invalid JSON payload at contents[404]", "status": "INVALID_ARGUMENT"}}'))
verify("a 400 about the request itself is not called an unknown model",
    "doesn't know" not in explain_error(
    'HTTP 400 {"error": {"message": "Invalid value at generation_config.response_schema", "status": "INVALID_ARGUMENT"}}'))
verify("a 404 that is not about a model is not called an unknown model",
    "doesn't know" not in explain_error(
    'HTTP 404 {"error": {"message": "Method not allowed for this path"}}'))
setting_message = explain_error(
    'HTTP 400 {"type":"error","error":{"type":"invalid_request_error","message":"`temperature` is deprecated for this model."}}')
verify("a refused request setting is not reported as a retired or unknown model",
    "retired" not in setting_message and "doesn't know" not in setting_message, setting_message)
verify("quota is still quota",
    "limit" in explain_error('HTTP 429 {"error": {"status": "RESOURCE_EXHAUSTED"}}'))
EMPTY_ANSWERS = {"gemini": {"candidates": []}, "openai": {"choices": []}}

def stub_empty_post(url, json=None, headers=None, timeout=None):
    if url.endswith(":generateContent"):
        return StubReply(200, {**EMPTY_ANSWERS["gemini"], "usageMetadata": {"promptTokenCount": 5,
            "totalTokenCount": 5}})
    if url.endswith("/chat/completions"):
        return StubReply(200, {**EMPTY_ANSWERS["openai"], "usage": {"prompt_tokens": 5,
            "completion_tokens": 0}})
    return StubReply(404, {})


ai.save("gemini", "model-a", "", "test-key-123456")
ai.httpx.post = stub_empty_post
EMPTY_ANSWERS["gemini"] = {"candidates": []}

# Empty vision answers mean 'did not look', not a crash.
verify("see: a gemini answer with no candidates is empty, not a crash", ai.see("look",
    b'jpeg')[0] == "")
ai.save("groq", "llama-3.3-70b-versatile", "", "test-key-123456")
EMPTY_ANSWERS["openai"] = {"choices": []}
verify("see: an openai answer with no choices is empty, not a crash", ai.see("look",
    b'jpeg')[0] == "")
ai.httpx.get, ai.httpx.post = (saved_get, saved_post)
import subprocess
import threading

def stub_ollama_post(url, json=None, headers=None, timeout=None, **_k):
    return StubReply(200, {"choices": [{"message": {"content": '{"items": ["ok"]}'}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2}})


ai.httpx.post = stub_ollama_post
ai.save("ollama", "model-a, model-b", "", None)
slots_taken = 0
while ai._local_gate.acquire(blocking=False):
    slots_taken += 1

# Ollama slots: live calls may skip, ordinary videos never wait.
verify("the slots match the setting", slots_taken == config.LOCAL_AI_SLOTS, str((slots_taken,
    config.LOCAL_AI_SLOTS)))
thread_result = {}
worker_thread = threading.Thread(target=lambda: thread_result.update(out=ai.call("model-a", "hello",
    brain.SCHEMA)), daemon=True)
worker_thread.start()
worker_thread.join(3)
verify("an ordinary video (no live timeout) never waits for a slot and is answered",
    thread_result.get("out", [None])[0] == ["ok"], str(thread_result))
saved_answer_secs, config.LOCAL_AI_ANSWER_SECS = (config.LOCAL_AI_ANSWER_SECS, 35)
try:
    ai.call("model-a", "hello", brain.SCHEMA, timeout=35.3)
    busy_error = None
except Exception as e:
    busy_error = e
verify("a live call with every slot busy and too little time left is skipped as Busy",
    isinstance(busy_error, ai.Busy), repr(busy_error))
verify("Busy raises no warning on the dashboard", busy_error is not None and
    ai.explain(busy_error) == "")
models_asked = []
saved_call = ai.call

def always_busy(model, *a, **k):
    models_asked.append(model)
    raise ai.Busy("busy")


ai.call = always_busy
try:
    brain.ask_ai("hello", purpose="Live: words judge", timeout=40)
    stopped_error = None
except Exception as e:
    stopped_error = e
ai.call = saved_call
verify("ask_ai stops at Busy: one model asked, not every model in turn",
    models_asked == ["model-a"] and isinstance(stopped_error, ai.Busy), str((models_asked,
    stopped_error)))
config.LOCAL_AI_ANSWER_SECS = saved_answer_secs
for _ in range(slots_taken):
    ai._local_gate.release()
verify("a ReadTimeout from a running Ollama says too slow, not couldn't reach",
    "too slowly" in ai.explain(ai.httpx.ReadTimeout("timed out")))
ai.httpx.post = saved_post

def read_settings(**extra):
    child_env = {k: v for k, v in os.environ.items() if k not in ("CLIPVAULT_STUDIO_LOCAL_AI_SLOTS",
        "CLIPVAULT_STUDIO_LOCAL_AI_ANSWER_SECS", "OLLAMA_NUM_PARALLEL")}
    probe_code = "from studio import config; print(config.LOCAL_AI_SLOTS, config.LOCAL_AI_ANSWER_SECS)"
    return subprocess.run([sys.executable, "-c", probe_code], env={**child_env, **extra},
        capture_output=True, text=True).stdout.split()


# Slot settings come from the environment, with sane defaults.
verify("slots and answer time default to 4 and 35 s", read_settings() == ["4", "35.0"],
    str(read_settings()))
verify(
    "CLIPVAULT_STUDIO_LOCAL_AI_SLOTS and CLIPVAULT_STUDIO_LOCAL_AI_ANSWER_SECS are read in config",
    read_settings(CLIPVAULT_STUDIO_LOCAL_AI_SLOTS="2",
    CLIPVAULT_STUDIO_LOCAL_AI_ANSWER_SECS="20") == ["2", "20.0"])
verify("OLLAMA_NUM_PARALLEL sizes the slots when ClipVault Studio's own setting is not given",
    read_settings(OLLAMA_NUM_PARALLEL="6")[:1] == ["6"])
verify("an answer in parts still reads as text",
       ai._content_text([{"type": "text", "text": "[1,"}, {"type": "text", "text": "2]"}]) == "[1,2]"
       and ai._content_text(None) == "" and ai._token_count("x") == 0)
verify("a phrase with no times is skipped, not a crash",
       brain._phrase_words([{"text": "hi there", "start": None, "end": None},
                            {"text": "real words", "start": 1.0, "end": 2.0}], 10.0)
       and brain._phrase_words([{"text": "hi", "start": None, "end": 1.0}], 10.0) == [])
# Live model detection: cached, stale-tolerant, no hardcoded ids.
ai._listed.clear()
listing_calls = []
def stub_listing(url, **k):
    listing_calls.append(url)
    return StubReply(200, {"data": [
        {"id": "paid-big-model", "pricing": {"prompt": "0.000001", "completion": "0.000002"}},
        {"id": "free-small-model", "pricing": {"prompt": "0", "completion": "0"}},
        {"id": "switched-off-model", "active": False},
        {"id": "whisper-large", "pricing": {"prompt": "0", "completion": "0"}}]})
ai.httpx.get = stub_listing
live = ai.list_models_detailed("openrouter", with_key="dummy-key-123456")
verify("live detection lists text models, free first, switched-off and speech models left out",
    live == {"models": ["free-small-model", "paid-big-model"], "source": "live"}, str(live))
again = ai.list_models_detailed("openrouter", with_key="dummy-key-123456")
verify("a second ask within the hour is served from cache, not the service",
    again["source"] == "cache" and len(listing_calls) == 1, str((again, listing_calls)))
def dead_listing(url, **k):
    raise ai.httpx.ConnectError("no route")
ai.httpx.get = dead_listing
for mark in list(ai._listed):
    when, ids = ai._listed[mark]
    ai._listed[mark] = (when - ai.LIST_FOR - 1, ids)   # age it past the hour
stale = ai.list_models_detailed("openrouter", with_key="dummy-key-123456")
verify("an unreachable service falls back to the last live list, marked stale",
    stale == {"models": ["free-small-model", "paid-big-model"], "source": "stale"}, str(stale))
try:
    ai.list_models_detailed("groq", with_key="dummy-key-123456")
    no_list_raised = False
except Exception:
    no_list_raised = True
verify("with no earlier list a failure still raises, so the page offers typing",
    no_list_raised)
verify("no provider carries a hardcoded example model id any more",
    all(not row[4] for name, row in ai.PROVIDERS.items() if name != "ollama"))
ai.httpx.get = saved_get
ai._listed.clear()

print("ALL PASSED" if not problems else f'{len(problems)} failed')
import shutil
db.engine.dispose()
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if problems else 0)
