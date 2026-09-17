"""Compare two runs of the same suite: accuracy change, regressions (pass -> fail) and fixes (fail -> pass).

A case "passes" when every run of it passed (relevant with --repeat). Accuracy is compared on the
cases both runs have, so a run over a subset of ids still compares fairly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .report import CRITICAL_TAG, _cell, clip, fmt_money, fmt_pct, fmt_secs, percentile
from .runner import DEFAULT_RUNS_DIR, RunResult, load_run


@dataclass
class Comparison:
    base: str
    candidate: str
    base_accuracy: float
    candidate_accuracy: float
    common: int
    regressions: list[dict[str, Any]]
    fixes: list[dict[str, Any]]
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    max_drop: float = 0.02
    critical_tag: str = CRITICAL_TAG
    stats: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def delta(self) -> float:
        return self.candidate_accuracy - self.base_accuracy

    @property
    def critical_regressions(self) -> list[dict[str, Any]]:
        return [r for r in self.regressions if self.critical_tag in r["tags"]]

    @property
    def problems(self) -> list[str]:
        out = []
        if self.delta < -self.max_drop - 1e-9:
            out.append(f"accuracy dropped {-100 * self.delta:.1f} pts (allowed {100 * self.max_drop:.1f})")
        crit = self.critical_regressions
        if crit:
            noun = "case" if len(crit) == 1 else "cases"
            out.append(f"{self.critical_tag} {noun} regressed: " + ", ".join(r["id"] for r in crit))
        return out

    @property
    def ok(self) -> bool:
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        return {
            "base": self.base,
            "candidate": self.candidate,
            "ok": self.ok,
            "problems": self.problems,
            "base_accuracy": self.base_accuracy,
            "candidate_accuracy": self.candidate_accuracy,
            "delta": self.delta,
            "max_drop": self.max_drop,
            "common_cases": self.common,
            "regressions": self.regressions,
            "fixes": self.fixes,
            "added": self.added,
            "removed": self.removed,
            "stats": self.stats,
        }

    def _stat_rows(self) -> list[tuple[str, str, str]]:
        b, c = self.stats.get("base", {}), self.stats.get("candidate", {})
        rows = [
            ("latency p50", fmt_secs(b.get("p50")), fmt_secs(c.get("p50"))),
            ("latency p95", fmt_secs(b.get("p95")), fmt_secs(c.get("p95"))),
        ]
        if b.get("cost") is not None or c.get("cost") is not None:
            rows.append(("cost per answer", fmt_money(b.get("cost")), fmt_money(c.get("cost"))))
        return rows

    def to_text(self) -> str:
        sign = "+" if self.delta >= 0 else ""
        rows = [
            (
                "accuracy",
                f"{fmt_pct(self.base_accuracy)} -> {fmt_pct(self.candidate_accuracy)}  "
                f"({sign}{100 * self.delta:.1f} pts, allowed drop {100 * self.max_drop:.1f})",
            ),
            *((name, f"{b} -> {c}") for name, b, c in self._stat_rows()),
            ("regressions", f"{len(self.regressions)} (pass -> fail)"),
        ]
        out = [f"goldcheck compare: {self.base} -> {self.candidate} ({self.common} cases in both)"]
        out += [f"  {name:<16}{value}" for name, value in rows]
        for r in self.regressions:
            tags = f" [{', '.join(r['tags'])}]" if r["tags"] else ""
            why = r["error"] or r["reason"]
            out.append(f"    - {r['id']}{tags}: {clip(why, 70)}")
            if not r["error"]:
                out.append(f"      got: {clip(r['got'], 90)}")
        out.append(f"  {'fixes':<16}{len(self.fixes)} (fail -> pass)")
        for r in self.fixes:
            tags = f" [{', '.join(r['tags'])}]" if r["tags"] else ""
            out.append(f"    + {r['id']}{tags}")
        if self.added:
            out.append(f"  only in {self.candidate}: {', '.join(self.added)}")
        if self.removed:
            out.append(f"  only in {self.base}: {', '.join(self.removed)}")
        out.append(
            ("FAIL: " + "; ".join(self.problems))
            if self.problems
            else "OK: no critical regressions and accuracy within the allowed drop"
        )
        return "\n".join(out)

    def to_markdown(self) -> str:
        sign = "+" if self.delta >= 0 else ""
        status = "FAIL" if self.problems else "OK"
        lines = [
            f"## goldcheck compare: `{self.base}` → `{self.candidate}` ({status})",
            "",
            f"| | `{self.base}` | `{self.candidate}` |",
            "|---|---|---|",
            f"| accuracy | {fmt_pct(self.base_accuracy)} | {fmt_pct(self.candidate_accuracy)} "
            f"({sign}{100 * self.delta:.1f} pts) |",
        ]
        lines += [f"| {name} | {b} | {c} |" for name, b, c in self._stat_rows()]
        lines += [f"| cases compared | {self.common} | {self.common} |", ""]
        if self.regressions:
            lines += [
                f"### Regressions: pass → fail ({len(self.regressions)})",
                "",
                "| case | tags | expected | got | why |",
                "|---|---|---|---|---|",
            ]
            for r in self.regressions:
                got = f"ERROR {r['error']}" if r["error"] else r["got"]
                lines.append(
                    f"| `{r['id']}` | {_cell(', '.join(r['tags']))} | {_cell(r['expected'], 50)} | "
                    f"{_cell(got)} | {_cell('' if r['error'] else r['reason'], 70)} |"
                )
            lines.append("")
        if self.fixes:
            lines += [
                f"### Fixes: fail → pass ({len(self.fixes)})",
                "",
                ", ".join(f"`{r['id']}`" for r in self.fixes),
                "",
            ]
        if self.problems:
            lines.append("**FAIL:** " + "; ".join(self.problems) + ".")
        else:
            lines.append("**OK:** no critical regressions and accuracy within the allowed drop.")
        return "\n".join(lines) + "\n"


def _rows(x: Any, runs_dir, default_name: str) -> tuple[str, list[dict]]:
    if isinstance(x, RunResult):
        return x.run or default_name, x.results
    if isinstance(x, list):
        return default_name, x
    _, rows = load_run(x, runs_dir)
    p = Path(x)
    if p.is_file():
        return (p.parent.name if p.name == "results.jsonl" else p.stem), rows
    return (p.name if p.is_dir() else str(x)), rows


def _per_case(rows: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in rows:
        d = out.setdefault(str(r["id"]), {"rows": [], "passed": 0})
        d["rows"].append(r)
        d["passed"] += bool(r.get("passed"))
    for d in out.values():
        d["rate"] = d["passed"] / len(d["rows"])
        d["ok"] = d["passed"] == len(d["rows"])
    return out


def _stats(cases: dict[str, dict], ids: list[str]) -> dict[str, Any]:
    rows = [r for i in ids for r in cases[i]["rows"]]
    lat = [float(r.get("latency_s") or 0) for r in rows]
    costs = [float(r["cost_usd"]) for r in rows if r.get("cost_usd") is not None]
    return {
        "p50": percentile(lat, 0.5),
        "p95": percentile(lat, 0.95),
        "cost": sum(costs) / len(costs) if costs else None,
    }


def compare_runs(
    base: Any,
    candidate: Any,
    *,
    max_drop: float = 0.02,
    critical_tag: str = CRITICAL_TAG,
    runs_dir: str | os.PathLike = DEFAULT_RUNS_DIR,
) -> Comparison:
    """Compare two runs. Each can be a run name, a run folder, a results.jsonl path, a RunResult or a list of rows."""
    base_name, base_rows = _rows(base, runs_dir, "base")
    cand_name, cand_rows = _rows(candidate, runs_dir, "candidate")
    b, c = _per_case(base_rows), _per_case(cand_rows)
    common = [i for i in b if i in c]
    if not common:
        raise ValueError(f"runs '{base_name}' and '{cand_name}' have no case ids in common")

    def entry(cid: str) -> dict[str, Any]:
        rows = c[cid]["rows"]
        bad = next((r for r in rows if not r.get("passed")), rows[0])
        tags = list(dict.fromkeys((bad.get("tags") or []) + (b[cid]["rows"][0].get("tags") or [])))
        return {
            "id": cid,
            "tags": tags,
            "base_pass_rate": b[cid]["rate"],
            "candidate_pass_rate": c[cid]["rate"],
            "expected": bad.get("expected"),
            "got": bad.get("output"),
            "reason": bad.get("reason") or "",
            "error": bad.get("error"),
        }

    regressions = [entry(i) for i in common if b[i]["ok"] and not c[i]["ok"]]
    fixes = [entry(i) for i in common if not b[i]["ok"] and c[i]["ok"]]
    regressions.sort(key=lambda r: critical_tag not in r["tags"])
    return Comparison(
        base=base_name,
        candidate=cand_name,
        base_accuracy=sum(b[i]["rate"] for i in common) / len(common),
        candidate_accuracy=sum(c[i]["rate"] for i in common) / len(common),
        common=len(common),
        regressions=regressions,
        fixes=fixes,
        added=[i for i in c if i not in b],
        removed=[i for i in b if i not in c],
        max_drop=max_drop,
        critical_tag=critical_tag,
        stats={"base": _stats(b, common), "candidate": _stats(c, common)},
    )
