"""Load and validate a gold set: a YAML suite file, or a JSONL file of cases."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .scorers import REGISTRY, ScorerSpec, check_expected, make_spec, suggest

SUITE_KEYS = ("name", "description", "target", "defaults", "judge", "timeout", "retries", "min_accuracy", "cases")
CASE_KEYS = ("id", "input", "expected", "scorer", "tags", "notes", "meta")
DEFAULT_KEYS = ("scorer", "tags")
DEFAULT_TIMEOUT_S = 60.0


class _Loader(yaml.SafeLoader):
    """SafeLoader with YAML 1.2 booleans: only true/false are booleans, so `expected: no` stays the text "no"."""


_Loader.yaml_implicit_resolvers = {
    k: [r for r in v if r[0] != "tag:yaml.org,2002:bool"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)


class SuiteError(ValueError):
    """The suite file is missing, malformed, or refers to something that doesn't exist."""


@dataclass
class Case:
    id: str
    input: Any
    expected: Any
    scorer: ScorerSpec
    tags: list[str] = field(default_factory=list)
    notes: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        """Changes when the input, expected value or scorer changes, so stale results are rerun on resume."""
        blob = json.dumps([self.input, self.expected, self.scorer.to_json()], sort_keys=True, default=str)
        return hashlib.sha1(blob.encode()).hexdigest()[:12]


@dataclass
class Suite:
    name: str
    cases: list[Case]
    target: str | None = None
    description: str = ""
    path: Path | None = None
    timeout: float | None = DEFAULT_TIMEOUT_S
    retries: int = 0
    min_accuracy: float | None = None
    judge: dict[str, Any] = field(default_factory=dict)

    @property
    def base_dirs(self) -> list[Path]:
        """Where target and custom-scorer imports are looked up: the suite's folder, then the current directory."""
        dirs = [self.path.parent.resolve()] if self.path else []
        cwd = Path.cwd().resolve()
        return dirs + ([cwd] if cwd not in dirs else [])

    def resolve_target(self, target: str | Callable | None = None) -> Callable:
        ref = target if target is not None else self.target
        if ref is None:
            raise SuiteError(
                f"{self.name}: no target. Add 'target: module:function' to the suite or pass --target"
            )
        if callable(ref):
            return ref
        return resolve_callable(ref, self.base_dirs, what="target")

    def select(self, tags: Iterable[str] | None = None, ids: Iterable[str] | None = None) -> list[Case]:
        cases = self.cases
        if ids:
            ids = [str(i) for i in ids]
            known = {c.id for c in cases}
            unknown = [i for i in ids if i not in known]
            if unknown:
                raise SuiteError(f"unknown case id {unknown[0]!r}{suggest(unknown[0], known)}")
            wanted = set(ids)
            cases = [c for c in cases if c.id in wanted]
        if tags:
            tags = set(tags)
            cases = [c for c in cases if tags & set(c.tags)]
        return cases


def resolve_callable(ref: str, base_dirs: list[Path], what: str = "target") -> Callable:
    """Import 'pkg.module:attr' or 'path/to/file.py:attr', looking in base_dirs first."""
    if not isinstance(ref, str) or ":" not in ref.strip(":") or ref.endswith(":"):
        raise SuiteError(f"{what} must look like 'module:function' or 'path/to/file.py:function', got {ref!r}")
    mod_ref, _, attr = ref.rpartition(":")
    if mod_ref.endswith(".py") or "/" in mod_ref or os.sep in mod_ref:
        p = Path(mod_ref).expanduser()
        candidates = [p] if p.is_absolute() else [Path.cwd() / p, *(d / p for d in base_dirs)]
        path = next((c for c in candidates if c.is_file()), None)
        if path is None:
            raise SuiteError(
                f"{what} file not found: {mod_ref} (looked in {', '.join(str(c.parent) for c in candidates)})"
            )
        module = _load_file(path.resolve())
    else:
        for d in reversed(base_dirs):
            if str(d) not in sys.path:
                sys.path.insert(0, str(d))
        try:
            module = importlib.import_module(mod_ref)
        except ModuleNotFoundError as e:
            if e.name and mod_ref.startswith(e.name):
                dirs = ", ".join(str(d) for d in base_dirs)
                raise SuiteError(
                    f"cannot import {what} module '{mod_ref}' (looked in {dirs} and sys.path)"
                ) from None
            raise
    obj: Any = module
    for part in attr.split("."):
        if not hasattr(obj, part):
            raise SuiteError(f"{what} module '{mod_ref}' has no attribute '{attr}'{suggest(part, dir(obj))}")
        obj = getattr(obj, part)
    if not callable(obj):
        raise SuiteError(f"{what} {ref!r} is not callable")
    return obj


def _load_file(path: Path):
    name = f"_goldcheck_{path.stem}_{hashlib.sha1(str(path).encode()).hexdigest()[:8]}"
    if name in sys.modules:
        return sys.modules[name]
    if str(path.parent) not in sys.path:
        sys.path.insert(0, str(path.parent))  # so the file can import its siblings
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SuiteError(f"cannot import {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module


# ---- loading ------------------------------------------------------------------------------------
def _read_jsonl(path: Path) -> list[Any]:
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError as e:
            raise SuiteError(f"{path}:{n}: invalid JSON ({e})") from None
    return rows


def _read_yaml(path: Path) -> Any:
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)  # _Loader is a SafeLoader
    except yaml.YAMLError as e:
        raise SuiteError(f"{path}: invalid YAML: {e}") from None


def _auto_scorer(expected: Any) -> str:
    if isinstance(expected, bool):
        return "exact"
    if isinstance(expected, int | float):
        return "number"
    if isinstance(expected, dict):
        return "json_subset"
    return "contains"


def _merge_scorer(default: Any, raw: Any) -> Any:
    """A case scorer overrides the default; same type (or no type) inherits the default's options."""
    if raw is None:
        return default
    if default is None:
        return raw
    d = {"type": default} if isinstance(default, str) else dict(default)
    r = {"type": raw} if isinstance(raw, str) else dict(raw) if isinstance(raw, dict) else raw
    if not isinstance(r, dict):
        return raw
    if "type" not in r or r["type"] == d.get("type"):
        return {**d, **r}
    return r


def _tags(raw: Any, where: str) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not all(isinstance(t, str | int) for t in raw):
        raise SuiteError(f"{where}: tags must be a list of strings, got {raw!r}")
    return [str(t) for t in raw]


def _build_case(raw: Any, n: int, defaults: dict, judge: dict, base_dirs: list[Path], where: str) -> Case:
    if not isinstance(raw, dict):
        raise SuiteError(
            f"{where}: case #{n} must be a mapping with id, input and expected, got {type(raw).__name__}"
        )
    if "id" not in raw or raw["id"] is None or str(raw["id"]).strip() == "":
        raise SuiteError(
            f"{where}: case #{n} has no 'id'. Every case needs a stable, unique id so runs can be "
            "resumed and compared"
        )
    cid = str(raw["id"]).strip()
    label = f"{where}: case '{cid}'"
    for key in raw:
        if key not in CASE_KEYS:
            raise SuiteError(
                f"{label}: unknown key '{key}'{suggest(key, CASE_KEYS)}. Allowed: {', '.join(CASE_KEYS)}"
            )
    if "input" not in raw:
        raise SuiteError(f"{label} has no 'input'")
    has_expected = "expected" in raw
    expected = raw.get("expected")
    scorer_raw = _merge_scorer(defaults.get("scorer"), raw.get("scorer"))
    if scorer_raw is None:
        if not has_expected:
            raise SuiteError(
                f"{label} has no 'expected'. Add one, or use a scorer that doesn't need it "
                "(custom, llm_judge, regex with a pattern)"
            )
        scorer_raw = _auto_scorer(expected)
    try:
        spec = make_spec(scorer_raw)
        if spec.type == "llm_judge" and judge:
            spec.params = {**judge, **spec.params}
        check_expected(spec, expected, has_expected)
        if spec.type == "custom":
            spec.resolved["fn"] = resolve_callable(spec.params["fn"], base_dirs, what="custom scorer")
    except (ValueError, TypeError) as e:
        raise SuiteError(f"{label}: {e}") from None
    meta = raw.get("meta") or {}
    if not isinstance(meta, dict):
        raise SuiteError(f"{label}: meta must be a mapping")
    default_tags = _tags(defaults.get("tags"), label)
    tags = default_tags + [t for t in _tags(raw.get("tags"), label) if t not in default_tags]
    return Case(cid, raw["input"], expected, spec, tags, str(raw.get("notes") or ""), meta)


def _number(value: Any, key: str, where: str, *, low: float = 0, high: float | None = None, integer=False):
    bad = (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or value < low
        or (high is not None and value > high)
    )
    if integer and not bad and int(value) != value:
        bad = True
    if bad:
        rng = f"between {low:g} and {high:g}" if high is not None else f">= {low:g}"
        raise SuiteError(f"{where}: {key} must be a {'whole ' if integer else ''}number {rng}, got {value!r}")
    return int(value) if integer else float(value)


def load_suite(path: str | os.PathLike) -> Suite:
    """Load a suite from YAML (`cases:` inline or a path to a .jsonl/.yaml file) or a bare JSONL file of cases."""
    path = Path(path)
    if not path.is_file():
        raise SuiteError(f"suite file not found: {path}")
    where = str(path)
    if path.suffix == ".jsonl":
        doc: Any = {"name": path.stem, "cases": _read_jsonl(path)}
    else:
        doc = _read_yaml(path)
    if isinstance(doc, list):
        doc = {"name": path.stem, "cases": doc}
    if not isinstance(doc, dict):
        raise SuiteError(f"{where}: expected a mapping with 'name' and 'cases' at the top level")
    for key in doc:
        if key not in SUITE_KEYS:
            raise SuiteError(
                f"{where}: unknown key '{key}'{suggest(key, SUITE_KEYS)}. Allowed: {', '.join(SUITE_KEYS)}"
            )

    cases_raw = doc.get("cases")
    if isinstance(cases_raw, str):
        cases_path = (path.parent / cases_raw).resolve()
        if not cases_path.is_file():
            raise SuiteError(f"{where}: cases file not found: {cases_raw}")
        cases_raw = _read_jsonl(cases_path) if cases_path.suffix == ".jsonl" else _read_yaml(cases_path)
    if not cases_raw:
        raise SuiteError(f"{where}: no cases. Add a 'cases:' list (or point it at a .jsonl file)")
    if not isinstance(cases_raw, list):
        raise SuiteError(f"{where}: 'cases' must be a list, got {type(cases_raw).__name__}")

    defaults = doc.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise SuiteError(f"{where}: defaults must be a mapping")
    for key in defaults:
        if key not in DEFAULT_KEYS:
            raise SuiteError(
                f"{where}: defaults has no key '{key}'{suggest(key, DEFAULT_KEYS)}. Allowed: "
                f"{', '.join(DEFAULT_KEYS)}"
            )
    judge = doc.get("judge") or {}
    if not isinstance(judge, dict):
        raise SuiteError(f"{where}: judge must be a mapping (model, base_url, api_key_env, ...)")
    judge_opts = REGISTRY["llm_judge"].params or frozenset()
    for key in judge:
        if key == "api_key":
            raise SuiteError(f"{where}: don't put API keys in the suite. Use judge.api_key_env: NAME_OF_ENV_VAR")
        if key not in judge_opts:
            raise SuiteError(f"{where}: judge has no option '{key}'{suggest(key, judge_opts)}")

    suite = Suite(
        name=str(doc.get("name") or path.stem),
        cases=[],
        target=doc.get("target"),
        description=str(doc.get("description") or ""),
        path=path.resolve(),
        judge=dict(judge),
    )
    if suite.target is not None and not isinstance(suite.target, str):
        raise SuiteError(f"{where}: target must be a string like 'module:function'")
    if doc.get("timeout") is not None:
        suite.timeout = _number(doc["timeout"], "timeout", where, low=0.001)
    elif "timeout" in doc:
        suite.timeout = None
    if doc.get("retries") is not None:
        suite.retries = _number(doc["retries"], "retries", where, integer=True)
    if doc.get("min_accuracy") is not None:
        suite.min_accuracy = _number(doc["min_accuracy"], "min_accuracy", where, high=1)

    seen: dict[str, int] = {}
    for n, raw in enumerate(cases_raw, 1):
        case = _build_case(raw, n, defaults, suite.judge, suite.base_dirs, where)
        if case.id in seen:
            raise SuiteError(f"{where}: duplicate case id '{case.id}' (cases #{seen[case.id]} and #{n})")
        seen[case.id] = n
        suite.cases.append(case)
    return suite
