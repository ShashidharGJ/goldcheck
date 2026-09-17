"""goldcheck command line.

  goldcheck run SUITE [--run NAME] [--target module:function] [--workers 4] [--repeat N] [--only-tag T]
                      [--ids a,b] [--fresh] [--retry-errors] [--timeout S] [--retries N] [--min-accuracy 0.9]
  goldcheck report [RUN]
  goldcheck compare BASE CANDIDATE [--max-drop 0.02] [--critical-tag critical]
  goldcheck validate SUITE

Exit codes: 0 ok, 1 a gate failed (accuracy below --min-accuracy, or compare found a regression),
2 bad input (suite errors, unknown run), 130 interrupted.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

from . import __version__
from .compare import compare_runs
from .judge import JudgeError, check_config
from .report import append_step_summary, fmt_pct, fmt_secs, render_markdown, render_text, write_report
from .runner import DEFAULT_RUNS_DIR, load_run, run_dir_for, run_suite
from .suite import SuiteError, load_suite


def _split(values: list[str] | None) -> list[str]:
    return [v.strip() for item in values or [] for v in item.split(",") if v.strip()]


def _latest_run(runs_dir: str) -> str:
    found = sorted(Path(runs_dir).glob("*/results.jsonl"), key=lambda p: p.stat().st_mtime)
    if not found:
        raise FileNotFoundError(f"no runs in {runs_dir}. Start one with: goldcheck run SUITE --run NAME")
    return found[-1].parent.name


def cmd_run(a: argparse.Namespace) -> int:
    suite = load_suite(a.suite)
    run = a.run or time.strftime("run-%Y%m%d-%H%M%S")
    min_acc = a.min_accuracy if a.min_accuracy is not None else suite.min_accuracy
    out_dir = Path(a.runs_dir) / run
    width, reps = [1], [1]
    id_width = max(len(c.id) for c in suite.cases)

    def on_start(todo: int, skipped: int, repeat: int) -> None:
        width[0], reps[0] = len(str(todo)), repeat
        note = f", skipping {skipped} already done (--fresh to rerun)" if skipped else ""
        print(f"{suite.name}: {todo} to run{note} -> {out_dir}", flush=True)

    def on_result(row: dict, n: int, total: int) -> None:
        if a.quiet:
            return
        status = "ERROR" if row.get("error") else ("PASS" if row["passed"] else "FAIL")
        label = f"{row['id']}#{row['rep'] + 1}" if reps[0] > 1 else row["id"]
        pad = id_width + (3 if reps[0] > 1 else 0)
        why = "" if row["passed"] else f"  {(row.get('error') or row.get('reason') or '')[:90]}"
        print(
            f"[{n:>{width[0]}}/{total}] {status:<5} {label:<{pad}}  {fmt_secs(row.get('latency_s'))}{why}",
            flush=True,
        )

    kwargs = {}
    if a.timeout is not None:
        kwargs["timeout"] = a.timeout if a.timeout > 0 else None
    try:
        result = run_suite(
            suite,
            run,
            target=a.target,
            workers=a.workers,
            repeat=a.repeat,
            tags=_split(a.only_tag),
            ids=_split(a.ids),
            fresh=a.fresh,
            retry_errors=a.retry_errors,
            retries=a.retries,
            runs_dir=a.runs_dir,
            on_result=on_result,
            on_start=on_start,
            **kwargs,
        )
    except KeyboardInterrupt:
        print(
            f"\ninterrupted. Finished answers are saved in {out_dir}; rerun the same command to resume.",
            file=sys.stderr,
        )
        return 130
    s = result.summary
    print()
    print(render_text(s, out_dir / "report.md"))
    if min_acc is not None and s["accuracy"] + 1e-9 < min_acc:
        print(f"\nFAIL: accuracy {fmt_pct(s['accuracy'])} is below the required {fmt_pct(min_acc)}")
        return 1
    return 0


def cmd_report(a: argparse.Namespace) -> int:
    run = a.run or _latest_run(a.runs_dir)
    meta, rows = load_run(run, a.runs_dir)
    run_dir = run_dir_for(run, a.runs_dir)
    s = write_report(run_dir, rows, meta)
    md = render_markdown(s)
    print(json.dumps(s, indent=1, default=str) if a.json else md.rstrip())
    if not a.json:
        print(f"\nWrote {run_dir / 'report.md'} and {run_dir / 'summary.json'}")
    append_step_summary(md)
    return 0


def cmd_compare(a: argparse.Namespace) -> int:
    c = compare_runs(a.base, a.candidate, max_drop=a.max_drop, critical_tag=a.critical_tag, runs_dir=a.runs_dir)
    print(json.dumps(c.to_dict(), indent=1, default=str) if a.json else c.to_text())
    append_step_summary(c.to_markdown())
    return 0 if c.ok else 1


def cmd_validate(a: argparse.Namespace) -> int:
    suite = load_suite(a.suite)
    if a.target or suite.target:
        suite.resolve_target(a.target)
    tags = Counter(t for c in suite.cases for t in c.tags)
    scorers = Counter(c.scorer.type for c in suite.cases)
    print(f"{suite.name}: {len(suite.cases)} cases, target {a.target or suite.target or '(none: pass --target)'}")
    print("  scorers  " + ", ".join(f"{k} {v}" for k, v in scorers.most_common()))
    if tags:
        print("  tags     " + ", ".join(f"{k} {v}" for k, v in sorted(tags.items())))
    judged = [c for c in suite.cases if c.scorer.type == "llm_judge"]
    if judged:
        try:
            check_config(judged[0].scorer.params)
        except JudgeError as e:
            print(f"  warning  {e}")
    print("OK")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="goldcheck", description="Regression tests for LLM apps, from a YAML gold set."
    )
    ap.add_argument("--version", action="version", version=f"goldcheck {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def runs_dir(p):
        p.add_argument(
            "--runs-dir", default=DEFAULT_RUNS_DIR, help=f"where runs are stored (default {DEFAULT_RUNS_DIR})"
        )

    r = sub.add_parser("run", help="run a suite against its target")
    r.add_argument("suite", help="suite file (.yaml) or cases file (.jsonl)")
    r.add_argument("--run", help="run name; reuse it to resume (default: a timestamp)")
    r.add_argument("--target", help="override the suite's target: module:function or path/to/file.py:function")
    r.add_argument("--workers", type=int, default=4, help="cases run in parallel (default 4)")
    r.add_argument("--repeat", type=int, help="run each case N times to measure consistency (default 1)")
    r.add_argument("--only-tag", action="append", metavar="TAG", help="only cases with this tag (repeatable)")
    r.add_argument("--ids", action="append", help="only these case ids, comma-separated")
    r.add_argument("--fresh", action="store_true", help="discard earlier results of this run")
    r.add_argument("--retry-errors", action="store_true", help="rerun cases that ended in an error")
    r.add_argument("--timeout", type=float, help="seconds per case, 0 for none (default: suite's, else 60)")
    r.add_argument("--retries", type=int, help="retries when the target raises (default: suite's, else 0)")
    r.add_argument("--min-accuracy", type=float, help="exit 1 if accuracy is below this (0-1)")
    r.add_argument("-q", "--quiet", action="store_true", help="don't print a line per case")
    runs_dir(r)
    r.set_defaults(func=cmd_run)

    p = sub.add_parser("report", help="write report.md and summary.json for a run")
    p.add_argument("run", nargs="?", help="run name or folder (default: the latest run)")
    p.add_argument("--json", action="store_true", help="print summary.json instead of markdown")
    runs_dir(p)
    p.set_defaults(func=cmd_report)

    c = sub.add_parser("compare", help="compare two runs and gate on regressions")
    c.add_argument("base", help="baseline run name, folder or results.jsonl")
    c.add_argument("candidate", help="candidate run name, folder or results.jsonl")
    c.add_argument("--max-drop", type=float, default=0.02, help="largest allowed accuracy drop (default 0.02)")
    c.add_argument("--critical-tag", default="critical", help="any regression of a case with this tag fails")
    c.add_argument("--json", action="store_true")
    runs_dir(c)
    c.set_defaults(func=cmd_compare)

    v = sub.add_parser("validate", help="check a suite loads and its target imports, without running it")
    v.add_argument("suite")
    v.add_argument("--target")
    v.set_defaults(func=cmd_validate)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return a.func(a)
    except (SuiteError, FileNotFoundError, ValueError) as e:
        print(f"goldcheck: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
