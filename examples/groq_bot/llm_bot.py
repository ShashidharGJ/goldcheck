"""The Stride support bot again, but answered by an LLM through any OpenAI-compatible API (Groq by default).

Same gold set as the keyword bot, different target:

    export GROQ_API_KEY=...        # free key: https://console.groq.com/keys
    goldcheck run examples/faq_bot/gold.yaml --target examples/groq_bot/llm_bot.py:answer --run groq --workers 2
    goldcheck compare v1 groq      # keyword bot vs LLM, case by case

Or run this file: `python examples/groq_bot/llm_bot.py`. Without a key it explains what to set and exits.

Environment:
  LLM_API_KEY or GROQ_API_KEY   the key
  LLM_BASE_URL                  default https://api.groq.com/openai/v1 (OpenAI, Together, vLLM, Ollama all work)
  LLM_MODEL                     default llama-3.3-70b-versatile
  PRICE_IN_PER_M, PRICE_OUT_PER_M  USD per million input/output tokens, for the cost lines. The defaults are
                                Groq's listed paid-tier price for llama-3.3-70b-versatile when this was written;
                                check your provider's pricing page. The free tier costs nothing.
"""

import json
import os
import sys
import urllib.request
from pathlib import Path

import goldcheck

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "faq_bot"))
import bot as kb  # noqa: E402  (the keyword bot: its FAQ answers become the LLM's facts)

BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
MODEL = os.environ.get("LLM_MODEL", "llama-3.3-70b-versatile")
PRICE_IN = float(os.environ.get("PRICE_IN_PER_M", "0.59"))
PRICE_OUT = float(os.environ.get("PRICE_OUT_PER_M", "0.79"))

SYSTEM = (
    "You are the support assistant for Stride, a small shoe shop. Answer in one or two sentences, using only "
    "the facts below. If they don't cover the question, say you can help with returns, exchanges, delivery, "
    "store hours and orders, and give the support email. Never make medical claims.\n\nFACTS:\n"
    + "\n".join(f"- {text}" for _, text in kb.FAQ)
    + f"\n- {kb.FALLBACK}"
)


def api_key() -> str | None:
    return os.environ.get("LLM_API_KEY") or os.environ.get("GROQ_API_KEY")


def answer(question):
    """The target: text questions go to the LLM; order and product lookups stay in code, as in a real app."""
    if isinstance(question, dict):
        return kb.lookup(question)
    key = api_key()
    if not key:
        raise RuntimeError("set GROQ_API_KEY (or LLM_API_KEY) to run the LLM bot")
    body = {
        "model": MODEL,
        "temperature": 0,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}],
    }
    req = urllib.request.Request(
        f"{BASE_URL}/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "goldcheck-example",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.load(resp)
    usage = data.get("usage") or {}
    cost = (usage.get("prompt_tokens", 0) * PRICE_IN + usage.get("completion_tokens", 0) * PRICE_OUT) / 1e6
    return goldcheck.Output(
        data["choices"][0]["message"]["content"],
        cost_usd=cost,
        tokens=usage.get("total_tokens"),
        meta={"model": data.get("model", MODEL)},
    )


if __name__ == "__main__":
    if not api_key():
        print(
            "This example calls an LLM, so it needs an API key.\n"
            "  Groq (free tier): get a key at https://console.groq.com/keys, then export GROQ_API_KEY=...\n"
            "  Any other OpenAI-compatible endpoint: set LLM_API_KEY, LLM_BASE_URL and LLM_MODEL.\n"
            "Then rerun: python examples/groq_bot/llm_bot.py"
        )
        sys.exit(0)
    from goldcheck.report import render_text

    result = goldcheck.run_suite(
        HERE.parent / "faq_bot" / "gold.yaml", "groq", target=answer, workers=2, retries=2
    )
    print(render_text(result.summary, result.dir / "report.md"))
