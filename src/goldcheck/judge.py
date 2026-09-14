"""llm_judge: grade open-ended answers with any OpenAI-compatible chat model. Standard library only.

Configuration, first match wins:
  model     scorer option > suite `judge:` block > GOLDCHECK_JUDGE_MODEL
  base_url  scorer option > suite `judge:` block > GOLDCHECK_JUDGE_BASE_URL > https://api.openai.com/v1
  api key   env var named by `api_key_env` > GOLDCHECK_JUDGE_API_KEY > OPENAI_API_KEY

Keys never go in the suite file; `api_key_env` names the environment variable that holds one.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any

from .scorers import Score, as_text, parse_json_like, scorer

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_RUBRIC = (
    "The response gives the same facts as the reference answer. Different wording is fine; "
    "missing, extra or contradicting facts are not."
)
SYSTEM_PROMPT = (
    "You are a strict grader in an automated test suite. Decide whether the RESPONSE meets the "
    "CRITERIA. Judge only what is written. Reply with a single JSON object and nothing else: "
    '{"pass": true or false, "reason": "<one short sentence>"}'
)
PARAMS = {"rubric", "model", "base_url", "api_key_env", "temperature", "timeout", "retries", "json_mode"}
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504}
BACKOFF_S = 1.0


class JudgeError(RuntimeError):
    """The judge could not be configured, reached or understood."""


def config(params: dict[str, Any]) -> tuple[str | None, str, str | None]:
    """Return (model, base_url, api_key) after applying env var fallbacks."""
    model = params.get("model") or os.environ.get("GOLDCHECK_JUDGE_MODEL")
    base_url = (params.get("base_url") or os.environ.get("GOLDCHECK_JUDGE_BASE_URL") or DEFAULT_BASE_URL).rstrip(
        "/"
    )
    key_env = params.get("api_key_env")
    if key_env:
        key = os.environ.get(key_env)
    else:
        key = os.environ.get("GOLDCHECK_JUDGE_API_KEY") or os.environ.get("OPENAI_API_KEY")
    return model, base_url, key


def _is_local(base_url: str) -> bool:
    return bool(re.match(r"https?://(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(:|/|$)", base_url))


def check_config(params: dict[str, Any]) -> None:
    """Raise JudgeError before a run starts if the judge can't possibly work."""
    model, base_url, key = config(params)
    if not model:
        raise JudgeError("llm_judge has no model: set judge.model in the suite or GOLDCHECK_JUDGE_MODEL")
    if not key and not _is_local(base_url):
        where = (
            f"${params['api_key_env']}"
            if params.get("api_key_env")
            else "$GOLDCHECK_JUDGE_API_KEY or $OPENAI_API_KEY"
        )
        raise JudgeError(f"llm_judge needs an API key for {base_url}: set {where}")


def build_messages(input: Any, expected: Any, rubric: str | None, output: Any) -> list[dict[str, str]]:
    parts = [f"QUESTION:\n{as_text(input)}"]
    if expected is not None:
        parts.append(f"REFERENCE ANSWER:\n{as_text(expected)}")
    parts.append(f"CRITERIA:\n{rubric or DEFAULT_RUBRIC}")
    parts.append(f"RESPONSE:\n{as_text(output)}")
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": "\n\n".join(parts)}]


_PASS_WORDS = {"pass", "passed", "true", "yes", "correct"}
_FAIL_WORDS = {"fail", "failed", "false", "no", "incorrect"}


def parse_verdict(text: str) -> tuple[bool, str]:
    """Read {"pass": ..., "reason": ...} from the judge's reply, tolerating code fences and PASS/FAIL text."""
    t = (text or "").strip()
    ok, obj = parse_json_like(t)
    if ok and isinstance(obj, dict):
        for key in ("pass", "passed", "verdict", "result"):
            if key in obj:
                v = obj[key]
                reason = str(obj.get("reason") or obj.get("explanation") or "").strip()
                if isinstance(v, bool):
                    return v, reason
                if isinstance(v, str) and v.strip().lower() in _PASS_WORDS | _FAIL_WORDS:
                    return v.strip().lower() in _PASS_WORDS, reason
    m = re.match(r"\W*(PASS|FAIL)\b[\s:.\-]*(.*)", t, re.I | re.S)
    if m:
        return m.group(1).upper() == "PASS", " ".join(m.group(2).split())[:200]
    raise JudgeError(f"could not read a verdict from the judge reply: {t[:120]!r}")


def chat(base_url: str, api_key: str | None, body: dict, timeout: float = 60, retries: int = 2) -> dict:
    """POST {base_url}/chat/completions with urllib, retrying rate limits and server errors."""
    headers = {"Content-Type": "application/json", "User-Agent": "goldcheck"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = json.dumps(body).encode()
    url = f"{base_url}/chat/completions"
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300] if e.fp else ""
            if e.code not in RETRY_STATUS or attempt == retries:
                raise JudgeError(f"judge request failed: HTTP {e.code} {detail}".strip()) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt == retries:
                raise JudgeError(f"judge request failed: {e}") from None
        time.sleep(BACKOFF_S * 2**attempt)
    raise JudgeError("judge request failed")  # pragma: no cover


def _validate(expected: Any, params: dict) -> None:
    if not params.get("rubric") and expected is None:
        raise ValueError("llm_judge needs a rubric (what a good answer must do) or an expected reference answer")


@scorer("llm_judge", needs_expected=False, params=PARAMS, validate=_validate)
def llm_judge(
    output,
    expected=None,
    *,
    input=None,
    rubric=None,
    model=None,
    base_url=None,
    api_key_env=None,
    temperature=0,
    timeout=60,
    retries=2,
    json_mode=False,
):
    """An LLM grades the output against a rubric and/or reference answer. Returns pass/fail and a reason."""
    params = {"model": model, "base_url": base_url, "api_key_env": api_key_env}
    check_config(params)
    model_name, url, key = config(params)
    body: dict[str, Any] = {
        "model": model_name,
        "temperature": temperature,
        "messages": build_messages(input, expected, rubric, output),
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    reply = chat(url, key, body, timeout=timeout, retries=retries)
    try:
        content = reply["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise JudgeError(f"unexpected judge response: {str(reply)[:200]}") from None
    passed, reason = parse_verdict(content)
    return Score(
        1.0 if passed else 0.0, f"judge: {reason}" if reason else ("judge: pass" if passed else "judge: fail")
    )
