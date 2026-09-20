# Contributing to goldcheck

Thanks for helping. The most useful contributions are:

- **A scorer that gives the wrong verdict.** Open an issue with the output, the expected value and the scorer spec from your suite, and what you think the verdict should be.
- **A confusing error message.** If goldcheck told you something unhelpful about your suite, paste the suite (or the smallest part of it that reproduces the message) and the message.
- **A new scorer.** Built-in scorers should be deterministic, dependency-free and useful to many apps. Add it to [`src/goldcheck/scorers.py`](src/goldcheck/scorers.py) with a row in the README table and tests for a pass, a fail, partial credit if it has any, and its validation errors.
- **Anything on the roadmap** in the README.

## Setup

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

Tests never touch the network: `llm_judge` is tested with `urllib` mocked. Keep the core free of dependencies beyond PyYAML; use the standard library for HTTP, threads and JSON.

If you change what the CLI prints, rerun the faq_bot example and update the output pasted in the README so it stays real:

```bash
rm -rf .goldcheck
uv run goldcheck run examples/faq_bot/gold.yaml --run v1
uv run goldcheck run examples/faq_bot/gold.yaml --target bot_v2:answer --run v2 -q
uv run goldcheck compare v1 v2
```

## Releasing (maintainers)

1. Bump `version` in `pyproject.toml` and `__version__` in `src/goldcheck/__init__.py`, and update `CHANGELOG.md`.
2. Tag and push: `git tag v0.x.y && git push --tags`. The `publish` workflow builds and uploads to PyPI via trusted publishing.
