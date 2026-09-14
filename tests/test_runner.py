import asyncio
import json
import threading
import time
from dataclasses import dataclass

import pytest

import goldcheck
from goldcheck import Output, SuiteError, load_suite, record_usage, run_suite
from goldcheck import runner as runner_mod

CASES = """
name: demo
cases:
  - {id: capital, input: France, expected: Paris, tags: [geo, critical]}
  - {id: sum, input: "2+2", expected: 4, tags: [math]}
  - {id: boom, input: explode, expected: anything, tags: [geo]}
"""


def fake_target(q):
    if q == "explode":
        raise ValueError("boom")
    return {"France": "The capital is Paris.", "2+2": "It is 5"}.get(q, "?")


@pytest.fixture
def suite(write):
    return load_suite(write("gold.yaml", CASES))


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch):
    monkeypatch.setattr(runner_mod, "RETRY_BACKOFF_S", 0)


def test_pass_fail_and_exception(suite):
    r = run_suite(suite, target=fake_target)
    rows = {row["id"]: row for row in r.results}
    assert rows["capital"]["passed"] and rows["capital"]["score"] == 1.0
    assert not rows["sum"]["passed"] and rows["sum"]["reason"].startswith("got 5, off by 1")
    boom = rows["boom"]
    assert not boom["passed"] and boom["error"] == "ValueError: boom" and boom["reason"] == "ValueError: boom"
    assert "Traceback" in boom["traceback"] and boom["output"] is None
    assert r.summary["accuracy"] == pytest.approx(1 / 3) and r.summary["errors"] == 1
    assert [row["id"] for row in r.results] == ["capital", "sum", "boom"]  # suite order, not finish order
    for key in (
        "input",
        "expected",
        "tags",
        "scorer",
        "latency_s",
        "cost_usd",
        "tokens",
        "tries",
        "case_hash",
        "ts",
    ):
        assert key in boom


def test_in_memory_run_writes_nothing(suite, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    r = run_suite(suite, target=fake_target)
    assert r.dir is None and r.run is None
    assert not (tmp_path / ".goldcheck").exists()


def test_timeout_is_an_error_and_not_retried(write):
    calls = []

    def slow(q):
        calls.append(q)
        time.sleep(3)

    s = load_suite(write("s.yaml", "timeout: 0.2\nretries: 3\ncases: [{id: slow, input: q, expected: x}]"))
    t0 = time.perf_counter()
    row = run_suite(s, target=slow).results[0]
    assert time.perf_counter() - t0 < 2
    assert row["error"] == "TimeoutError: no answer after 0.2s" and row["tries"] == 1 and calls == ["q"]


def test_retries_on_exceptions(write):
    calls = []

    def flaky(q):
        calls.append(q)
        if len(calls) < 3:
            raise ConnectionError("503")
        return "ok"

    s = load_suite(write("s.yaml", "cases: [{id: a, input: q, expected: ok}]"))
    row = run_suite(s, target=flaky, retries=2).results[0]
    assert row["passed"] and row["tries"] == 3 and row["error"] is None
    calls.clear()
    row = run_suite(s, target=flaky, retries=1).results[0]
    assert not row["passed"] and row["tries"] == 2 and row["error"] == "ConnectionError: 503"


def test_cost_from_output_and_record_usage(write):
    s = load_suite(write("s.yaml", "cases: [{id: a, input: q, expected: x}, {id: b, input: r, expected: x}]"))

    def target(q):
        if q == "q":
            return Output("x", cost_usd=0.002, tokens=100, meta={"model": "m"})
        record_usage(cost_usd=0.001, tokens=40)  # e.g. a retrieval call
        record_usage(cost_usd=0.003, tokens=60)  # and the answer call
        return "x"

    r = run_suite(s, target=target)
    a, b = r.results
    assert (a["cost_usd"], a["tokens"], a["meta"]) == (0.002, 100, {"model": "m"})
    assert b["cost_usd"] == pytest.approx(0.004) and b["tokens"] == 100 and "meta" not in b
    assert r.summary["cost_usd"]["total"] == pytest.approx(0.006)
    assert r.summary["tokens"]["total"] == 200
    record_usage(cost_usd=1.0)  # outside a run: a no-op, not an error


def test_async_targets_and_rich_return_values(write):
    @dataclass
    class Answer:
        city: str

    class Model:  # looks like a pydantic model
        def model_dump(self):
            return {"city": "Paris"}

    s = load_suite(write("s.yaml", "cases: [{id: a, input: q, expected: {city: Paris}}]"))

    async def async_target(q):
        await asyncio.sleep(0)
        return {"city": "Paris"}

    assert run_suite(s, target=async_target).results[0]["passed"]
    assert run_suite(s, target=lambda q: Answer("Paris")).results[0]["passed"]
    assert run_suite(s, target=lambda q: Model()).results[0]["passed"]


def test_target_cannot_corrupt_the_case_input(write):
    s = load_suite(write("s.yaml", "cases: [{id: a, input: {n: 1}, expected: 2}]"))

    def mutating(inp):
        inp["n"] += 1
        return inp["n"]

    r = run_suite(s, target=mutating, repeat=3)
    assert all(row["passed"] for row in r.results) and s.cases[0].input == {"n": 1}


def test_workers_run_cases_in_parallel(write):
    barrier = threading.Barrier(2, timeout=5)

    def target(q):
        barrier.wait()  # only returns if both cases are running at the same time
        return "x"

    s = load_suite(write("s.yaml", "cases: [{id: a, input: q, expected: x}, {id: b, input: q, expected: x}]"))
    assert run_suite(s, target=target, workers=2).summary["accuracy"] == 1.0


def test_scorer_crash_is_recorded(write, module_name):
    write(f"{module_name}.py", "def bad(output, expected):\n    raise RuntimeError('oops')\n")
    s = load_suite(
        write("s.yaml", f"cases: [{{id: a, input: q, scorer: {{type: custom, fn: '{module_name}:bad'}}}}]")
    )
    row = run_suite(s, target=lambda q: "x").results[0]
    assert row["error"] == "scorer error: RuntimeError: oops" and row["output"] == "x"


def test_filters_and_missing_target(suite):
    assert [r["id"] for r in run_suite(suite, target=fake_target, tags=["geo"]).results] == ["capital", "boom"]
    assert [r["id"] for r in run_suite(suite, target=fake_target, ids=["sum"]).results] == ["sum"]
    with pytest.raises(SuiteError, match="no cases match"):
        run_suite(suite, target=fake_target, tags=["nope"])
    with pytest.raises(SuiteError, match="no target"):
        run_suite(suite)


def test_target_from_the_suite_file(write, module_name):
    write(f"{module_name}.py", "def answer(q):\n    return 'Paris'\n")
    s = write("gold.yaml", f"target: {module_name}:answer\ncases: [{{id: a, input: France, expected: Paris}}]")
    assert run_suite(s).summary["accuracy"] == 1.0  # a path works as well as a Suite


# ---- files and resuming -------------------------------------------------------------------------------
class Counter:
    def __init__(self, fn=fake_target):
        self.calls, self.fn = [], fn

    def __call__(self, q):
        self.calls.append(q)
        return self.fn(q)


def lines(path):
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def test_run_writes_results_report_and_meta(suite, runs_dir):
    r = run_suite(suite, "v1", target=fake_target, runs_dir=runs_dir)
    d = runs_dir / "v1"
    assert r.dir == d
    assert [row["id"] for row in lines(d / "results.jsonl")] == ["capital", "sum", "boom"]
    meta = json.loads((d / "run.json").read_text())
    assert meta["run"] == "v1" and meta["suite"] == "demo" and meta["repeat"] == 1
    assert meta["goldcheck"] == goldcheck.__version__ and meta["target"].endswith(":fake_target")
    summary = json.loads((d / "summary.json").read_text())
    assert summary["accuracy"] == pytest.approx(1 / 3) and summary["run"] == "v1"
    assert "## goldcheck: demo · run `v1`" in (d / "report.md").read_text()


def test_resume_skips_finished_cases(suite, runs_dir):
    first = Counter()
    run_suite(suite, "v1", target=first, ids=["capital"], runs_dir=runs_dir)
    assert first.calls == ["France"]
    second = Counter()
    r = run_suite(suite, "v1", target=second, runs_dir=runs_dir)
    assert sorted(second.calls) == ["2+2", "explode"] and r.skipped == 1
    assert len(r.results) == 3 and len(lines(runs_dir / "v1" / "results.jsonl")) == 3
    third = Counter()
    r = run_suite(suite, "v1", target=third, runs_dir=runs_dir)
    assert third.calls == [] and r.skipped == 3 and r.summary["cases"] == 3


def test_fresh_and_retry_errors(suite, runs_dir):
    run_suite(suite, "v1", target=fake_target, runs_dir=runs_dir)
    again = Counter()
    run_suite(suite, "v1", target=again, retry_errors=True, runs_dir=runs_dir)
    assert again.calls == ["explode"]
    fresh = Counter()
    run_suite(suite, "v1", target=fresh, fresh=True, runs_dir=runs_dir)
    assert sorted(fresh.calls) == ["2+2", "France", "explode"]


def test_changed_cases_rerun_and_deleted_cases_drop_out(write, runs_dir):
    path = write("gold.yaml", CASES)
    run_suite(load_suite(path), "v1", target=fake_target, runs_dir=runs_dir)
    path.write_text(
        CASES.replace("expected: 4", "expected: 5").replace(
            "  - {id: boom, input: explode, expected: anything, tags: [geo]}\n", ""
        )
    )
    c = Counter()
    r = run_suite(load_suite(path), "v1", target=c, runs_dir=runs_dir)
    assert c.calls == ["2+2"]
    assert [row["id"] for row in r.results] == ["capital", "sum"] and r.summary["accuracy"] == 1.0
    assert [row["id"] for row in lines(runs_dir / "v1" / "results.jsonl")] == ["capital", "sum"]


def test_a_line_cut_short_by_a_crash_is_ignored(suite, runs_dir):
    run_suite(suite, "v1", target=fake_target, runs_dir=runs_dir)
    path = runs_dir / "v1" / "results.jsonl"
    rows = path.read_text().splitlines()
    path.write_text("\n".join(rows[:2]) + "\n" + rows[2][:25])  # last write interrupted
    c = Counter()
    run_suite(suite, "v1", target=c, runs_dir=runs_dir)
    assert c.calls == ["explode"]


def test_repeat_measures_consistency(write, runs_dir):
    n = {"calls": 0}
    lock = threading.Lock()

    def coin(q):
        if q == "steady":
            return "yes"
        with lock:
            n["calls"] += 1
            return "yes" if n["calls"] % 2 else "no"

    s = load_suite(
        write(
            "s.yaml", "cases: [{id: steady, input: steady, expected: yes}, {id: coin, input: coin, expected: yes}]"
        )
    )
    r = run_suite(s, "rep", target=coin, repeat=4, runs_dir=runs_dir)
    assert len(r.results) == 8
    assert [(row["id"], row["rep"]) for row in r.results][:4] == [("steady", i) for i in range(4)]
    assert r.summary["accuracy"] == pytest.approx(6 / 8)
    assert r.summary["consistency"] == 0.5 and r.summary["flaky"] == ["coin"]
    again = Counter(coin)
    r2 = run_suite(s, "rep", target=again, runs_dir=runs_dir)  # repeat remembered from run.json
    assert again.calls == [] and r2.summary["repeat"] == 4


def test_on_start_and_on_result_callbacks(suite, runs_dir):
    seen = []
    run_suite(suite, "v1", target=fake_target, runs_dir=runs_dir, ids=["capital"])
    run_suite(
        suite,
        "v1",
        target=fake_target,
        runs_dir=runs_dir,
        on_start=lambda todo, skipped, repeat: seen.append(("start", todo, skipped, repeat)),
        on_result=lambda row, n, total: seen.append((row["id"], n, total)),
    )
    assert seen[0] == ("start", 2, 1, 1)
    assert {s[0] for s in seen[1:]} == {"sum", "boom"}  # finish order varies with workers
    assert [s[1:] for s in seen[1:]] == [(1, 2), (2, 2)]
