"""A pytest helper.

Use a gold set as an ordinary test::

    import goldcheck


    def test_support_bot():
        goldcheck.assert_suite("evals/gold.yaml", min_accuracy=0.9)
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from .report import clip, fmt_pct
from .runner import RunResult, run_suite
from .suite import Suite, load_suite


def assert_suite(
    suite: Suite | str | os.PathLike,
    *,
    min_accuracy: float | None = None,
    target: str | Callable | None = None,
    **run_kwargs: Any,
) -> RunResult:
    """Run the suite in memory and raise AssertionError listing the failures if accuracy is too low.

    ``min_accuracy`` defaults to the suite's ``min_accuracy``, or 1.0 (every case must pass).
    Extra keyword arguments go to ``run_suite`` (workers, repeat, tags, ids, ...).
    """
    if not isinstance(suite, Suite):
        suite = load_suite(suite)
    result = run_suite(suite, None, target=target, **run_kwargs)
    if min_accuracy is None:
        min_accuracy = suite.min_accuracy if suite.min_accuracy is not None else 1.0
    s = result.summary
    if s["accuracy"] + 1e-9 < min_accuracy:
        lines = [
            f"{result.suite}: accuracy {fmt_pct(s['accuracy'])} ({s['passed']}/{s['attempts']}) is below "
            f"{fmt_pct(min_accuracy)}"
        ]
        for f in s["failures"]:
            why = f["error"] or f["reason"]
            lines.append(
                f"  - {f['id']}: {clip(why, 80)} | expected {clip(f['expected'], 40)} | got {clip(f['got'], 60)}"
            )
        raise AssertionError("\n".join(lines))
    return result
