"""Run a suite against a target. Results go to .goldcheck/runs/<run>/results.jsonl, one line per answer.

Runs are resumable: rerun the same command and finished cases are skipped. A case is rerun if its
input, expected value or scorer changed since it was recorded.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import inspect
import json
import os
import platform
import queue
import threading
import time
import traceback
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .judge import JudgeError, check_config
from .output import _CURRENT, Output, _Usage
from .scorers import evaluate
from .suite import Case, Suite, SuiteError, load_suite

DEFAULT_RUNS_DIR = os.environ.get("GOLDCHECK_RUNS_DIR", ".goldcheck/runs")
RETRY_BACKOFF_S = 0.5
_UNSET: Any = object()


@dataclass
class RunResult:
    """What run_suite returns. ``results`` holds one dict per answer (see results.jsonl)."""

    suite: str
    run: str | None
    results: list[dict[str, Any]]
    summary: dict[str, Any]
    dir: Path | None = None
    skipped: int = 0
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def accuracy(self) -> float:
        return self.summary["accuracy"]

    @property
    def failures(self) -> list[dict[str, Any]]:
        return self.summary["failures"]


def run_dir_for(run: str | os.PathLike, runs_dir: str | os.PathLike = DEFAULT_RUNS_DIR) -> Path:
    """Accept a run name, a run folder or a results.jsonl path."""
    p = Path(run)
    if p.is_file():
        return p.parent
    if (p / "results.jsonl").is_file():
        return p
    return Path(runs_dir) / str(run)


def load_run(run: str | os.PathLike, runs_dir: str | os.PathLike = DEFAULT_RUNS_DIR) -> tuple[dict, list[dict]]:
    """Return (meta, rows) for a run. Later lines win when a case was recorded twice."""
    p = Path(run)
    results = p if p.is_file() else run_dir_for(run, runs_dir) / "results.jsonl"
    if not results.is_file():
        raise FileNotFoundError(f"no results for run '{run}' (looked for {results})")
    meta_path = results.parent / "run.json"
    meta = json.loads(meta_path.read_text()) if meta_path.is_file() else {}
    return meta, _read_rows(results)


def _read_rows(path: Path) -> list[dict]:
    rows: dict[tuple[str, int], dict] = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue  # a line cut short by a crash; the case will simply be rerun
                rows[(str(row["id"]), int(row.get("rep", 0)))] = row
    return list(rows.values())


def _plain(value: Any) -> Any:
    """Make pydantic models, dataclasses, tuples and sets JSON-friendly before scoring."""
    if hasattr(value, "model_dump") and callable(value.model_dump):
        return value.model_dump()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, tuple):
        return [_plain(v) for v in value]
    if isinstance(value, set | frozenset):
        return sorted(value, key=str)
    return value


async def _await(x):
    return await x


def _call(fn: Callable, inp: Any, timeout: float | None, name: str) -> dict:
    """Call the target in a daemon thread so a hung call can be abandoned after `timeout` seconds."""
    box: dict[str, Any] = {}

    def work():
        usage = _Usage()
        _CURRENT.set(usage)
        t0 = time.perf_counter()
        try:
            res = fn(inp)
            if inspect.isawaitable(res):
                res = asyncio.run(_await(res))
            box["value"] = res
        except BaseException as e:  # noqa: BLE001  - record anything the target raises
            box["error"] = f"{type(e).__name__}: {e}"[:500]
            box["traceback"] = traceback.format_exc()[-4000:]
        box["latency"] = time.perf_counter() - t0
        box["usage"] = usage

    th = threading.Thread(target=work, daemon=True, name=f"goldcheck-{name}")
    th.start()
    th.join(timeout)
    if th.is_alive():
        return {"timeout": True, "latency": float(timeout or 0)}
    return box


def execute_case(fn: Callable, case: Case, rep: int = 0, timeout: float | None = None, retries: int = 0) -> dict:
    """Run one case (with retries on exceptions, not on timeouts) and score it. Never raises."""
    tries, box = 0, {}
    for attempt in range(retries + 1):
        tries += 1
        box = _call(fn, copy.deepcopy(case.input), timeout, case.id)
        if "error" not in box:
            break
        if attempt < retries:
            time.sleep(RETRY_BACKOFF_S * 2**attempt)

    row: dict[str, Any] = {"id": case.id, "rep": rep, "passed": False, "score": 0.0, "reason": "", "error": None}
    value = cost = tokens = None
    meta: dict[str, Any] = {}
    if box.get("timeout"):
        row["error"] = f"TimeoutError: no answer after {timeout:g}s"
    elif "error" in box:
        row["error"] = box["error"]
        row["traceback"] = box["traceback"]
    else:
        value = box["value"]
        if isinstance(value, Output):
            value, cost, tokens, meta = value.value, value.cost_usd, value.tokens, dict(value.meta)
        usage: _Usage = box["usage"]
        if usage.calls:
            cost = (cost or 0.0) + usage.cost_usd
            tokens = (tokens or 0) + usage.tokens
        value = _plain(value)
        try:
            score, passed, reason = evaluate(case.scorer, value, case.expected, input=case.input)
            row.update(score=round(score, 4), passed=passed, reason=reason)
        except Exception as e:  # noqa: BLE001
            row["error"] = f"scorer error: {type(e).__name__}: {e}"[:500]
    if row["error"]:
        row["reason"] = row["error"]
    row.update(
        {
            "output": value,
            "expected": case.expected,
            "input": case.input,
            "tags": case.tags,
            "scorer": case.scorer.to_json(),
            "latency_s": round(box.get("latency", 0.0), 6),
            "cost_usd": cost,
            "tokens": tokens,
            "tries": tries,
            "case_hash": case.fingerprint,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
    )
    if meta:
        row["meta"] = meta
    return row


def _run_pool(fn: Callable, todo: list[tuple[Case, int]], workers: int, timeout, retries: int):
    """Yield result rows as they finish. Daemon threads, so Ctrl-C exits at once; written rows are kept."""
    jobs: queue.Queue = queue.Queue()
    done: queue.Queue = queue.Queue()
    stop = threading.Event()
    for item in todo:
        jobs.put(item)

    def worker():
        while not stop.is_set():
            try:
                case, rep = jobs.get_nowait()
            except queue.Empty:
                return
            try:
                done.put(execute_case(fn, case, rep, timeout, retries))
            except BaseException as e:  # noqa: BLE001  - a bug here must not hang the run
                done.put(
                    {
                        "id": case.id,
                        "rep": rep,
                        "passed": False,
                        "score": 0.0,
                        "tags": case.tags,
                        "error": f"goldcheck error: {type(e).__name__}: {e}",
                        "reason": "goldcheck error",
                        "output": None,
                        "expected": case.expected,
                        "input": case.input,
                        "scorer": case.scorer.to_json(),
                        "latency_s": 0.0,
                        "cost_usd": None,
                        "tokens": None,
                        "tries": 0,
                        "case_hash": case.fingerprint,
                    }
                )

    for i in range(min(max(1, workers), len(todo))):
        threading.Thread(target=worker, daemon=True, name=f"goldcheck-worker-{i}").start()
    try:
        for _ in range(len(todo)):
            yield done.get()
    finally:
        stop.set()


def _target_name(target: Any, suite: Suite) -> str | None:
    if isinstance(target, str):
        return target
    if callable(target):
        return f"{getattr(target, '__module__', '?')}:{getattr(target, '__qualname__', repr(target))}"
    return suite.target


def run_suite(
    suite: Suite | str | os.PathLike,
    run: str | None = None,
    *,
    target: str | Callable | None = None,
    workers: int = 4,
    repeat: int | None = None,
    tags: Iterable[str] | None = None,
    ids: Iterable[str] | None = None,
    fresh: bool = False,
    retry_errors: bool = False,
    timeout: float | None = _UNSET,
    retries: int | None = None,
    runs_dir: str | os.PathLike = DEFAULT_RUNS_DIR,
    on_result: Callable[[dict, int, int], None] | None = None,
    on_start: Callable[[int, int, int], None] | None = None,
) -> RunResult:
    """Run every case (optionally filtered by tag or id) and return the results and summary.

    With ``run=None`` nothing is written to disk. With a run name, results are appended to
    ``<runs_dir>/<run>/results.jsonl`` as they finish and the run can be resumed.
    ``on_start(to_run, skipped, repeat)`` and ``on_result(row, n_done, to_run)`` report progress.
    """
    from . import __version__
    from .report import summarize, write_report

    if not isinstance(suite, Suite):
        suite = load_suite(suite)
    fn = suite.resolve_target(target)
    timeout = suite.timeout if timeout is _UNSET else timeout
    retries = suite.retries if retries is None else retries
    cases = suite.select(tags, ids)
    if not cases:
        raise SuiteError(f"{suite.name}: no cases match the filters")
    for case in cases:
        if case.scorer.type == "llm_judge":
            try:
                check_config(case.scorer.params)
            except JudgeError as e:
                raise SuiteError(f"case '{case.id}': {e}") from None

    run_dir = results_path = None
    existing: dict[tuple[str, int], dict] = {}
    meta: dict[str, Any] = {}
    if run is not None:
        run_dir = Path(runs_dir) / run
        run_dir.mkdir(parents=True, exist_ok=True)
        results_path = run_dir / "results.jsonl"
        meta_path = run_dir / "run.json"
        if fresh and results_path.exists():
            results_path.unlink()
        if meta_path.is_file() and not fresh:
            meta = json.loads(meta_path.read_text())
        if results_path.is_file():
            existing = {(r["id"], int(r.get("rep", 0))): r for r in _read_rows(results_path)}
    repeat = int(repeat or meta.get("repeat") or 1)
    if repeat < 1:
        raise ValueError("repeat must be >= 1")

    todo: list[tuple[Case, int]] = []
    skipped = 0
    for case in cases:
        for rep in range(repeat):
            prev = existing.get((case.id, rep))
            if prev and prev.get("case_hash") == case.fingerprint and not (retry_errors and prev.get("error")):
                skipped += 1
            else:
                todo.append((case, rep))

    if run_dir is not None:
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        meta = {
            "run": run,
            "suite": suite.name,
            "suite_path": str(suite.path) if suite.path else None,
            "target": _target_name(target, suite),
            "repeat": repeat,
            "goldcheck": __version__,
            "python": platform.python_version(),
            "started_at": meta.get("started_at", now),
            "updated_at": now,
        }
        (run_dir / "run.json").write_text(json.dumps(meta, indent=1) + "\n")

    if on_start:
        on_start(len(todo), skipped, repeat)
    fresh_rows: dict[tuple[str, int], dict] = {}
    handle = results_path.open("a", encoding="utf-8") if results_path else None
    try:
        for n, row in enumerate(_run_pool(fn, todo, workers, timeout, retries), 1):
            fresh_rows[(row["id"], row["rep"])] = row
            if handle:
                handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                handle.flush()
            if on_result:
                on_result(row, n, len(todo))
    finally:
        if handle:
            handle.close()

    order = {c.id: i for i, c in enumerate(suite.cases)}
    if results_path is not None:
        merged = {**existing, **fresh_rows}
        rows = [r for k, r in merged.items() if k[0] in order and k[1] < repeat]
        rows.sort(key=lambda r: (order[r["id"]], r["rep"]))
        tmp = results_path.with_suffix(".jsonl.tmp")
        tmp.write_text(
            "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows), encoding="utf-8"
        )
        tmp.replace(results_path)
        summary = write_report(run_dir, rows, meta)
    else:
        rows = sorted(fresh_rows.values(), key=lambda r: (order[r["id"]], r["rep"]))
        summary = summarize(rows, suite=suite.name, run=None)
    return RunResult(suite.name, run, rows, summary, run_dir, skipped, meta)
