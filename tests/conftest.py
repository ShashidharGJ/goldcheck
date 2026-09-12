import textwrap
import uuid
from pathlib import Path

import pytest


@pytest.fixture
def write(tmp_path):
    """write("name.yaml", text) -> Path, with the text dedented."""

    def _write(name: str, text: str) -> Path:
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text).lstrip("\n"))
        return p

    return _write


@pytest.fixture
def module_name():
    """A unique module name, so imports from different tmp dirs never collide in sys.modules."""
    return f"gc_target_{uuid.uuid4().hex[:10]}"


@pytest.fixture
def runs_dir(tmp_path):
    return tmp_path / "runs"


@pytest.fixture(autouse=True)
def _no_step_summary(monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
