"""goldcheck: regression tests for LLM apps.

Write a gold set in YAML, run it against your function, get accuracy, cost and latency::

    import goldcheck

    result = goldcheck.run_suite("evals/gold.yaml", run="main")
    print(result.accuracy)

    goldcheck.assert_suite("evals/gold.yaml", min_accuracy=0.9)  # inside pytest
"""

from .compare import Comparison, compare_runs
from .judge import JudgeError
from .output import Output, record_usage
from .report import summarize
from .runner import RunResult, load_run, run_suite
from .scorers import Score, scorer
from .suite import Case, Suite, SuiteError, load_suite
from .testing import assert_suite

__all__ = [
    "Case",
    "Comparison",
    "JudgeError",
    "Output",
    "RunResult",
    "Score",
    "Suite",
    "SuiteError",
    "assert_suite",
    "compare_runs",
    "load_run",
    "load_suite",
    "record_usage",
    "run_suite",
    "scorer",
    "summarize",
]
__version__ = "0.1.0"
