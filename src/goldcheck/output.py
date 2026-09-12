"""What a target returns, and how it reports cost.

A target can return a plain value (str, number, dict, list). To report cost and tokens, return an
``Output`` instead, or call ``record_usage()`` anywhere inside the call (handy when one answer makes
several LLM calls deep inside your app). Latency is measured by the runner, not the target.
"""

from __future__ import annotations

import contextvars
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Output:
    """A target's answer plus optional usage.

    ``value`` is what the scorers see: usually the answer text, or a dict/list/number for
    structured outputs. ``meta`` is stored in results.jsonl but not scored.
    """

    value: Any = None
    cost_usd: float | None = None
    tokens: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Usage:
    cost_usd: float = 0.0
    tokens: int = 0
    calls: int = 0


_CURRENT: contextvars.ContextVar[_Usage | None] = contextvars.ContextVar("goldcheck_usage", default=None)


def record_usage(cost_usd: float = 0.0, tokens: int = 0) -> None:
    """Add cost and tokens to the case that is currently running. Outside a goldcheck run it does nothing.

    Call it after each LLM call in your app::

        resp = client.chat.completions.create(...)
        goldcheck.record_usage(cost_usd=price(resp.usage), tokens=resp.usage.total_tokens)
    """
    usage = _CURRENT.get()
    if usage is not None:
        usage.cost_usd += float(cost_usd or 0.0)
        usage.tokens += int(tokens or 0)
        usage.calls += 1
