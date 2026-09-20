"""The command line, end to end, plus the faq_bot example the README is built from."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import goldcheck
from goldcheck.cli import main

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
FAQ = EXAMPLES / "faq_bot" / "gold.yaml"


@pytest.fixture
def suite(write, module_name):
    write(
        f"{module_name}.py",
        "def answer(q):\n    return {'France': 'Paris', 'Japan': 'Tokyo'}.get(q, 'no idea')\n\n"
        "def better(q):\n    return {'France': 'Paris', 'Japan': 'Tokyo', 'Peru': 'Lima'}.get(q, 'no idea')\n\n"
        "def worse(q):\n    return 'Paris'\n",
    )
    return write(
        "gold.yaml",
        f"""
        name: capitals
        target: {module_name}:answer
        cases:
          - {{id: france, input: France, expected: Paris, tags: [critical]}}
          - {{id: japan, input: Japan, expected: Tokyo}}
          - {{id: peru, input: Peru, expected: Lima}}
        """,
    ), module_name


def run(*argv):
    return main([str(a) for a in argv])


def test_run_prints_progress_and_summary(suite, runs_dir, capsys):
    path, _ = suite
    assert run("run", path, "--run", "v1", "--runs-dir", runs_dir, "--workers", 1) == 0
    out = capsys.readouterr().out
    assert f"capitals: 3 to run -> {runs_dir / 'v1'}" in out
    assert "PASS  france" in out and "FAIL  peru" in out and "missing 'Lima'" in out
    assert "accuracy     66.7%  (2/3)" in out and "failed       peru" in out
    assert (runs_dir / "v1" / "report.md").is_file() and (runs_dir / "v1" / "summary.json").is_file()


def test_run_resume_message_and_quiet(suite, runs_dir, capsys):
    path, _ = suite
    run("run", path, "--run", "v1", "--runs-dir", runs_dir, "--ids", "france")
    capsys.readouterr()
    run("run", path, "--run", "v1", "--runs-dir", runs_dir, "-q")
    out = capsys.readouterr().out
    assert "2 to run, skipping 1 already done (--fresh to rerun)" in out and "PASS" not in out


def test_min_accuracy_gate(suite, runs_dir, capsys, write):
    path, mod = suite
    assert run("run", path, "--run", "a", "--runs-dir", runs_dir, "--min-accuracy", "0.6") == 0
    assert run("run", path, "--run", "b", "--runs-dir", runs_dir, "--min-accuracy", "0.9") == 1
    assert "FAIL: accuracy 66.7% is below the required 90.0%" in capsys.readouterr().out
    with_floor = write("floor.yaml", path.read_text().replace("cases:", "min_accuracy: 0.9\ncases:"))
    assert run("run", with_floor, "--run", "c", "--runs-dir", runs_dir) == 1  # floor from the suite file


def test_target_override_filters_and_repeat(suite, runs_dir, capsys):
    path, mod = suite
    assert (
        run("run", path, "--run", "t", "--runs-dir", runs_dir, "--target", f"{mod}:better", "--min-accuracy", 1)
        == 0
    )
    capsys.readouterr()
    run("run", path, "--run", "f", "--runs-dir", runs_dir, "--only-tag", "critical", "--repeat", 2)
    out = capsys.readouterr().out
    assert "france#1" in out and "france#2" in out and "japan" not in out
    assert "1 cases x 2 runs" in out and "consistency  100.0%" in out


def test_report_command(suite, runs_dir, capsys, tmp_path, monkeypatch):
    path, _ = suite
    run("run", path, "--run", "v1", "--runs-dir", runs_dir)
    capsys.readouterr()
    step = tmp_path / "step.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(step))
    assert run("report", "--runs-dir", runs_dir) == 0  # latest run by default
    out = capsys.readouterr().out
    assert out.startswith("## goldcheck: capitals · run `v1`") and "Wrote" in out
    assert step.read_text().startswith("## goldcheck: capitals")
    assert run("report", "v1", "--runs-dir", runs_dir, "--json") == 0
    assert json.loads(capsys.readouterr().out)["accuracy"] == pytest.approx(2 / 3)


def test_compare_command_exit_codes(suite, runs_dir, capsys, tmp_path, monkeypatch):
    path, mod = suite
    run("run", path, "--run", "base", "--runs-dir", runs_dir)
    run("run", path, "--run", "better", "--runs-dir", runs_dir, "--target", f"{mod}:better")
    run("run", path, "--run", "worse", "--runs-dir", runs_dir, "--target", f"{mod}:worse")
    capsys.readouterr()
    assert run("compare", "base", "better", "--runs-dir", runs_dir) == 0
    assert "fixes           1 (fail -> pass)" in capsys.readouterr().out
    step = tmp_path / "step.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(step))
    assert run("compare", "base", "worse", "--runs-dir", runs_dir) == 1
    out = capsys.readouterr().out
    assert "- japan: missing 'Tokyo'" in out and out.rstrip().endswith(
        "FAIL: accuracy dropped 33.3 pts (allowed 2.0)"
    )
    assert "## goldcheck compare: `base` → `worse` (FAIL)" in step.read_text()
    assert run("compare", "base", "worse", "--runs-dir", runs_dir, "--max-drop", "0.5", "--json") == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_critical_tag_option(suite, runs_dir):
    path, mod = suite
    run("run", path, "--run", "base", "--runs-dir", runs_dir)
    run("run", path, "--run", "worse", "--runs-dir", runs_dir, "--target", f"{mod}:worse")
    assert (
        run("compare", "base", "worse", "--runs-dir", runs_dir, "--max-drop", 1, "--critical-tag", "nothing") == 0
    )


def test_validate(suite, write, capsys):
    path, _ = suite
    assert run("validate", path) == 0
    out = capsys.readouterr().out
    assert "capitals: 3 cases, target" in out and "scorers  contains 3" in out and "tags     critical 1" in out
    bad = write("bad.yaml", "cases: [{id: a, input: q, expected: x, scorer: exakt}]")
    assert run("validate", bad) == 2
    assert "unknown scorer 'exakt' (did you mean 'exact'?)" in capsys.readouterr().err


def test_bad_input_exits_2(runs_dir, tmp_path, capsys):
    assert run("run", tmp_path / "missing.yaml") == 2
    assert run("report", "nope", "--runs-dir", runs_dir) == 2
    assert run("report", "--runs-dir", runs_dir) == 2
    err = capsys.readouterr().err
    assert "suite file not found" in err and "no results for run 'nope'" in err and "no runs in" in err


def test_python_dash_m_and_version():
    out = subprocess.run(
        [sys.executable, "-m", "goldcheck", "--version"], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == f"goldcheck {goldcheck.__version__}"


def test_version_matches_pyproject():
    assert f'version = "{goldcheck.__version__}"' in (ROOT / "pyproject.toml").read_text()


# ---- the faq_bot example (README output comes from these runs) --------------------------------------
def test_faq_bot_example(runs_dir, capsys):
    assert run("run", FAQ, "--run", "v1", "--runs-dir", runs_dir, "--min-accuracy", "0.8") == 0
    s = json.loads((runs_dir / "v1" / "summary.json").read_text())
    assert (s["cases"], s["passed"]) == (14, 12)
    assert [f["id"] for f in s["failures"]] == ["exchange-size", "gift-cards"]
    assert s["by_tag"]["critical"] == {"passed": 3, "total": 3, "accuracy": 1.0}
    assert s["cost_usd"]["total"] > 0

    assert run("run", FAQ, "--run", "v2", "--runs-dir", runs_dir, "--target", "bot_v2:answer", "-q") == 0
    capsys.readouterr()
    assert run("compare", "v1", "v2", "--runs-dir", runs_dir) == 1
    out = capsys.readouterr().out
    assert "refund-window [policy, critical]: missing '30 days'" in out
    assert "unknown-order [orders, edge-case]: KeyError: 999" in out
    assert "+ exchange-size [policy]" in out
    assert "critical case regressed: refund-window" in out


def test_groq_example_without_a_key_exits_politely():
    env = {k: v for k, v in os.environ.items() if k not in ("GROQ_API_KEY", "LLM_API_KEY")}
    out = subprocess.run(
        [sys.executable, str(EXAMPLES / "groq_bot" / "llm_bot.py")],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert out.returncode == 0 and "needs an API key" in out.stdout
