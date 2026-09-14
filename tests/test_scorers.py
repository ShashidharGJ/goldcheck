import math

import pytest

import goldcheck
from goldcheck.scorers import (
    REGISTRY,
    Score,
    check_expected,
    coerce,
    evaluate,
    extract_number,
    get_field,
    make_spec,
    normalize_text,
    parse_json_like,
)


def score(scorer, output, expected=None, input=None):
    """(score, passed, reason) after validating the spec the same way load_suite does."""
    spec = make_spec(scorer)
    check_expected(spec, expected, expected is not None)
    return evaluate(spec, output, expected, input)


def passes(scorer, output, expected=None, input=None) -> bool:
    return score(scorer, output, expected, input)[1]


def invalid(scorer, expected=None) -> str:
    with pytest.raises(ValueError) as e:
        spec = make_spec(scorer)
        check_expected(spec, expected, expected is not None)
    return str(e.value)


# ---- exact / normalized ------------------------------------------------------------------------
@pytest.mark.parametrize(
    "output,expected,ok",
    [
        ("Paris", "Paris", True),
        ("  Paris\n", "Paris", True),
        ("paris", "Paris", False),
        ("Paris.", "Paris", False),
        (42, 42, True),
        (42.0, 42, True),
        (True, 1, False),
        ({"a": [1, 2]}, {"a": [1, 2.0]}, True),
        ({"a": 1, "b": 2}, {"a": 1}, False),
        ("42", 42, False),
        (None, "x", False),
    ],
)
def test_exact(output, expected, ok):
    assert passes("exact", output, expected) is ok


@pytest.mark.parametrize(
    "output,expected,ok",
    [
        ("The answer is: Paris!", "the answer is paris", True),
        ("Don't", "dont", True),
        ("30-day window", "30 day window", True),
        ("a   b\n c", "a b c", True),
        ("ＰＡＲＩＳ", "paris", True),  # full-width letters, NFKC
        ("Paris", "Lyon", False),
        ("Paris is nice", "Paris", False),
    ],
)
def test_normalized(output, expected, ok):
    assert passes("normalized", output, expected) is ok
    assert normalize_text("  Hello,   World! ") == "hello world"


# ---- contains / not_contains ---------------------------------------------------------------------
def test_contains_is_case_and_whitespace_insensitive():
    assert passes("contains", "You have 30\n  DAYS to return.", "30 days")
    assert not passes({"type": "contains", "case_sensitive": True}, "30 DAYS", "30 days")


def test_contains_list_all_gives_partial_credit():
    s, ok, reason = score("contains", "Shipping is free.", ["free", "$50"])
    assert (s, ok) == (0.5, False)
    assert reason == "missing '$50'"
    assert passes({"type": "contains", "threshold": 0.5}, "Shipping is free.", ["free", "$50"])


def test_contains_any_mode():
    assert passes({"type": "contains", "mode": "any"}, "We ship to Canada", ["Canada", "Mexico"])
    s, ok, reason = score({"type": "contains", "mode": "any"}, "We ship to the US", ["Canada", "Mexico"])
    assert not ok and reason == "none of 2 found"


def test_contains_searches_structured_output_as_json():
    assert passes("contains", {"status": "shipped"}, "shipped")


def test_contains_validation():
    assert "quote it" in invalid("contains", False)  # YAML turned `no` into False
    assert "empty" in invalid("contains", [])
    assert "mapping" in invalid("contains", {"a": 1})
    assert "mode must be" in invalid({"type": "contains", "mode": "some"}, "x")
    assert "did you mean 'mode'" in invalid({"type": "contains", "mdoe": "any"}, "x")


def test_not_contains():
    assert passes("not_contains", "Please ask a doctor.", ["cure", "guarantee"])
    s, ok, reason = score("not_contains", "This will CURE you, guaranteed", ["cure", "refund"])
    assert not ok and s == 0.5 and "cure" in reason


# ---- regex -----------------------------------------------------------------------------------------
def test_regex():
    assert passes("regex", "Email support@stride.example today", r"support@[\w.]+")
    assert not passes("regex", "We open at 10AM", r"10\s?am")
    assert passes({"type": "regex", "ignore_case": True}, "We open at 10AM", r"10\s?am")
    assert not passes({"type": "regex", "pattern": r"^\d+$"}, "  123 ")
    assert passes({"type": "regex", "pattern": r"\d+", "full": True}, "  123 ")
    assert not passes({"type": "regex", "pattern": r"\d+", "full": True}, "123 apples")
    assert score("regex", "nothing", r"\d")[2] == r"no match for /\d/"


def test_regex_validation():
    assert "invalid regex" in invalid("regex", "([a-z")
    assert "needs a pattern" in invalid("regex")


# ---- number ----------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text,value",
    [
        ("$1,234.50", 1234.5),
        ("Total: 49.99 USD", 49.99),
        ("-3 degrees", -3.0),
        ("3-5 business days", 3.0),
        ("COVID-19", 19.0),
        ("gpt-4o costs .5 cents", 4.0),
        ("about .5", 0.5),
        ("1e3 rows", 1000.0),
        ("45%", 45.0),
        (7, 7.0),
        ("no digits", None),
        (True, None),
        (None, None),
    ],
)
def test_extract_number(text, value):
    assert extract_number(text) == value


def test_number_tolerances():
    assert passes("number", "The total is $49.99", 49.99)
    assert not passes("number", "The total is $50.00", 49.99)
    assert passes({"type": "number", "tol": 0.01}, "50.00", 49.99)
    assert passes({"type": "number", "rel": 0.05}, 104, 100)
    assert not passes({"type": "number", "rel": 0.05}, 106, 100)
    assert passes("number", 0.1 + 0.2, 0.3)  # float noise
    assert passes("number", "45%", "45%")


def test_number_reasons_and_validation():
    assert score("number", "no idea", 5)[2] == "no number found in output"
    assert score({"type": "number", "tol": 0.5}, 7, 5)[2] == "got 7, off by 2 (tolerance 0.5)"
    assert "numeric expected" in invalid("number", "five")
    assert "tol must be" in invalid({"type": "number", "tol": -1}, 5)


# ---- json_subset -----------------------------------------------------------------------------------
def test_json_subset_dicts():
    out = {"order_id": 123, "status": "shipped", "items": [{"sku": "A", "qty": 2}], "total": 49.99}
    assert passes("json_subset", out, {"status": "shipped"})
    assert passes("json_subset", out, {"items": [{"sku": "A"}], "total": 49.99})
    s, ok, reason = score("json_subset", out, {"status": "pending", "total": 49.99})
    assert (s, ok) == (0.5, False)
    assert reason == "$.status: expected 'pending', got 'shipped'"
    assert score("json_subset", out, {"carrier": "UPS"})[2] == "$.carrier: missing"


def test_json_subset_reads_json_from_text():
    assert passes("json_subset", '{"a": 1, "b": 2}', {"a": 1})
    assert passes("json_subset", 'Here you go:\n```json\n{"a": 1}\n```', {"a": 1})
    assert passes("json_subset", 'Sure! The result is {"a": 1} as requested.', {"a": 1})
    assert score("json_subset", "not json at all", {"a": 1})[2] == "output is not valid JSON"


def test_json_subset_is_strict_about_types_and_lists():
    assert not passes("json_subset", {"ok": 1}, {"ok": True})
    assert passes("json_subset", {"n": 1.0}, {"n": 1})
    assert not passes("json_subset", {"tags": ["a", "b", "c"]}, {"tags": ["a", "b"]})
    assert not passes("json_subset", {"a": "x"}, {"a": {"b": 1}})
    assert "mapping" in invalid("json_subset", "x")


# ---- set ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "output",
    [
        ["grey", "black", "blue"],
        "black, grey, blue",
        "Blue; Black; Grey.",
        "- black\n- grey\n- blue",
        "1. black\n2. grey\n3. blue",
        '["blue", "grey", "black"]',
    ],
)
def test_set_accepts_lists_and_text(output):
    assert passes("set", output, ["blue", "black", "grey"])


def test_set_reports_missing_and_extra():
    s, ok, reason = score("set", ["black", "red"], ["black", "grey"])
    assert not ok and math.isclose(s, 1 / 3)
    assert reason == "missing grey; unexpected red"
    assert passes({"type": "set", "allow_extra": True}, ["black", "grey", "red"], ["black", "grey"])
    assert not passes({"type": "set", "case_sensitive": True}, ["Black"], ["black"])
    assert passes("set", [6, 7.0, "8"], ["6", 7, 8.0])
    assert passes({"type": "set", "split": r",|\band\b"}, "black, grey and blue", ["black", "grey", "blue"])
    assert "non-empty list" in invalid("set", "black")


# ---- one_of ------------------------------------------------------------------------------------------
def test_one_of():
    assert passes("one_of", "Paris!", ["Paris", "Paris, France"])
    assert not passes("one_of", "It is Paris", ["Paris", "Paris, France"])
    assert passes({"type": "one_of", "match": "contains"}, "It is Paris", ["Paris", "Lyon"])
    assert passes({"type": "one_of", "match": "exact"}, 3, [1, 2, 3])
    assert score("one_of", "Rome", ["Paris", "Lyon"])[2] == "matched none of 2 accepted answers"
    assert "match must be" in invalid({"type": "one_of", "match": "fuzzy"}, ["a"])
    assert "non-empty list" in invalid("one_of", "a")


# ---- field, threshold, coerce, registry --------------------------------------------------------------
def test_field_extraction():
    out = {"order": {"total": 49.99, "lines": [{"sku": "A"}, {"sku": "B"}]}}
    assert passes({"type": "number", "field": "order.total"}, out, 49.99)
    assert passes({"type": "exact", "field": "order.lines.-1.sku"}, out, "B")
    assert passes({"type": "exact", "field": "a"}, '{"a": "x"}', "x")
    s, ok, reason = score({"type": "exact", "field": "order.tax"}, out, 1)
    assert not ok and reason == "field 'order.tax' not found in output"
    assert get_field("plain text", "a") == (False, None)


def test_parse_json_like():
    assert parse_json_like([1, 2]) == (True, [1, 2])
    assert parse_json_like("[1, 2] and more") == (True, [1, 2])
    assert parse_json_like(42) == (False, None)


def test_coerce():
    assert coerce(True) == Score(1.0, "")
    assert coerce(0.25) == Score(0.25, "")
    assert coerce(7) == Score(1.0, "")
    assert coerce(-1) == Score(0.0, "")
    assert coerce((False, "nope")) == Score(0.0, "nope")
    assert coerce(Score(0.5, "half")) == Score(0.5, "half")
    assert coerce({"score": 0.9, "reason": "close"}) == Score(0.9, "close")
    assert coerce(float("nan")) == Score(0.0, "")
    with pytest.raises(TypeError, match="return a bool"):
        coerce("yes")


def test_spec_errors():
    assert "did you mean 'contains'" in invalid("contians", "x")
    assert "needs a 'type'" in invalid({"tol": 1}, 1)
    assert "threshold must be" in invalid({"type": "contains", "threshold": 2}, "x")
    assert "needs an 'expected'" in invalid("contains")


def test_spec_round_trips_to_json():
    assert make_spec("contains").to_json() == "contains"
    assert make_spec({"type": "number", "tol": 0.1, "field": "t", "threshold": 0.5}).to_json() == {
        "type": "number",
        "tol": 0.1,
        "threshold": 0.5,
        "field": "t",
    }


def test_register_your_own_scorer():
    @goldcheck.scorer("starts_with_test")
    def starts_with(output, expected, input=None):
        return str(output).startswith(expected), f"input was {input}"

    try:
        s, ok, reason = score("starts_with_test", "Hello there", "Hello", input="hi")
        assert ok and reason == "input was hi"
        assert REGISTRY["starts_with_test"].params is None  # any options allowed
    finally:
        del REGISTRY["starts_with_test"]


def test_every_builtin_scorer_is_documented():
    expected = {"exact", "normalized", "contains", "not_contains", "regex", "number", "json_subset", "set"}
    expected |= {"one_of", "custom", "llm_judge"}
    assert expected <= set(REGISTRY)
    assert all(REGISTRY[name].summary for name in expected)
