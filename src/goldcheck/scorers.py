"""Scorers compare a target's output with a case's expected value and return Score(score, reason).

``score`` is between 0 and 1. A case passes when ``score >= threshold`` (default 1.0, so partial
credit still fails unless you lower the threshold for that case). Register your own with::

    @goldcheck.scorer("starts_with")
    def starts_with(output, expected):
        return str(output).startswith(expected)
"""

from __future__ import annotations

import dataclasses
import difflib
import inspect
import json
import math
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NamedTuple


class Score(NamedTuple):
    score: float
    reason: str = ""


@dataclass
class ScorerDef:
    name: str
    fn: Callable[..., Any]
    needs_expected: bool = True
    params: frozenset[str] | None = None  # allowed options; None = anything goes
    validate: Callable[[Any, dict], None] | None = None
    summary: str = ""


REGISTRY: dict[str, ScorerDef] = {}
GENERIC_KEYS = ("type", "threshold", "field")


def scorer(name: str | None = None, *, needs_expected: bool = True, params=None, validate=None):
    """Register a scorer function ``fn(output, expected, **options)``.

    It may also accept ``input=`` to see the case input. Return a bool, a float in [0, 1],
    a ``(score, reason)`` tuple or a ``Score``.
    """

    def deco(fn):
        key = name or fn.__name__
        doc = (fn.__doc__ or "").strip().splitlines()
        REGISTRY[key] = ScorerDef(
            key,
            fn,
            needs_expected,
            frozenset(params) if params is not None else None,
            validate,
            doc[0] if doc else "",
        )
        return fn

    return deco


@dataclass
class ScorerSpec:
    """A scorer as written in the suite: its type, options, pass threshold and optional output field."""

    type: str
    params: dict[str, Any] = dataclasses.field(default_factory=dict)
    threshold: float = 1.0
    field: str | None = None
    resolved: dict[str, Any] = dataclasses.field(
        default_factory=dict, repr=False
    )  # e.g. imported custom functions

    def to_json(self) -> str | dict:
        if not self.params and self.threshold == 1.0 and self.field is None:
            return self.type
        out: dict[str, Any] = {"type": self.type, **self.params}
        if self.threshold != 1.0:
            out["threshold"] = self.threshold
        if self.field is not None:
            out["field"] = self.field
        return out


def suggest(word: str, options) -> str:
    match = difflib.get_close_matches(str(word), list(options), n=1, cutoff=0.6)
    return f" (did you mean '{match[0]}'?)" if match else ""


def make_spec(raw: Any) -> ScorerSpec:
    """Parse ``"contains"`` or ``{type: number, tol: 0.01}``. Raises ValueError with a readable message."""
    if isinstance(raw, str):
        raw = {"type": raw}
    if not isinstance(raw, dict):
        raise ValueError(
            f"scorer must be a name like 'contains' or a mapping with a 'type', got {type(raw).__name__}"
        )
    raw = dict(raw)
    name = raw.pop("type", None)
    if not name:
        raise ValueError("scorer mapping needs a 'type', e.g. {type: number, tol: 0.01}")
    if name not in REGISTRY:
        raise ValueError(
            f"unknown scorer '{name}'{suggest(name, REGISTRY)}. Available: {', '.join(sorted(REGISTRY))}"
        )
    threshold = raw.pop("threshold", 1.0)
    if isinstance(threshold, bool) or not isinstance(threshold, int | float) or not 0 <= threshold <= 1:
        raise ValueError(f"threshold must be a number between 0 and 1, got {threshold!r}")
    fld = raw.pop("field", None)
    if fld is not None and not isinstance(fld, str | int):
        raise ValueError(f"field must be a key or dotted path like 'order.total', got {fld!r}")
    defn = REGISTRY[name]
    if defn.params is not None:
        for key in raw:
            if key not in defn.params:
                opts = ", ".join(sorted(defn.params)) or "none"
                raise ValueError(
                    f"scorer '{name}' has no option '{key}'{suggest(key, defn.params)}; options: {opts}"
                )
    return ScorerSpec(name, raw, float(threshold), None if fld is None else str(fld))


def check_expected(spec: ScorerSpec, expected: Any, has_expected: bool) -> None:
    defn = REGISTRY[spec.type]
    if defn.needs_expected and not has_expected:
        raise ValueError(f"scorer '{spec.type}' needs an 'expected' value")
    if defn.validate is not None:
        defn.validate(expected, spec.params)


def evaluate(spec: ScorerSpec, output: Any, expected: Any, input: Any = None) -> tuple[float, bool, str]:
    """Score one output. Returns (score, passed, reason)."""
    value = output
    if spec.field is not None:
        found, value = get_field(output, spec.field)
        if not found:
            return 0.0, False, f"field '{spec.field}' not found in output"
    defn = REGISTRY[spec.type]
    raw = call_flexible(defn.fn, value, expected, input=input, **{**spec.params, **spec.resolved})
    s = coerce(raw)
    return s.score, s.score >= spec.threshold - 1e-9, s.reason


def call_flexible(fn: Callable, output: Any, expected: Any, /, **kwargs) -> Any:
    """Call fn(output, expected, ...) passing only the keyword arguments it accepts."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(output, expected, **kwargs)
    ps = sig.parameters
    if any(p.kind is p.VAR_KEYWORD for p in ps.values()):
        return fn(output, expected, **kwargs)
    return fn(output, expected, **{k: v for k, v in kwargs.items() if k in ps})


def coerce(raw: Any) -> Score:
    """Turn whatever a scorer returned into a Score clamped to [0, 1]."""
    reason = ""
    if isinstance(raw, Score):
        value, reason = raw
    elif isinstance(raw, tuple | list) and len(raw) == 2:
        value, reason = raw
    elif isinstance(raw, dict) and "score" in raw:
        value, reason = raw["score"], raw.get("reason", "")
    else:
        value = raw
    if isinstance(value, bool):
        value = 1.0 if value else 0.0
    if not isinstance(value, int | float):
        raise TypeError(
            f"scorer returned {type(raw).__name__}; return a bool, a float, (score, reason) or goldcheck.Score"
        )
    value = float(value)
    if math.isnan(value):
        value = 0.0
    return Score(min(1.0, max(0.0, value)), str(reason or ""))


# ---- helpers ------------------------------------------------------------------------------------
def as_text(x: Any) -> str:
    if x is None:
        return ""
    if isinstance(x, str):
        return x
    if isinstance(x, dict | list | tuple):
        return json.dumps(x, ensure_ascii=False, default=str)
    return str(x)


def short(x: Any, n: int = 60) -> str:
    s = repr(x) if isinstance(x, str) else as_text(x)
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 3] + "..."


_WS = re.compile(r"\s+")


def _squash(s: str) -> str:
    return _WS.sub(" ", s).strip()


def _prep(s: Any, case_sensitive: bool = False) -> str:
    s = _squash(unicodedata.normalize("NFKC", as_text(s)))
    return s if case_sensitive else s.casefold()


def normalize_text(x: Any) -> str:
    """Lower-case, drop apostrophes, turn other punctuation into spaces, collapse whitespace."""
    s = unicodedata.normalize("NFKC", as_text(x)).casefold()
    chars = []
    for ch in s:
        if ch in "'’":
            continue
        chars.append(" " if unicodedata.category(ch).startswith("P") else ch)
    return _squash("".join(chars))


def values_equal(a: Any, b: Any) -> bool:
    """Equality that treats 1 and 1.0 as equal, but True and 1 as different."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(values_equal(a[k], b[k]) for k in a)
    if isinstance(a, list | tuple) and isinstance(b, list | tuple):
        return len(a) == len(b) and all(values_equal(x, y) for x, y in zip(a, b))
    return a == b


def parse_json_like(x: Any) -> tuple[bool, Any]:
    """Read a dict/list from an object, a JSON string, a ```json fenced block, or the first {...} in text."""
    if isinstance(x, dict | list):
        return True, x
    if not isinstance(x, str):
        return False, None
    s = x.strip()
    candidates = [s]
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.S | re.I)
    if fence:
        candidates.append(fence.group(1).strip())
    for open_, close in (("{", "}"), ("[", "]")):
        i, j = s.find(open_), s.rfind(close)
        if 0 <= i < j:
            candidates.append(s[i : j + 1])
    for c in candidates:
        try:
            return True, json.loads(c)
        except ValueError:
            continue
    return False, None


def get_field(output: Any, path: str) -> tuple[bool, Any]:
    """Pull ``a.b.0`` out of a dict/list output (or a JSON string)."""
    ok, cur = parse_json_like(output)
    if not ok:
        return False, None
    for part in str(path).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and re.fullmatch(r"-?\d+", part) and -len(cur) <= int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False, None
    return True, cur


_NUM = re.compile(r"(?<![\w.])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?|(?<![\w.])[-+]?\.\d+")


def extract_number(x: Any) -> float | None:
    """The value itself if it's a number, else the first number in its text ('$1,234.50' -> 1234.5)."""
    if isinstance(x, bool) or x is None:
        return None
    if isinstance(x, int | float):
        return float(x)
    m = _NUM.search(as_text(x))
    return float(m.group(0).replace(",", "")) if m else None


def _fmt(x: float) -> str:
    return f"{x:g}"


# ---- validators ---------------------------------------------------------------------------------
def _text_needles(expected: Any, params: dict) -> None:
    if isinstance(expected, dict):
        raise ValueError("expected must be a string or a list of strings, not a mapping")
    if isinstance(expected, list | tuple) and not expected:
        raise ValueError("expected list is empty")
    items = expected if isinstance(expected, list | tuple) else [expected]
    if any(isinstance(i, bool) for i in items):
        raise ValueError('expected is a boolean; quote it if you meant text, e.g. expected: "false"')
    if "mode" in params and params["mode"] not in ("all", "any"):
        raise ValueError(f"mode must be 'all' or 'any', got {params['mode']!r}")


def _validate_regex(expected: Any, params: dict) -> None:
    pattern = params.get("pattern", expected)
    if not isinstance(pattern, str) or isinstance(pattern, bool):
        raise ValueError("regex needs a pattern string in 'expected' or in the 'pattern' option")
    try:
        re.compile(pattern)
    except re.error as e:
        raise ValueError(f"invalid regex {pattern!r}: {e}") from None


def _validate_number(expected: Any, params: dict) -> None:
    if extract_number(expected) is None:
        raise ValueError(f"number needs a numeric expected value, got {expected!r}")
    for key in ("tol", "rel"):
        v = params.get(key, 0)
        if isinstance(v, bool) or not isinstance(v, int | float) or v < 0:
            raise ValueError(f"{key} must be a number >= 0, got {v!r}")


def _validate_mapping_or_list(expected: Any, params: dict) -> None:
    if not isinstance(expected, dict | list):
        raise ValueError(f"json_subset needs a mapping (or list) as expected, got {type(expected).__name__}")


def _validate_list(name: str):
    def check(expected: Any, params: dict) -> None:
        if not isinstance(expected, list | tuple) or not expected:
            raise ValueError(f"{name} needs a non-empty list as expected")
        if name == "one_of" and params.get("match", "normalized") not in ("exact", "normalized", "contains"):
            raise ValueError(f"match must be 'exact', 'normalized' or 'contains', got {params['match']!r}")
        if name == "set" and "split" in params:
            try:
                re.compile(params["split"])
            except (re.error, TypeError) as e:
                raise ValueError(f"invalid split regex {params['split']!r}: {e}") from None

    return check


def _validate_custom(expected: Any, params: dict) -> None:
    if not isinstance(params.get("fn"), str):
        raise ValueError("custom needs fn: 'module:function' (or 'path/to/file.py:function')")


# ---- built-in scorers ---------------------------------------------------------------------------
@scorer("exact")
def exact(output, expected):
    """Equal after trimming surrounding whitespace (strings), or equal values (numbers, dicts, lists)."""
    if isinstance(expected, str):
        ok = as_text(output).strip() == expected.strip()
    else:
        ok = values_equal(output, expected)
    return Score(1.0 if ok else 0.0, "exact match" if ok else "not an exact match")


@scorer("normalized")
def normalized(output, expected):
    """Equal after lower-casing and ignoring punctuation and extra whitespace."""
    ok = normalize_text(output) == normalize_text(expected)
    return Score(1.0 if ok else 0.0, "match after normalizing" if ok else "differs after normalizing")


@scorer("contains", params={"mode", "case_sensitive"}, validate=_text_needles)
def contains(output, expected, mode="all", case_sensitive=False):
    """Output contains the expected text (or all/any of a list). Case-insensitive by default."""
    hay = _prep(output, case_sensitive)
    needles = [as_text(n) for n in (expected if isinstance(expected, list | tuple) else [expected])]
    found = [n for n in needles if _prep(n, case_sensitive) in hay]
    missing = [n for n in needles if n not in found]
    if mode == "any":
        return Score(1.0, f"found {found[0]!r}") if found else Score(0.0, f"none of {len(needles)} found")
    if not missing:
        return Score(1.0, "found all" if len(needles) > 1 else f"found {needles[0]!r}")
    return Score(len(found) / len(needles), "missing " + ", ".join(repr(m) for m in missing))


@scorer("not_contains", params={"case_sensitive"}, validate=_text_needles)
def not_contains(output, expected, case_sensitive=False):
    """Output contains none of the given strings (for things the app must never say)."""
    hay = _prep(output, case_sensitive)
    needles = [as_text(n) for n in (expected if isinstance(expected, list | tuple) else [expected])]
    found = [n for n in needles if _prep(n, case_sensitive) in hay]
    if not found:
        return Score(1.0, "none found")
    return Score(1 - len(found) / len(needles), "found forbidden " + ", ".join(repr(f) for f in found))


@scorer("regex", needs_expected=False, params={"pattern", "ignore_case", "full"}, validate=_validate_regex)
def regex(output, expected=None, pattern=None, ignore_case=False, full=False):
    """Output matches a regular expression (re.search, or the whole output with full: true)."""
    pat = pattern if pattern is not None else expected
    flags = re.IGNORECASE if ignore_case else 0
    text = as_text(output)
    m = re.fullmatch(pat, text.strip(), flags) if full else re.search(pat, text, flags)
    return Score(1.0, f"matched {short(m.group(0), 40)}") if m else Score(0.0, f"no match for /{pat}/")


@scorer("number", params={"tol", "rel"}, validate=_validate_number)
def number(output, expected, tol=0.0, rel=0.0):
    """Numbers equal within an absolute (tol) or relative (rel) tolerance. Reads the first number in text."""
    want = extract_number(expected)
    got = extract_number(output)
    if got is None:
        return Score(0.0, "no number found in output")
    allowed = max(float(tol), float(rel) * abs(want))
    diff = abs(got - want)
    if diff <= allowed + 1e-9:
        return Score(1.0, f"{_fmt(got)} matches {_fmt(want)}" + (f" within {_fmt(allowed)}" if allowed else ""))
    return Score(0.0, f"got {_fmt(got)}, off by {_fmt(diff)} (tolerance {_fmt(allowed)})")


def _leaves(x: Any) -> int:
    if isinstance(x, dict):
        return sum(_leaves(v) for v in x.values())
    if isinstance(x, list):
        return sum(_leaves(v) for v in x)
    return 1


def _subset(exp: Any, got: Any, path: str, problems: list[str]) -> tuple[int, int]:
    if isinstance(exp, dict):
        if not isinstance(got, dict):
            problems.append(f"{path}: expected an object, got {short(got, 30)}")
            return 0, _leaves(exp)
        matched = total = 0
        for k, v in exp.items():
            if k not in got:
                problems.append(f"{path}.{k}: missing")
                total += _leaves(v)
                continue
            m, t = _subset(v, got[k], f"{path}.{k}", problems)
            matched, total = matched + m, total + t
        return matched, total
    if isinstance(exp, list):
        if not isinstance(got, list) or len(got) != len(exp):
            problems.append(f"{path}: expected a list of {len(exp)}, got {short(got, 30)}")
            return 0, _leaves(exp)
        matched = total = 0
        for i, (e, g) in enumerate(zip(exp, got)):
            m, t = _subset(e, g, f"{path}[{i}]", problems)
            matched, total = matched + m, total + t
        return matched, total
    if values_equal(got, exp):
        return 1, 1
    problems.append(f"{path}: expected {short(exp, 30)}, got {short(got, 30)}")
    return 0, 1


@scorer("json_subset", validate=_validate_mapping_or_list)
def json_subset(output, expected):
    """Every key in expected is in the output with the same value (output may be a dict or JSON text)."""
    ok, data = parse_json_like(output)
    if not ok:
        return Score(0.0, "output is not valid JSON")
    problems: list[str] = []
    matched, total = _subset(expected, data, "$", problems)
    if not problems:
        return Score(1.0, f"all {total} fields match")
    more = f" (+{len(problems) - 2} more)" if len(problems) > 2 else ""
    return Score(matched / total if total else 0.0, "; ".join(problems[:2]) + more)


def _norm_item(v: Any, case_sensitive: bool) -> str:
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    s = _squash(as_text(v)).strip("\"'").rstrip(".").strip()
    return s if case_sensitive else s.casefold()


def _items(output: Any, split: str) -> list:
    if output is None:
        return []
    if isinstance(output, list | tuple | set | frozenset):
        return list(output)
    if isinstance(output, str):
        ok, data = parse_json_like(output)
        if ok and isinstance(data, list):
            return data
        parts = re.split(split, output)
        return [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", p) for p in parts]
    return [output]


@scorer("set", params={"case_sensitive", "allow_extra", "split"}, validate=_validate_list("set"))
def set_(output, expected, case_sensitive=False, allow_extra=False, split=r"[,;\n]"):
    """Same items in any order. Output may be a list, a JSON list, or comma/newline separated text."""
    want = {_norm_item(v, case_sensitive) for v in expected}
    got = {_norm_item(v, case_sensitive) for v in _items(output, split)} - {""}
    missing, extra = sorted(want - got), sorted(got - want)
    if allow_extra:
        score = len(want & got) / len(want)
        extra = []
    else:
        score = len(want & got) / len(want | got)
    parts = []
    if missing:
        parts.append("missing " + ", ".join(missing))
    if extra:
        parts.append("unexpected " + ", ".join(extra))
    return Score(score, "; ".join(parts) or f"all {len(want)} items match")


@scorer("one_of", params={"match"}, validate=_validate_list("one_of"))
def one_of(output, expected, match="normalized"):
    """Output matches any one of several accepted answers."""
    for opt in expected:
        if match == "exact":
            ok = as_text(output).strip() == opt.strip() if isinstance(opt, str) else values_equal(output, opt)
        elif match == "contains":
            ok = _prep(opt) in _prep(output)
        else:
            ok = normalize_text(output) == normalize_text(opt)
        if ok:
            return Score(1.0, f"matched {short(opt, 40)}")
    return Score(0.0, f"matched none of {len(expected)} accepted answers")


@scorer("custom", needs_expected=False, validate=_validate_custom)
def custom(output, expected=None, *, fn, input=None, **options):
    """Your own function, given as fn: 'module:function'. Returns bool, float or (score, reason)."""
    if not callable(fn):
        raise TypeError(f"custom scorer function {fn!r} was not resolved; load the suite with load_suite()")
    return call_flexible(fn, output, expected, input=input, **options)


from . import judge as _judge  # noqa: E402,F401  (registers llm_judge)
