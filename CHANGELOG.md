# Changelog

## 0.1.0 (2026-09-20)
- First release, grown out of the eval loop in [bigquery-agent](https://github.com/ShashidharGJ/bigquery-agent).
- YAML suites (or JSONL cases) with ids, inputs, expected values, scorers, tags and notes. Helpful load-time errors with "did you mean" suggestions, and YAML 1.2 booleans so `expected: no` stays text.
- Scorers: `exact`, `normalized`, `contains`, `not_contains`, `regex`, `number`, `json_subset`, `set`, `one_of`, `custom` and `llm_judge` (any OpenAI-compatible endpoint, standard library only). `field` and `threshold` work with every scorer, and `@goldcheck.scorer` registers your own.
- Runner: parallel workers, per-case timeout, retries on exceptions, errors recorded as failed cases, `--repeat` with consistency and flaky cases, and resumable runs in `.goldcheck/runs/<run>/results.jsonl`.
- Cost and latency: `goldcheck.Output(value, cost_usd, tokens)` or `goldcheck.record_usage()`, p50/p95 latency.
- Reports: `report.md` and `summary.json` per run, appended to the GitHub Actions job summary.
- `goldcheck compare`: accuracy delta, regressions and fixes, exit 1 on a drop beyond `--max-drop` or any `critical` regression.
- CLI: `run`, `report`, `compare`, `validate`. Python API: `load_suite`, `run_suite`, `compare_runs`, `assert_suite`.
