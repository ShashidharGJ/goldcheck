import json

import pytest

from goldcheck import compare_runs, load_suite, run_suite


def r(cid, passed, tags=(), rep=0, latency=0.1, cost=None, error=None, output="out"):
    return {
        "id": cid,
        "rep": rep,
        "passed": passed,
        "tags": list(tags),
        "latency_s": latency,
        "cost_usd": cost,
        "error": error,
        "output": output,
        "expected": "exp",
        "reason": "" if passed else "missing 'exp'",
    }


BASE = [r("a", True, ["critical"]), r("b", True), r("c", False), r("d", True), r("e", True)]


def test_regressions_and_fixes():
    cand = [r("a", False, ["critical"], output="nope"), r("b", True), r("c", True), r("d", True), r("e", True)]
    c = compare_runs(BASE, cand)
    assert [x["id"] for x in c.regressions] == ["a"] and [x["id"] for x in c.fixes] == ["c"]
    assert c.base_accuracy == 0.8 and c.candidate_accuracy == 0.8 and c.delta == 0
    assert c.regressions[0]["got"] == "nope" and c.regressions[0]["tags"] == ["critical"]
    assert not c.ok and c.problems == ["critical case regressed: a"]
    assert c.to_text().startswith("goldcheck compare: base -> candidate (5 cases in both)")


def test_accuracy_drop_gate():
    cand = [r("a", True, ["critical"]), r("b", False), r("c", False), r("d", True), r("e", True)]
    c = compare_runs(BASE, cand, max_drop=0.02)
    assert c.delta == pytest.approx(-0.2) and not c.ok
    assert c.problems == ["accuracy dropped 20.0 pts (allowed 2.0)"]
    assert compare_runs(BASE, cand, max_drop=0.25).ok  # a non-critical regression within the allowed drop


def test_no_change_is_ok():
    c = compare_runs(BASE, BASE)
    assert c.ok and c.regressions == [] and c.fixes == [] and "OK: no critical regressions" in c.to_text()


def test_only_common_cases_are_compared():
    cand = [r("a", True, ["critical"]), r("b", True), r("new", False)]
    c = compare_runs(BASE, cand)
    assert c.common == 2 and c.base_accuracy == 1.0 and c.candidate_accuracy == 1.0
    assert c.added == ["new"] and c.removed == ["c", "d", "e"]
    with pytest.raises(ValueError, match="no case ids in common"):
        compare_runs(BASE, [r("zzz", True)])


def test_with_repeats_a_flaky_case_is_not_a_pass():
    base = [r("a", True, rep=i) for i in range(3)]
    cand = [r("a", i != 2, rep=i) for i in range(3)]
    c = compare_runs(base, cand, max_drop=0.5)
    assert [x["id"] for x in c.regressions] == ["a"]
    assert c.regressions[0]["candidate_pass_rate"] == pytest.approx(2 / 3)
    assert c.candidate_accuracy == pytest.approx(2 / 3)


def test_errors_show_in_text_and_markdown():
    cand = [r("a", True, ["critical"]), r("b", False, error="KeyError: 999", output=None)] + BASE[2:]
    c = compare_runs(BASE, cand, max_drop=0.5, critical_tag="critical")
    text = c.to_text()
    assert "- b: KeyError: 999" in text and text.endswith(
        "OK: no critical regressions and accuracy within the allowed drop"
    )
    md = c.to_markdown()
    assert "### Regressions: pass → fail (1)" in md and "ERROR KeyError: 999" in md and "**OK:**" in md


def test_cost_and_latency_stats():
    base = [r("a", True, latency=0.1, cost=0.001), r("b", True, latency=0.3, cost=0.003)]
    cand = [r("a", True, latency=1.0, cost=0.01), r("b", True, latency=3.0, cost=0.03)]
    c = compare_runs(base, cand)
    assert c.stats["base"] == {"p50": pytest.approx(0.2), "p95": pytest.approx(0.29), "cost": pytest.approx(0.002)}
    assert c.stats["candidate"]["cost"] == pytest.approx(0.02)
    text = c.to_text()
    assert "latency p50     200 ms -> 2.00 s" in text and "cost per answer $0.0020 -> $0.020" in text
    assert "| cost per answer | $0.0020 | $0.020 |" in c.to_markdown()


def test_compare_runs_on_disk(write, runs_dir):
    s = load_suite(
        write(
            "s.yaml", "cases: [{id: a, input: q, expected: x, tags: [critical]}, {id: b, input: q, expected: x}]"
        )
    )
    run_suite(s, "good", target=lambda q: "x", runs_dir=runs_dir)
    run_suite(s, "bad", target=lambda q: "y", runs_dir=runs_dir)
    c = compare_runs("good", "bad", runs_dir=runs_dir)
    assert (c.base, c.candidate) == ("good", "bad") and len(c.regressions) == 2 and not c.ok
    by_path = compare_runs(runs_dir / "good", runs_dir / "bad" / "results.jsonl")
    assert (by_path.base, by_path.candidate) == ("good", "bad")
    baseline = runs_dir.parent / "baseline.jsonl"  # a baseline committed to the repo
    baseline.write_text((runs_dir / "good" / "results.jsonl").read_text())
    assert compare_runs(baseline, "good", runs_dir=runs_dir).base == "baseline"
    assert json.loads(json.dumps(c.to_dict()))["problems"][0].startswith("accuracy dropped 100.0 pts")
    with pytest.raises(FileNotFoundError, match="no results for run 'missing'"):
        compare_runs("missing", "bad", runs_dir=runs_dir)
