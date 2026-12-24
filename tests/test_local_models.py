"""Local models (Ollama, LM Studio) that reason before replying: reasoning is turned off, the reply
is given plenty of room, any reasoning written into the reply is stripped, and an empty reply
explains itself. Also covers the downloader retrying a file briefly locked on Windows. Everything
runs in-process against stubs; no server is contacted."""
import os
import sys
import tempfile
from unittest.mock import patch

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-local-models-")
os.environ.update(
    DATABASE_URL="",
    CLIPVAULT_STUDIO_AI_PROVIDER="ollama",
    CLIPVAULT_STUDIO_AI_MODELS="qwen3.5:9b",
    CLIPVAULT_STUDIO_AI_BASE_URL="http://127.0.0.1:9/v1",
    CLIPVAULT_STUDIO_AI_KEY="",
)
sys.path.insert(0, ".")
from studio import ai, media  # noqa: E402

problems = []


def verify(label, actual, expected=True):
    matched = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if matched else "FAIL ") + label + ("" if matched else f"   got {actual!r}"))
    if not matched:
        problems.append(label)


class StubReply:
    """A minimal stand-in for an HTTP response from the model server."""

    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = ""

    def json(self):
        return self._payload


def completion(text, finish="stop"):
    return StubReply(200, {
        "choices": [{"message": {"content": text}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 1024},
    })


requests_sent = []
REPLY_SCHEMA = {"type": "ARRAY", "items": {"type": "STRING"}}


def recording_post(reply):
    """A post stub that records each request body and returns the given reply."""
    def post(url, json=None, **kwargs):
        requests_sent.append(json)
        return reply() if callable(reply) else reply
    return post


# Reasoning off, generous token budget.
with patch.object(ai.httpx, "post", side_effect=recording_post(completion('["ok"]'))):
    result, _sent, _wrote = ai.call("qwen3.5:9b", "say ok", REPLY_SCHEMA)
verify("the answer is read", result, ["ok"])
verify("thinking is switched off",
       (requests_sent[0].get("reasoning_effort"), requests_sent[0].get("think")), ("none", False))
verify("the answer gets plenty of room", requests_sent[0].get("max_tokens"), ai.LOCAL_ANSWER_TOKENS)

# A server that rejects those options is retried without them.
requests_sent.clear()
queued_replies = [StubReply(400, {}), StubReply(400, {}), completion('["ok"]')]
with patch.object(ai.httpx, "post", side_effect=recording_post(lambda: queued_replies.pop(0))):
    result, _sent, _wrote = ai.call("qwen3.5:9b", "say ok", REPLY_SCHEMA)
verify("refused settings are dropped and it still answers",
       (result, "think" in requests_sent[-1]), (["ok"], False))

# Reasoning embedded in the reply text is removed before parsing.
with patch.object(ai.httpx, "post",
                  return_value=completion('<think>maybe ["no"] ...</think>\n["yes"]')):
    result, _sent, _wrote = ai.call("qwen3.5:9b", "say yes", REPLY_SCHEMA)
verify("thinking written before the answer is ignored", result, ["yes"])

# An empty, length-cut reply says what happened and keeps its token counts.
message, token_counts = "", None
with patch.object(ai.httpx, "post", return_value=completion("", finish="length")):
    try:
        ai.call("qwen3.5:9b", "x", REPLY_SCHEMA)
    except ai.Unreadable as error:
        message, token_counts = str(error), (error.sent, error.wrote)
verify("an answer cut off by its length says the model ran out of room",
       "ran out of room" in message, True)
verify("...and keeps the tokens it used", token_counts, (100, 1024))

# Hosted services keep receiving exactly the request they always did.
os.environ["CLIPVAULT_STUDIO_AI_PROVIDER"] = "openai"
requests_sent.clear()
with patch.object(ai, "provider", return_value="openai"), \
        patch.object(ai.httpx, "post", side_effect=recording_post(completion('["ok"]'))):
    ai.call("gpt-x", "say ok", REPLY_SCHEMA)
verify("services in the cloud get no thinking settings",
       ("think" in requests_sent[0], "max_tokens" in requests_sent[0]), (False, False))

# The downloader should wait out a momentarily locked file on Windows.
with media._ydl({}) as downloader:
    verify("downloads retry a locked file", downloader.params.get("file_access_retries"), 10)

print("ALL PASSED" if not problems else f"{len(problems)} FAILED")
sys.exit(1 if problems else 0)
