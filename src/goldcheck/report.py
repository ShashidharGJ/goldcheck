"""Turn result rows into numbers (summary.json) and a readable report (report.md)."""

from __future__ import annotations

import json
import math
import os
from collections import OrderedDict
from pathlib import Path
from typing import Any

from .scorers import as_text

CRITICAL_TAG = "critical"


def percentile(values: list[float], q: float) -> float | None:
    """Linear interpolation between closest ranks (same as numpy's default). q in [0, 1]."""
    if not values:
        return None
    xs = sorted(values)
    k = (len(xs) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def summarize(
    rows: list[dict], *, suite: str | None = None, run: str | None = None, critical_tag: str = CRITICAL_TAG
) -> dict[str, Any]:
    by_case: OrderedDict[str, list[dict]] = OrderedDict()
    for r in rows:
        by_case.setdefault(str(r["id"]), []).append(r)
    attempts = len(rows)
    passed = sum(1 for r in rows if r.get("passed"))
    repeat = max((len(v) for v in by_case.values()), default=1)

    cases: dict[str, dict] = {}
    for cid, rs in by_case.items():
        k = sum(1 for r in rs if r.get("passed"))
        cases[cid] = {
            "passed": k == len(rs),
            "pass_rate": k / len(rs),
            "runs": len(rs),
            "tags": rs[0].get("tags") or [],
        }

    lat = [float(r.get("latency_s") or 0.0) for r in rows]
    costs = [float(r["cost_usd"]) for r in rows if r.get("cost_usd") is not None]
    tokens = [int(r["tokens"]) for r in rows if r.get("tokens") is not None]

    tags: dict[str, dict] = {}
    for r in rows:
        for t in r.get("tags") or []:
            d = tags.setdefault(t, {"passed": 0, "total": 0})
            d["total"] += 1
            d["passed"] += bool(r.get("passed"))
    for d in tags.values():
        d["accuracy"] = d["passed"] / d["total"]
    order = sorted(tags, key=lambda t: (t != critical_tag, t))

    failures = []
    for cid, rs in by_case.items():
        bad = [r for r in rs if not r.get("passed")]
        if bad:
            r = bad[0]
            failures.append(
                {
                    "id": cid,
                    "tags": r.get("tags") or [],
                    "failed_runs": len(bad),
                    "runs": len(rs),
                    "input": r.get("input"),
                    "expected": r.get("expected"),
                    "got": r.get("output"),
                    "reason": r.get("reason") or "",
                    "error": r.get("error"),
                }
            )
    failures.sort(key=lambda f: critical_tag not in f["tags"])

    expensive = []
    if costs:
        per_case = {
            cid: [r["cost_usd"] for r in rs if r.get("cost_usd") is not None] for cid, rs in by_case.items()
        }
        expensive = sorted(((cid, sum(v) / len(v)) for cid, v in per_case.items() if v), key=lambda x: -x[1])[:5]

    return {
        "suite": suite,
        "run": run,
        "cases": len(by_case),
        "attempts": attempts,
        "repeat": repeat,
        "passed": passed,
        "failed": attempts - passed,
        "accuracy": passed / attempts if attempts else 0.0,
        "cases_passed": sum(1 for c in cases.values() if c["passed"]),
        "consistency": (sum(1 for c in cases.values() if c["passed"]) / len(cases))
        if repeat > 1 and cases
        else None,
        "flaky": [cid for cid, c in cases.items() if 0 < c["pass_rate"] < 1],
        "mean_score": sum(float(r.get("score") or 0) for r in rows) / attempts if attempts else 0.0,
        "errors": sum(1 for r in rows if r.get("error")),
        "latency_s": {
            "p50": percentile(lat, 0.5),
            "p95": percentile(lat, 0.95),
            "max": max(lat, default=None),
            "mean": sum(lat) / len(lat) if lat else None,
        },
        "cost_usd": {
            "total": sum(costs) if costs else None,
            "per_answer": sum(costs) / len(costs) if costs else None,
            "answers_with_cost": len(costs),
            "most_expensive": [{"id": c, "cost_usd": v} for c, v in expensive],
        },
        "tokens": {
            "total": sum(tokens) if tokens else None,
            "per_answer": sum(tokens) / len(tokens) if tokens else None,
        },
        "by_tag": {t: tags[t] for t in order},
        "failures": failures,
        "case_results": cases,
    }


# ---- formatting ---------------------------------------------------------------------------------
def fmt_pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def fmt_money(x: float | None) -> str:
    if x is None:
        return "n/a"
    if x == 0:
        return "$0.00"
    if abs(x) >= 1:
        return f"${x:,.2f}"
    decimals = max(2, -math.floor(math.log10(abs(x))) + 1)
    return f"${x:.{decimals}f}"


def fmt_secs(x: float | None) -> str:
    if x is None:
        return "n/a"
    if x < 0.001:
        return "<1 ms"
    if x < 1:
        return f"{x * 1000:.0f} ms"
    return f"{x:.2f} s" if x < 60 else f"{x:.0f} s"


def clip(x: Any, n: int = 80) -> str:
    s = " ".join(as_text(x).split())
    return s if len(s) <= n else s[: n - 3] + "..."


def _cell(x: Any, n: int = 80) -> str:
    s = clip(x, n).replace("|", "\\|")
    return s or " "


def _title(s: dict) -> str:
    name = s.get("suite") or "suite"
    return f"{name} · run `{s['run']}`" if s.get("run") else name


def render_markdown(s: dict) -> str:
    acc = f"{fmt_pct(s['accuracy'])} ({s['passed']}/{s['attempts']})"
    lines = [f"## goldcheck: {_title(s)}", ""]
    if s["repeat"] > 1:
        lines += [
            f"**Accuracy {fmt_pct(s['accuracy'])}** over {s['attempts']} answers ({s['cases']} cases x "
            f"{s['repeat']} runs). **Consistency {fmt_pct(s['consistency'])}**: cases that passed every run.",
            "",
        ]
    else:
        lines += [f"**Accuracy {fmt_pct(s['accuracy'])}**: {s['passed']} of {s['cases']} cases passed.", ""]
    lat, cost, tok = s["latency_s"], s["cost_usd"], s["tokens"]
    lines += ["| metric | value |", "|---|---|", f"| cases | {s['cases']} |", f"| accuracy | {acc} |"]
    if s["repeat"] > 1:
        lines += [
            f"| consistency | {fmt_pct(s['consistency'])} ({s['cases_passed']}/{s['cases']}) |",
            f"| flaky cases | {len(s['flaky'])} |",
        ]
    lines += [
        f"| mean score | {s['mean_score']:.2f} |",
        f"| errors | {s['errors']} |",
        f"| latency p50 / p95 / max | {fmt_secs(lat['p50'])} / {fmt_secs(lat['p95'])} / {fmt_secs(lat['max'])} |",
        f"| total cost | {fmt_money(cost['total'])} |",
        f"| cost per answer | {fmt_money(cost['per_answer'])} |",
    ]
    if tok["total"] is not None:
        lines.append(f"| tokens | {tok['total']:,} ({tok['per_answer']:,.0f} per answer) |")
    if cost["total"] is not None and cost["answers_with_cost"] < s["attempts"]:
        lines.append(f"| answers with cost | {cost['answers_with_cost']}/{s['attempts']} |")

    if s["by_tag"]:
        lines += ["", "### By tag", "", "| tag | passed | accuracy |", "|---|---|---|"]
        lines += [
            f"| {t} | {d['passed']}/{d['total']} | {fmt_pct(d['accuracy'])} |" for t, d in s["by_tag"].items()
        ]

    if s["failures"]:
        lines += [
            "",
            f"### Failures ({len(s['failures'])})",
            "",
            "| case | tags | expected | got | why |",
            "|---|---|---|---|---|",
        ]
        for f in s["failures"]:
            runs = f" ({f['failed_runs']}/{f['runs']} runs)" if f["runs"] > 1 else ""
            got = f"ERROR {f['error']}" if f["error"] and f["got"] is None else f["got"]
            why = "" if f["error"] and f["got"] is None else f["reason"]
            lines.append(
                f"| `{f['id']}`{runs} | {_cell(', '.join(f['tags']))} | {_cell(f['expected'], 50)} | "
                f"{_cell(got)} | {_cell(why, 70)} |"
            )
    else:
        lines += ["", "No failures."]

    if s["flaky"]:
        lines += [
            "",
            "### Flaky cases",
            "",
            "Passed some runs and failed others: " + ", ".join(f"`{c}`" for c in s["flaky"]),
        ]
    if cost["most_expensive"]:
        lines += ["", "### Most expensive cases", "", "| case | cost per answer |", "|---|---|"]
        lines += [f"| `{e['id']}` | {fmt_money(e['cost_usd'])} |" for e in cost["most_expensive"]]
    return "\n".join(lines) + "\n"


def render_text(s: dict, report_path: Path | None = None) -> str:
    lat, cost, tok = s["latency_s"], s["cost_usd"], s["tokens"]
    out = [
        f"{_title(s).replace('`', '')} · {s['cases']} cases"
        + (f" x {s['repeat']} runs" if s["repeat"] > 1 else "")
    ]
    out.append(f"  accuracy     {fmt_pct(s['accuracy'])}  ({s['passed']}/{s['attempts']})")
    if s["repeat"] > 1:
        out.append(
            f"  consistency  {fmt_pct(s['consistency'])}  ({s['cases_passed']}/{s['cases']} cases passed "
            f"every run, {len(s['flaky'])} flaky)"
        )
    out.append(f"  mean score   {s['mean_score']:.2f}")
    out.append(f"  errors       {s['errors']}")
    out.append(
        f"  latency      p50 {fmt_secs(lat['p50'])} · p95 {fmt_secs(lat['p95'])} · max {fmt_secs(lat['max'])}"
    )
    if cost["total"] is not None:
        line = f"  cost         {fmt_money(cost['total'])} total · {fmt_money(cost['per_answer'])} per answer"
        if tok["total"] is not None:
            line += f" · {tok['total']:,} tokens"
        out.append(line)
    if s["by_tag"]:
        out.append(
            "  by tag       " + " · ".join(f"{t} {d['passed']}/{d['total']}" for t, d in s["by_tag"].items())
        )
    if s["failures"]:
        out.append("  failed       " + ", ".join(f["id"] for f in s["failures"]))
    if report_path is not None:
        out.append(f"  report       {report_path}")
    return "\n".join(out)


def append_step_summary(markdown: str) -> bool:
    """Append to the GitHub Actions job summary when running in Actions."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return False
    with open(path, "a", encoding="utf-8") as f:
        f.write(markdown.rstrip() + "\n\n")
    return True


def write_report(run_dir: str | os.PathLike, rows: list[dict], meta: dict | None = None) -> dict:
    """Write report.md and summary.json into the run folder and return the summary."""
    run_dir = Path(run_dir)
    meta = meta or {}
    s = summarize(rows, suite=meta.get("suite"), run=meta.get("run") or run_dir.name)
    s["target"] = meta.get("target")
    md = render_markdown(s)
    (run_dir / "report.md").write_text(md, encoding="utf-8")
    (run_dir / "summary.json").write_text(json.dumps(s, indent=1, default=str) + "\n", encoding="utf-8")
    return s
