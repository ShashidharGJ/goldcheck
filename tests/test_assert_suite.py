import pytest

import goldcheck

SUITE = """
name: capitals
cases:
  - {id: france, input: France, expected: Paris}
  - {id: peru, input: Peru, expected: Lima}
"""


def answer(q):
    return {"France": "Paris", "Peru": "Cusco"}[q]


def test_passes_and_returns_the_result(write):
    result = goldcheck.assert_suite(write("s.yaml", SUITE), target=answer, min_accuracy=0.5)
    assert result.accuracy == 0.5 and [f["id"] for f in result.failures] == ["peru"]


def test_fails_with_a_readable_message(write):
    with pytest.raises(AssertionError) as e:
        goldcheck.assert_suite(write("s.yaml", SUITE), target=answer)  # default: every case must pass
    msg = str(e.value)
    assert msg.splitlines()[0] == "capitals: accuracy 50.0% (1/2) is below 100.0%"
    assert "  - peru: missing 'Lima' | expected Lima | got Cusco" in msg


def test_uses_the_suites_min_accuracy(write):
    path = write("s.yaml", "min_accuracy: 0.5\n" + SUITE)
    goldcheck.assert_suite(path, target=answer)
    suite = goldcheck.load_suite(path)
    with pytest.raises(AssertionError):
        goldcheck.assert_suite(suite, target=answer, min_accuracy=0.75)


def test_passes_run_options_through(write):
    result = goldcheck.assert_suite(write("s.yaml", SUITE), target=answer, ids=["france"], repeat=2)
    assert result.summary["attempts"] == 2 and result.accuracy == 1.0
