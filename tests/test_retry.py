"""Waiting out AI rate limits.

A per-minute limit is waited out for long enough, a wait requested by the
service is honoured, a daily limit is not waited out, and no wait follows
the final attempt. Runs directly against the code in a fresh data folder.
"""

import os
import sys
import tempfile
from unittest.mock import patch

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-retry-")
sys.path.insert(0, ".")

from studio import ai, brain, config  # noqa: E402

failures = []


def record(label, actual, expected=True):
    matched = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if matched else "FAIL ") + label + ("" if matched else f"   got {actual!r}"))
    if not matched:
        failures.append(label)


class StubResponse:
    def __init__(self, status, text="", headers=None):
        self.status_code = status
        self.text = text
        self.headers = headers or {}


def raised_failure(status, text="", headers=None):
    try:
        ai._fail(StubResponse(status, text, headers), "m")
    except ai.AIError as error:
        return error


# Reading what the service reported.
record("a Retry-After header is read", raised_failure(429, "slow down", {"retry-after": "17"}).wait, 17.0)
record(
    "Gemini's retryDelay is read",
    raised_failure(429, '{"error":{"details":[{"retryDelay": "33s"}]}}').wait,
    33.0,
)
record("no wait is invented when none is given", raised_failure(429, "slow down").wait, None)

daily_body = (
    '{"error":{"message":"' + "x" * 400
    + '","quotaId":"GenerateRequestsPerDayPerProjectPerModel-FreeTier"}}'
)
record("a daily limit is noticed even deep in a long answer", raised_failure(429, daily_body).daily, True)
record(
    "a per-minute limit is not taken for a daily one",
    raised_failure(429, '{"quotaId":"PerMinute"}').daily,
    False,
)
record("a bad request carries no wait", raised_failure(400, "bad", {"retry-after": "5"}).wait, None)

# Deciding how long each kind of failure waits.
rate_limited = raised_failure(429, "slow down")
record("the first wait is long enough for a per-minute limit", brain.retry_wait(rate_limited, 0), 20.0)
record("the second wait is longer", brain.retry_wait(rate_limited, 1), 40.0)
record("nothing is waited after the last try", brain.retry_wait(rate_limited, brain.TRIES - 1), None)
record(
    "the wait the service asks for is followed",
    brain.retry_wait(raised_failure(429, "x", {"retry-after": "7"}), 0),
    7.0,
)
record(
    "a very long asked wait is capped",
    brain.retry_wait(raised_failure(429, "x", {"retry-after": "900"}), 0),
    float(brain.MAX_WAIT),
)
record(
    "a live check never waits long",
    brain.retry_wait(rate_limited, 0, timeout=45),
    float(brain.LIVE_MAX_WAIT),
)
record("a daily limit is not waited out", brain.retry_wait(raised_failure(429, daily_body), 0), None)
record(
    "an overloaded service is given a short wait",
    brain.retry_wait(raised_failure(503, "overloaded"), 0),
    5.0,
)
record("a refused key is not retried", brain.retry_wait(raised_failure(401, "bad key"), 0), None)

# The complete retry loop, with sleeping recorded instead of performed.
recorded_sleeps = []
queued_answers = [
    raised_failure(429, "slow down"),
    raised_failure(429, "slow down"),
    ([{"hook": "h"}], 10, 5),
]


def answer_after_limits(model, prompt, schema, timeout=None, *args, **kwargs):
    next_answer = queued_answers.pop(0)
    if isinstance(next_answer, Exception):
        raise next_answer
    return next_answer


with patch.object(config, "ai_ready", return_value=True), patch.object(
    ai, "models", return_value=["m1"]
), patch.object(ai, "call", side_effect=answer_after_limits), patch.object(
    brain.time, "sleep", side_effect=recorded_sleeps.append
):
    result, used_model, tokens_used = brain.ask_ai("p")
record("a limited key gets an answer on the third try", result, [{"hook": "h"}])
record("it waited 20 then 40 seconds", recorded_sleeps, [20.0, 40.0])

recorded_sleeps.clear()
attempted_models = []


def daily_limit_then_success(model, prompt, schema, timeout=None, *args, **kwargs):
    attempted_models.append(model)
    if model == "m1":
        raise raised_failure(429, daily_body)
    return [{"hook": "h"}], 1, 1


with patch.object(config, "ai_ready", return_value=True), patch.object(
    ai, "models", return_value=["m1", "m2"]
), patch.object(ai, "call", side_effect=daily_limit_then_success), patch.object(
    brain.time, "sleep", side_effect=recorded_sleeps.append
):
    result, used_model, tokens_used = brain.ask_ai("p")
record(
    "a model out of its daily limit goes straight to the next one",
    (attempted_models, used_model, recorded_sleeps),
    (["m1", "m2"], "m2", []),
)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
