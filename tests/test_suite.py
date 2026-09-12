import pytest

from goldcheck import SuiteError, load_suite
from goldcheck.scorers import evaluate
from goldcheck.suite import resolve_callable

SUITE = """
name: support-bot
description: demo
target: faq_bot:answer
timeout: 5
retries: 2
min_accuracy: 0.9
defaults: {scorer: contains, tags: [smoke]}
cases:
  - id: refund-window
    input: "How long do I have to return shoes?"
    expected: "30 days"
    tags: [policy, critical]
    notes: the number matters
  - id: order-total
    input: {order_id: 123}
    expected: 49.99
    scorer: {type: number, tol: 0.01}
  - id: 7
    input: hi
    expected: hello
"""


def test_loads_a_suite(write):
    s = load_suite(write("gold.yaml", SUITE))
    assert (s.name, s.description, s.target, s.timeout, s.retries, s.min_accuracy) == (
        "support-bot",
        "demo",
        "faq_bot:answer",
        5.0,
        2,
        0.9,
    )
    a, b, c = s.cases
    assert a.id == "refund-window" and a.scorer.type == "contains" and a.tags == ["smoke", "policy", "critical"]
    assert a.notes == "the number matters"
    assert b.input == {"order_id": 123} and b.scorer.type == "number" and b.scorer.params == {"tol": 0.01}
    assert c.id == "7"  # ids are always strings


def test_auto_scorer_by_expected_type(write):
    s = load_suite(
        write(
            "s.yaml",
            """
            cases:
              - {id: a, input: q, expected: Paris}
              - {id: b, input: q, expected: 3.5}
              - {id: c, input: q, expected: {k: v}}
              - {id: d, input: q, expected: true}
              - {id: e, input: q, expected: [x, y]}
            """,
        )
    )
    assert [c.scorer.type for c in s.cases] == ["contains", "number", "json_subset", "exact", "contains"]
    assert s.name == "s" and s.timeout == 60.0 and s.retries == 0


def test_default_scorer_options_are_inherited(write):
    s = load_suite(
        write(
            "s.yaml",
            """
            defaults: {scorer: {type: number, tol: 0.5}}
            cases:
              - {id: a, input: q, expected: 1}
              - {id: b, input: q, expected: 1, scorer: {tol: 0.01}}
              - {id: c, input: q, expected: 1, scorer: number}
              - {id: d, input: q, expected: "1", scorer: exact}
            """,
        )
    )
    assert [c.scorer.to_json() for c in s.cases] == [
        {"type": "number", "tol": 0.5},
        {"type": "number", "tol": 0.01},
        {"type": "number", "tol": 0.5},
        "exact",
    ]


def test_jsonl_cases(write):
    write(
        "cases.jsonl", '{"id": "a", "input": "q", "expected": "x"}\n\n{"id": "b", "input": "q", "expected": 2}\n'
    )
    bare = load_suite(write("cases.jsonl", '{"id": "a", "input": "q", "expected": "x"}\n'))
    assert bare.name == "cases" and bare.target is None and len(bare.cases) == 1
    write("more.jsonl", '{"id": "a", "input": "q", "expected": "x"}\n{"id": "b", "input": "q", "expected": 2}\n')
    linked = load_suite(write("suite.yaml", "name: linked\ncases: more.jsonl\n"))
    assert [c.id for c in linked.cases] == ["a", "b"]
    listed = load_suite(write("list.yaml", "- {id: a, input: q, expected: x}\n"))
    assert listed.name == "list" and len(listed.cases) == 1


@pytest.mark.parametrize(
    "text,message",
    [
        ("cases: [\n", "invalid YAML"),
        ("just a string", "expected a mapping"),
        ("name: x\n", "no cases"),
        ("cases: {a: 1}", "'cases' must be a list"),
        ("cases: [hello]", "case #1 must be a mapping"),
        ("cases: [{input: q, expected: x}]", "case #1 has no 'id'"),
        (
            "cases: [{id: a, input: q, expected: x}, {id: a, input: r, expected: y}]",
            "duplicate case id 'a' (cases #1 and #2)",
        ),
        ("cases: [{id: a, expected: x}]", "case 'a' has no 'input'"),
        ("cases: [{id: a, input: q}]", "case 'a' has no 'expected'"),
        ("cases: [{id: a, input: q, expect: x}]", "unknown key 'expect' (did you mean 'expected'?)"),
        ("name: x\ncase: []", "unknown key 'case' (did you mean 'cases'?)"),
        (
            "cases: [{id: a, input: q, expected: x, scorer: contians}]",
            "unknown scorer 'contians' (did you mean 'contains'?)",
        ),
        ("cases: [{id: a, input: q, expected: x, scorer: {type: contains, mdoe: any}}]", "did you mean 'mode'"),
        ("cases: [{id: a, input: q, expected: false, scorer: contains}]", "quote it"),
        ("cases: [{id: a, input: q, expected: '([a-z', scorer: regex}]", "invalid regex"),
        ("cases: [{id: a, input: q, expected: lots, scorer: number}]", "numeric expected"),
        ("cases: [{id: a, input: q, expected: a, scorer: one_of}]", "non-empty list"),
        ("cases: [{id: a, input: q, expected: a, scorer: {type: contains, threshold: 1.5}}]", "threshold must be"),
        ("cases: [{id: a, input: q, expected: a, tags: {x: 1}}]", "tags must be a list"),
        (
            "min_accuracy: 90\ncases: [{id: a, input: q, expected: a}]",
            "min_accuracy must be a number between 0 and 1",
        ),
        ("timeout: -1\ncases: [{id: a, input: q, expected: a}]", "timeout must be"),
        ("retries: 1.5\ncases: [{id: a, input: q, expected: a}]", "retries must be a whole number"),
        ("defaults: {scorrer: exact}\ncases: [{id: a, input: q, expected: a}]", "did you mean 'scorer'"),
        ("target: 3\ncases: [{id: a, input: q, expected: a}]", "target must be a string"),
        ("cases: missing.jsonl", "cases file not found"),
    ],
)
def test_helpful_errors(write, text, message):
    path = write("bad.yaml", text)
    with pytest.raises(SuiteError) as e:
        load_suite(path)
    assert message in str(e.value)
    assert str(path) in str(e.value)  # every message says which file


def test_missing_file_and_bad_jsonl(write, tmp_path):
    with pytest.raises(SuiteError, match="suite file not found"):
        load_suite(tmp_path / "nope.yaml")
    with pytest.raises(SuiteError, match=r"cases.jsonl:2: invalid JSON"):
        load_suite(write("cases.jsonl", '{"id": "a", "input": "q", "expected": "x"}\n{"id": b}\n'))


def test_yes_no_on_off_stay_text(write):
    s = load_suite(
        write("s.yaml", "cases: [{id: a, input: q, expected: no}, {id: b, input: on, expected: [yes, off]}]")
    )
    assert s.cases[0].expected == "no" and s.cases[0].scorer.type == "contains"
    assert s.cases[1].input == "on" and s.cases[1].expected == ["yes", "off"]
    assert load_suite(write("t.yaml", "cases: [{id: a, input: q, expected: true}]")).cases[0].expected is True


def test_timeout_null_means_no_timeout(write):
    assert load_suite(write("s.yaml", "timeout: null\ncases: [{id: a, input: q, expected: a}]")).timeout is None


# ---- importing targets ----------------------------------------------------------------------------
def test_target_is_imported_from_the_suite_folder(write, module_name, tmp_path, monkeypatch):
    write(f"app/{module_name}.py", "def answer(q):\n    return q.upper()\n")
    suite = load_suite(
        write("app/gold.yaml", f"target: {module_name}:answer\ncases: [{{id: a, input: q, expected: Q}}]")
    )
    monkeypatch.chdir(tmp_path)  # cwd is NOT the suite folder
    assert suite.resolve_target()("hi") == "HI"


def test_target_by_file_path_relative_to_cwd_or_suite(write, tmp_path, monkeypatch):
    write("src/helper_mod_for_test.py", "SUFFIX = '!'\n")
    write("src/bot.py", "from helper_mod_for_test import SUFFIX\n\ndef answer(q):\n    return q + SUFFIX\n")
    suite = load_suite(write("evals/gold.yaml", "cases: [{id: a, input: q, expected: q}]"))
    monkeypatch.chdir(tmp_path)
    assert suite.resolve_target("src/bot.py:answer")("hi") == "hi!"  # sibling imports work
    assert suite.resolve_target("../src/bot.py:answer")("yo") == "yo!"  # relative to the suite folder


def test_target_errors(write, module_name):
    write(f"{module_name}.py", "VALUE = 3\n\ndef answer(q):\n    return q\n")
    write("broken_dep_mod_for_test.py", "import a_module_that_does_not_exist\n")
    suite = load_suite(write("gold.yaml", "cases: [{id: a, input: q, expected: q}]"))
    with pytest.raises(SuiteError, match="no target"):
        suite.resolve_target()
    with pytest.raises(SuiteError, match="must look like 'module:function'"):
        suite.resolve_target("faq_bot.answer")
    with pytest.raises(SuiteError, match="cannot import target module 'nope_not_here'"):
        suite.resolve_target("nope_not_here:answer")
    with pytest.raises(SuiteError, match="has no attribute 'answr' \\(did you mean 'answer'\\?\\)"):
        suite.resolve_target(f"{module_name}:answr")
    with pytest.raises(SuiteError, match="is not callable"):
        suite.resolve_target(f"{module_name}:VALUE")
    with pytest.raises(SuiteError, match="target file not found"):
        suite.resolve_target("missing/bot.py:answer")
    with pytest.raises(ModuleNotFoundError, match="a_module_that_does_not_exist"):  # the real error, not ours
        suite.resolve_target("broken_dep_mod_for_test:answer")


def test_custom_scorer_resolved_from_suite_folder(write, module_name):
    write(
        f"{module_name}.py",
        "def polite(output, expected, input=None, word='please'):\n"
        "    return (word in output, f'asked: {input}')\n",
    )
    suite = load_suite(
        write(
            "gold.yaml",
            f"cases: [{{id: a, input: hi, scorer: {{type: custom, fn: '{module_name}:polite', word: thanks}}}}]",
        )
    )
    case = suite.cases[0]
    assert evaluate(case.scorer, "thanks!", None, case.input) == (1.0, True, "asked: hi")
    assert case.scorer.to_json() == {"type": "custom", "fn": f"{module_name}:polite", "word": "thanks"}


def test_custom_scorer_errors(write):
    with pytest.raises(SuiteError, match="custom needs fn"):
        load_suite(write("a.yaml", "cases: [{id: a, input: q, scorer: custom}]"))
    with pytest.raises(SuiteError, match="cannot import custom scorer module"):
        load_suite(write("b.yaml", "cases: [{id: a, input: q, scorer: {type: custom, fn: 'nope_mod_xyz:f'}}]"))


def test_resolve_callable_rejects_empty_attribute(tmp_path):
    with pytest.raises(SuiteError):
        resolve_callable("module:", [tmp_path])


# ---- selecting and fingerprints --------------------------------------------------------------------
def test_select_by_tag_and_id(write):
    s = load_suite(write("gold.yaml", SUITE))
    assert [c.id for c in s.select(tags=["critical"])] == ["refund-window"]
    assert [c.id for c in s.select(tags=["smoke"])] == ["refund-window", "order-total", "7"]
    assert [c.id for c in s.select(ids=["7", "order-total"])] == ["order-total", "7"]
    with pytest.raises(SuiteError, match="unknown case id 'order-totl' \\(did you mean 'order-total'\\?\\)"):
        s.select(ids=["order-totl"])


def test_fingerprint_tracks_input_expected_and_scorer(write):
    one = load_suite(write("a.yaml", "cases: [{id: a, input: q, expected: x}]")).cases[0]
    same = load_suite(write("b.yaml", "cases: [{id: a, input: q, expected: x, tags: [new], notes: hi}]")).cases[0]
    other = load_suite(write("c.yaml", "cases: [{id: a, input: q, expected: y}]")).cases[0]
    scorer = load_suite(write("d.yaml", "cases: [{id: a, input: q, expected: x, scorer: exact}]")).cases[0]
    assert one.fingerprint == same.fingerprint
    assert len({one.fingerprint, other.fingerprint, scorer.fingerprint}) == 3
