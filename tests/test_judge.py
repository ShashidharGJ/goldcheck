"""llm_judge with urllib mocked: no network, no key."""

import io
import json
import urllib.error
import urllib.request

import pytest

from goldcheck import SuiteError, judge, load_suite, run_suite
from goldcheck.judge import JudgeError, parse_verdict
from goldcheck.scorers import evaluate, make_spec


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def reply(content):
    return {"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 42}}


@pytest.fixture
def api(monkeypatch):
    """Queue replies (dicts or exceptions) in api.replies; inspect requests in api.calls."""

    class Api:
        calls: list = []
        replies: list = []

    def urlopen(req, timeout=None):
        Api.calls.append(
            {
                "url": req.full_url,
                "headers": dict(req.header_items()),
                "body": json.loads(req.data),
                "timeout": timeout,
            }
        )
        r = Api.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return FakeResponse(r)

    Api.calls, Api.replies = [], []
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(judge, "BACKOFF_S", 0)
    for var in ("GOLDCHECK_JUDGE_BASE_URL", "OPENAI_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GOLDCHECK_JUDGE_API_KEY", "test-key")
    monkeypatch.setenv("GOLDCHECK_JUDGE_MODEL", "judge-model")
    return Api


def grade(output, expected=None, input="Q?", **params):
    spec = make_spec({"type": "llm_judge", **params})
    return evaluate(spec, output, expected, input)


def test_pass_verdict_and_request_shape(api):
    api.replies.append(reply('{"pass": true, "reason": "Mentions the 30 day window."}'))
    s, ok, reason = grade(
        "You have 30 days.", "30 days", input="How long can I return shoes?", rubric="Must say 30 days"
    )
    assert (s, ok) == (1.0, True)
    assert reason == "judge: Mentions the 30 day window."
    call = api.calls[0]
    assert call["url"] == "https://api.openai.com/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer test-key"
    body = call["body"]
    assert body["model"] == "judge-model" and body["temperature"] == 0
    assert "response_format" not in body
    user = body["messages"][1]["content"]
    for part in (
        "QUESTION:\nHow long can I return shoes?",
        "REFERENCE ANSWER:\n30 days",
        "CRITERIA:\nMust say 30 days",
        "RESPONSE:\nYou have 30 days.",
    ):
        assert part in user
    assert "JSON" in body["messages"][0]["content"]


def test_fail_verdict(api):
    api.replies.append(reply('{"pass": false, "reason": "Says 60 days."}'))
    assert grade("You have 60 days.", "30 days") == (0.0, False, "judge: Says 60 days.")


def test_default_rubric_used_without_one(api):
    api.replies.append(reply('{"pass": true, "reason": "same"}'))
    grade("Paris", "Paris")
    assert judge.DEFAULT_RUBRIC in api.calls[0]["body"]["messages"][1]["content"]


@pytest.mark.parametrize(
    "text,verdict",
    [
        ('```json\n{"pass": true, "reason": "ok"}\n```', (True, "ok")),
        ('Sure. {"passed": false, "explanation": "wrong city"}', (False, "wrong city")),
        ('{"verdict": "FAIL", "reason": "no"}', (False, "no")),
        ("PASS: covers both points", (True, "covers both points")),
        ("fail - misses the price", (False, "misses the price")),
    ],
)
def test_parse_verdict_is_tolerant(text, verdict):
    assert parse_verdict(text) == verdict


def test_unreadable_verdict_raises():
    with pytest.raises(JudgeError, match="could not read a verdict"):
        parse_verdict("I think it's mostly fine?")


def test_retries_rate_limits_then_succeeds(api):
    limited = urllib.error.HTTPError("u", 429, "Too Many Requests", {}, io.BytesIO(b"slow down"))
    api.replies += [limited, reply('{"pass": true, "reason": "ok"}')]
    assert grade("a", "a")[1] is True
    assert len(api.calls) == 2


def test_auth_errors_are_not_retried(api):
    api.replies.append(urllib.error.HTTPError("u", 401, "Unauthorized", {}, io.BytesIO(b'{"error": "bad key"}')))
    with pytest.raises(JudgeError, match="HTTP 401"):
        grade("a", "a")
    assert len(api.calls) == 1


def test_network_errors_give_up_after_retries(api):
    api.replies += [urllib.error.URLError("down")] * 3
    with pytest.raises(JudgeError, match="judge request failed"):
        grade("a", "a", retries=2)
    assert len(api.calls) == 3


def test_suite_judge_block_and_api_key_env(api, write, monkeypatch):
    monkeypatch.setenv("MY_GROQ_KEY", "groq-key")
    suite = write(
        "s.yaml",
        """
        name: judged
        judge: {model: llama-3.3-70b-versatile, base_url: "https://api.groq.com/openai/v1/", api_key_env: MY_GROQ_KEY}
        cases:
          - id: open-ended
            input: Describe the return policy
            scorer: {type: llm_judge, rubric: "Mentions 30 days and unworn shoes", json_mode: true}
        """,
    )
    api.replies.append(reply('{"pass": true, "reason": "both mentioned"}'))
    result = run_suite(load_suite(suite), target=lambda q: "Unworn shoes, 30 days.")
    assert result.results[0]["passed"] and result.results[0]["reason"] == "judge: both mentioned"
    call = api.calls[0]
    assert call["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer groq-key"
    assert call["body"]["model"] == "llama-3.3-70b-versatile"
    assert call["body"]["response_format"] == {"type": "json_object"}


def test_unparseable_judge_reply_is_recorded_as_an_error(api, write):
    suite = write("s.yaml", 'cases: [{id: a, input: q, expected: "x", scorer: llm_judge}]')
    api.replies.append(reply("hmm, hard to say"))
    row = run_suite(load_suite(suite), target=lambda q: "x").results[0]
    assert not row["passed"] and row["error"].startswith("scorer error: JudgeError")


def test_missing_key_fails_before_the_target_runs(api, write, monkeypatch):
    monkeypatch.delenv("GOLDCHECK_JUDGE_API_KEY")
    suite = write("s.yaml", 'cases: [{id: a, input: q, expected: "x", scorer: llm_judge}]')
    calls = []
    with pytest.raises(SuiteError, match="needs an API key"):
        run_suite(load_suite(suite), target=lambda q: calls.append(q))
    assert calls == []


def test_missing_model_and_local_endpoints(monkeypatch):
    monkeypatch.delenv("GOLDCHECK_JUDGE_MODEL", raising=False)
    monkeypatch.delenv("GOLDCHECK_JUDGE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(JudgeError, match="no model"):
        judge.check_config({})
    judge.check_config({"model": "llama3", "base_url": "http://localhost:11434/v1"})  # Ollama needs no key


def test_judge_suite_validation(write):
    no_rubric = write("a.yaml", "cases: [{id: a, input: q, scorer: llm_judge}]")
    with pytest.raises(SuiteError, match="needs a rubric"):
        load_suite(no_rubric)
    key_in_file = write("b.yaml", "judge: {api_key: sk-123}\ncases: [{id: a, input: q, expected: x}]")
    with pytest.raises(SuiteError, match="don't put API keys in the suite"):
        load_suite(key_in_file)
