import json

import pytest

from goldcheck import summarize
from goldcheck.report import (
    append_step_summary,
    fmt_money,
    fmt_secs,
    percentile,
    render_markdown,
    render_text,
    write_report,
)


def row(cid, passed, latency, tags=(), cost=None, tokens=None, rep=0, output="out", error=None, expected="exp"):
    return {
        "id": cid,
        "rep": rep,
        "passed": passed,
        "score": 1.0 if passed else 0.0,
        "reason": "" if passed else "missing 'x'",
        "error": error,
        "output": output,
        "expected": expected,
        "input": f"input for {cid}",
        "tags": list(tags),
        "latency_s": latency,
        "cost_usd": cost,
        "tokens": tokens,
    }


# 5 cases, 3 pass. Latencies 0.1..1.0 s, costs on 4 of 5 answers.
ROWS = [
    row("a", True, 0.1, ["policy", "critical"], cost=0.001, tokens=100),
    row("b", True, 0.2, ["policy"], cost=0.002, tokens=200),
    row("c", False, 0.3, ["catalog"], cost=0.003, tokens=300, output="a | b\nc " + "x" * 200),
    row("d", True, 0.4, ["catalog"], cost=0.004, tokens=400),
    row("e", False, 1.0, ["critical"], output=None, error="KeyError: 999"),
]


def test_percentile_matches_numpy_linear():
    assert percentile([1, 2, 3, 4], 0.5) == 2.5
    assert percentile([1, 2, 3, 4], 0.95) == pytest.approx(3.85)
    assert percentile([4, 1, 3, 2], 0.0) == 1
    assert percentile([7], 0.95) == 7
    assert percentile([], 0.5) is None


def test_summary_numbers():
    s = summarize(ROWS, suite="demo", run="v1")
    assert (s["cases"], s["attempts"], s["passed"], s["failed"], s["errors"]) == (5, 5, 3, 2, 1)
    assert s["accuracy"] == 0.6 and s["mean_score"] == 0.6
    assert s["consistency"] is None and s["flaky"] == []
    assert s["latency_s"]["p50"] == 0.3
    assert s["latency_s"]["p95"] == pytest.approx(0.88)
    assert s["latency_s"]["max"] == 1.0 and s["latency_s"]["mean"] == pytest.approx(0.4)
    assert s["cost_usd"]["total"] == pytest.approx(0.010)
    assert s["cost_usd"]["per_answer"] == pytest.approx(0.0025)
    assert s["cost_usd"]["answers_with_cost"] == 4
    assert [e["id"] for e in s["cost_usd"]["most_expensive"]][:2] == ["d", "c"]
    assert s["tokens"] == {"total": 1000, "per_answer": 250}


def test_by_tag_puts_critical_first():
    s = summarize(ROWS)
    assert list(s["by_tag"]) == ["critical", "catalog", "policy"]
    assert s["by_tag"]["critical"] == {"passed": 1, "total": 2, "accuracy": 0.5}
    assert s["by_tag"]["catalog"]["accuracy"] == 0.5 and s["by_tag"]["policy"]["accuracy"] == 1.0


def test_failures_list_critical_first_with_expected_and_got():
    f = summarize(ROWS)["failures"]
    assert [x["id"] for x in f] == ["e", "c"]
    assert f[0]["error"] == "KeyError: 999" and f[1]["expected"] == "exp" and f[1]["got"].startswith("a | b")
    assert f[1]["input"] == "input for c"


def test_repeat_consistency_and_flaky():
    rows = [row("a", True, 0.1, rep=i) for i in range(3)] + [row("b", i != 1, 0.1, rep=i) for i in range(3)]
    s = summarize(rows)
    assert s["repeat"] == 3 and s["cases"] == 2 and s["attempts"] == 6
    assert s["accuracy"] == pytest.approx(5 / 6)
    assert s["consistency"] == 0.5 and s["flaky"] == ["b"]
    assert s["failures"][0]["failed_runs"] == 1 and s["failures"][0]["runs"] == 3
    md = render_markdown(s)
    assert "**Consistency 50.0%**" in md and "`b` (1/3 runs)" in md and "### Flaky cases" in md


def test_markdown_report():
    md = render_markdown(summarize(ROWS, suite="demo", run="v1"))
    assert md.startswith("## goldcheck: demo · run `v1`")
    assert "**Accuracy 60.0%**: 3 of 5 cases passed." in md
    assert "| latency p50 / p95 / max | 300 ms / 880 ms / 1.00 s |" in md
    assert "| total cost | $0.010 |" in md and "| tokens | 1,000 (250 per answer) |" in md
    assert "| answers with cost | 4/5 |" in md
    assert "| critical | 1/2 | 50.0% |" in md
    assert "### Failures (2)" in md
    assert "| `e` | critical | exp | ERROR KeyError: 999 |" in md
    failure_c = next(line for line in md.splitlines() if line.startswith("| `c`"))
    assert "a \\| b c xxx" in failure_c and "..." in failure_c  # pipes escaped, newlines flattened, truncated
    assert len(failure_c) < 250


def test_report_without_costs_or_failures():
    s = summarize([row("a", True, 0.0002)])
    md = render_markdown(s)
    assert "| total cost | n/a |" in md and "No failures." in md and "tokens" not in md
    text = render_text(s)
    assert "accuracy     100.0%  (1/1)" in text and "cost" not in text and "<1 ms" in text


def test_text_summary():
    text = render_text(summarize(ROWS, suite="demo", run="v1"))
    assert text.splitlines()[0] == "demo · run v1 · 5 cases"
    assert "by tag       critical 1/2 · catalog 1/2 · policy 2/2" in text
    assert "failed       e, c" in text
    assert "$0.010 total · $0.0025 per answer · 1,000 tokens" in text


@pytest.mark.parametrize(
    "value,text",
    [
        (None, "n/a"),
        (0, "$0.00"),
        (0.00083, "$0.00083"),
        (0.0025, "$0.0025"),
        (0.05, "$0.050"),
        (1234.5, "$1,234.50"),
    ],
)
def test_fmt_money(value, text):
    assert fmt_money(value) == text


@pytest.mark.parametrize(
    "value,text", [(None, "n/a"), (0.0004, "<1 ms"), (0.25, "250 ms"), (2.5, "2.50 s"), (75, "75 s")]
)
def test_fmt_secs(value, text):
    assert fmt_secs(value) == text


def test_write_report_files(tmp_path):
    s = write_report(tmp_path, ROWS, {"suite": "demo", "run": "v1", "target": "bot:answer"})
    saved = json.loads((tmp_path / "summary.json").read_text())
    assert saved["accuracy"] == s["accuracy"] == 0.6 and saved["target"] == "bot:answer"
    assert (tmp_path / "report.md").read_text().startswith("## goldcheck: demo · run `v1`")


def test_step_summary(tmp_path, monkeypatch):
    assert append_step_summary("# hi") is False
    out = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(out))
    assert append_step_summary("# one") and append_step_summary("# two\n")
    assert out.read_text() == "# one\n\n# two\n\n"
