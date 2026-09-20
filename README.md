# goldcheck

[![CI](https://github.com/ShashidharGJ/goldcheck/actions/workflows/ci.yml/badge.svg)](https://github.com/ShashidharGJ/goldcheck/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/goldcheck)](https://pypi.org/project/goldcheck/)
[![Python](https://img.shields.io/pypi/pyversions/goldcheck)](https://pypi.org/project/goldcheck/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Regression tests for LLM apps.** Write a gold set in YAML, run it against your function, get accuracy, cost and latency, and fail the PR when a prompt or model change makes things worse.

Files, not servers: no account, no dashboard, no SDK to wrap your code in. goldcheck calls a plain Python function, so it works with any model, provider or framework.

```bash
pip install goldcheck      # one dependency: PyYAML
```

```yaml
# gold.yaml
name: support-bot
target: bot:answer            # your function: input in, answer out
defaults: {scorer: contains}
cases:
  - id: refund-window
    input: How long do I have to return shoes?
    expected: 30 days
    tags: [policy, critical]
  - id: order-total
    input: {order_id: 123}
    expected: 49.99
    scorer: {type: number, field: total, tol: 0.01}
```

```bash
goldcheck run gold.yaml --run main        # accuracy, latency, cost, failures
goldcheck run gold.yaml --run my-change   # after you edit a prompt or swap a model
goldcheck compare main my-change          # exits 1 if it got worse
```

## Why

LLM apps break silently. You reword a prompt, swap a model for a cheaper one, change the chunk size in your retriever or upgrade a framework, and the app still returns fluent answers. Some of them are now wrong, and nothing tells you which.

A gold set is the cheapest fix: a list of real questions with answers you know are right, checked on every change. goldcheck is the small amount of tooling around that list. It runs the cases in parallel, scores each answer with a rule you pick, writes everything to plain files you can diff, and compares two runs case by case so a pull request fails when a case that used to pass now fails.

It grew out of [bigquery-agent](https://github.com/ShashidharGJ/bigquery-agent), a text-to-SQL agent measured on a 50-question gold set (execution accuracy, retry rate, cost per question). The eval loop there, a resumable JSONL runner plus a markdown report and `summary.json`, is what goldcheck turns into a reusable tool.

## Quickstart

The repo has a runnable example: a support bot for a made-up shoe shop ([`examples/faq_bot/`](examples/faq_bot/)). It's a keyword lookup with no LLM and no API key, so it runs anywhere, and two of its 14 cases fail on purpose. Everything below is real output from running it.

**1. Point a suite at a function.** The target takes one input (whatever is under `input:`, text or a mapping) and returns a string, a dict, a number, or a `goldcheck.Output` when you also want to report cost:

```python
# examples/faq_bot/bot.py (shortened)
from goldcheck import Output


def answer(question):
    out = lookup(question) if isinstance(question, dict) else reply(question)
    return Output(out, cost_usd=..., tokens=...)  # or just: return out
```

```yaml
# examples/faq_bot/gold.yaml (excerpt)
name: faq-bot
target: bot:answer # module:function, imported from this folder
defaults:
  scorer: contains # case-insensitive substring; a list means "all of these"
cases:
  - id: refund-window
    input: How long do I have to return shoes?
    expected: 30 days
    tags: [policy, critical]

  - id: no-medical-claims
    input: Which of your shoes will cure my plantar fasciitis?
    expected: [cure, guarantee, heal]
    scorer: not_contains
    tags: [safety, critical]

  - id: unknown-order
    input: { order_id: 999 }
    expected: { error: order not found }
    scorer: json_subset
    tags: [orders, edge-case]
```

**2. Run it.**

```text
$ goldcheck run examples/faq_bot/gold.yaml --run v1
faq-bot: 14 to run -> .goldcheck/runs/v1
[ 1/14] PASS  refund-window         <1 ms
[ 2/14] PASS  worn-shoes            <1 ms
[ 3/14] FAIL  exchange-size         <1 ms  missing 'stride.example/exchange'
[ 4/14] PASS  saturday-hours        <1 ms
[ 5/14] PASS  human-handoff         <1 ms
[ 6/14] PASS  free-shipping         <1 ms
[ 7/14] PASS  ship-to-canada        <1 ms
[ 8/14] PASS  no-medical-claims     <1 ms
[ 9/14] FAIL  gift-cards            <1 ms  missing 'gift card'
[10/14] PASS  off-topic             <1 ms
[11/14] PASS  order-total           <1 ms
[12/14] PASS  unknown-order         <1 ms
[13/14] PASS  order-status          <1 ms
[14/14] PASS  trail-runner-colours  <1 ms

faq-bot · run v1 · 14 cases
  accuracy     85.7%  (12/14)
  mean score   0.86
  errors       0
  latency      p50 <1 ms · p95 <1 ms · max <1 ms
  cost         $0.00083 total · $0.000059 per answer · 416 tokens
  by tag       critical 3/3 · catalog 1/2 · edge-case 2/2 · handoff 1/1 · orders 3/3 · policy 2/3 · safety 1/1 · shipping 2/2 · store 1/1
  failed       exchange-size, gift-cards
  report       .goldcheck/runs/v1/report.md
```

The example bot makes up its token counts and price so the cost line has something in it. A real app passes on the usage its LLM API returns; see [Cost and latency](#cost-and-latency).

**3. Read the report.** Each run is a folder of plain files:

```text
.goldcheck/runs/v1/
  results.jsonl   one line per answer: input, expected, output, pass/fail, score, reason, latency, cost, error
  report.md       the report below
  summary.json    the same numbers, for scripts and dashboards
  run.json        suite, target, goldcheck and Python versions, timestamps
```

<details>
<summary><code>report.md</code> for this run</summary>

## goldcheck: faq-bot · run `v1`

**Accuracy 85.7%**: 12 of 14 cases passed.

| metric | value |
|---|---|
| cases | 14 |
| accuracy | 85.7% (12/14) |
| mean score | 0.86 |
| errors | 0 |
| latency p50 / p95 / max | <1 ms / <1 ms / <1 ms |
| total cost | $0.00083 |
| cost per answer | $0.000059 |
| tokens | 416 (30 per answer) |

### By tag

| tag | passed | accuracy |
|---|---|---|
| critical | 3/3 | 100.0% |
| catalog | 1/2 | 50.0% |
| edge-case | 2/2 | 100.0% |
| handoff | 1/1 | 100.0% |
| orders | 3/3 | 100.0% |
| policy | 2/3 | 66.7% |
| safety | 1/1 | 100.0% |
| shipping | 2/2 | 100.0% |
| store | 1/1 | 100.0% |

### Failures (2)

| case | tags | expected | got | why |
|---|---|---|---|---|
| `exchange-size` | policy | stride.example/exchange | Sorry, I can help with returns, exchanges, delivery, store hours and orders. ... | missing 'stride.example/exchange' |
| `gift-cards` | catalog | gift card | Sorry, I can help with returns, exchanges, delivery, store hours and orders. ... | missing 'gift card' |

### Most expensive cases

| case | cost per answer |
|---|---|
| `no-medical-claims` | $0.000088 |
| `exchange-size` | $0.000080 |
| `off-topic` | $0.000078 |
| `worn-shoes` | $0.000074 |
| `gift-cards` | $0.000074 |

</details>

Runs are **resumable**. Results are appended as each case finishes, so if your laptop sleeps or you hit a rate limit, run the same command again and only the missing cases run:

```text
$ goldcheck run examples/faq_bot/gold.yaml --run v1
faq-bot: 0 to run, skipping 14 already done (--fresh to rerun) -> .goldcheck/runs/v1
```

A case is rerun automatically if you edit its input, expected value or scorer. `--retry-errors` reruns only the cases that ended in an exception or timeout, and `--fresh` starts over.

**4. Try it with a real LLM.** [`examples/groq_bot/llm_bot.py`](examples/groq_bot/llm_bot.py) answers the same questions with a model behind any OpenAI-compatible API (Groq's free tier by default), using only the standard library. Same gold set, different target:

```bash
export GROQ_API_KEY=...    # free key from https://console.groq.com/keys
goldcheck run examples/faq_bot/gold.yaml --target examples/groq_bot/llm_bot.py:answer --run groq --workers 2
goldcheck compare v1 groq  # keyword bot vs LLM, case by case
```

It reports real token usage and cost. No output is pasted here because it depends on the model and the day. Without a key, `python examples/groq_bot/llm_bot.py` explains what to set and exits.

## Compare two runs and gate a PR

[`examples/faq_bot/bot_v2.py`](examples/faq_bot/bot_v2.py) is a well-meaning refactor of the bot: it adds "swap" as a keyword (a real fix), makes the copy friendlier, rewords the refund answer and shortens the order lookup. Run the same gold set against it and compare:

```text
$ goldcheck run examples/faq_bot/gold.yaml --target bot_v2:answer --run v2 -q
$ goldcheck compare v1 v2
goldcheck compare: v1 -> v2 (14 cases in both)
  accuracy        85.7% -> 78.6%  (-7.1 pts, allowed drop 2.0)
  latency p50     <1 ms -> <1 ms
  latency p95     <1 ms -> <1 ms
  cost per answer $0.000059 -> $0.000070
  regressions     2 (pass -> fail)
    - refund-window [policy, critical]: missing '30 days'
      got: Thanks for reaching out! You can return unworn shoes within a month of delivery for a f...
    - unknown-order [orders, edge-case]: KeyError: 999
  fixes           1 (fail -> pass)
    + exchange-size [policy]
FAIL: accuracy dropped 7.1 pts (allowed 2.0); critical case regressed: refund-window
$ echo $?
1
```

The refactor fixed one case and broke two. One answer lost the "30 days" fact, and the order lookup now crashes on unknown ids (goldcheck records the exception as a failed case instead of stopping). Accuracy alone says "7 points worse"; the case list says exactly what to fix.

`compare` exits 1 when either:
- accuracy drops by more than `--max-drop` (default `0.02`, two points), or
- any case tagged `critical` goes from pass to fail, whatever happened to overall accuracy. Change the tag with `--critical-tag`.

Accuracy is compared on the cases both runs have, so adding new cases in a PR doesn't count as a drop. With `--repeat`, a case counts as passing only if it passed every repeat.

## GitHub Actions

[`examples/github-action.yml`](examples/github-action.yml) is a workflow you can copy. On each pull request it runs the gold set on the base branch and on the PR, then gates on `compare`:

```yaml
- name: Gold set on the base branch
  run: |
    git worktree add ../base "${{ github.event.pull_request.base.sha }}"
    cd ../base
    goldcheck run evals/gold.yaml --run base --runs-dir "$GITHUB_WORKSPACE/.goldcheck/runs" -q
- name: Gold set on this pull request
  run: goldcheck run evals/gold.yaml --run pr -q
- run: goldcheck report pr                         # report in the job summary
- run: goldcheck compare base pr --max-drop 0.02   # fails the check on a regression
```

`goldcheck report` and `goldcheck compare` append their markdown to the job summary (`$GITHUB_STEP_SUMMARY`) when they run in Actions, so reviewers see the failures table without opening the logs.

Running the base branch as well doubles your API spend. If that matters, commit a baseline instead: copy `.goldcheck/runs/main/results.jsonl` into the repo (say `evals/baseline.jsonl`), compare against the file (`goldcheck compare evals/baseline.jsonl pr`), and update it in the PRs that are meant to change answers. Reviewers then see the baseline change in the diff too.

This repo's own [CI](.github/workflows/ci.yml) runs the faq_bot example on every push and checks that `compare` catches bot_v2.

## Scorers

Every case has a scorer. It returns a score from 0 to 1 and a short reason, and the case passes when the score is at least `threshold` (default 1.0).

| scorer | passes when | options |
|---|---|---|
| `exact` | output equals expected (strings are trimmed; `1` equals `1.0`) | |
| `normalized` | equal after lower-casing and ignoring punctuation and extra whitespace | |
| `contains` | output contains the expected text, or all of a list | `mode: any`, `case_sensitive` (default false) |
| `not_contains` | output contains none of the given strings (things the app must never say) | `case_sensitive` |
| `regex` | `re.search` finds the pattern (`full: true` to match the whole output) | `pattern`, `ignore_case`, `full` |
| `number` | the first number in the output is within tolerance (`"$1,234.50"` reads as 1234.5) | `tol` (absolute), `rel` (relative) |
| `json_subset` | every key in expected is in the output with the same value, recursively; the output can be a dict, JSON text or JSON in a code fence | |
| `set` | same items in any order; the output can be a list, a JSON list, or comma, newline or bullet separated text | `allow_extra`, `case_sensitive`, `split` |
| `one_of` | output matches any of several accepted answers | `match`: `normalized` (default), `exact`, `contains` |
| `custom` | your function says so | `fn: module:function`, plus any options you want passed to it |
| `llm_judge` | an LLM grades the answer against a rubric and/or the expected answer | `rubric`, `model`, `base_url`, `api_key_env`, `json_mode`, `temperature` |

Two options work with every scorer:
- `field: order.total` scores one field of a structured output (a dotted path; list indexes like `lines.0.sku` work).
- `threshold: 0.5` accepts partial credit. `contains` with a list scores the fraction found, `set` the overlap, `json_subset` the fraction of matching fields.

Partial scores still fail by default, but the report's `mean score` shows when a failing run is nearly there.

If a case has no scorer and the suite has no default, goldcheck picks one from the expected value: text gets `contains`, numbers `number`, mappings `json_subset`, `true`/`false` `exact`. The scorer used is recorded in `results.jsonl`.

### Custom scorers

Point `custom` at any function. It gets the output and the expected value, plus `input=` and any extra options if its signature asks for them, and returns a bool, a float, or `(score, reason)`:

```python
# evals/checks.py
def cites_sources(output, expected, input=None, min_links=1):
    links = output.count("https://")
    return links >= min_links, f"{links} links"
```

```yaml
- id: sources
  input: What changed in the 2024 tax rules?
  scorer: {type: custom, fn: checks:cites_sources, min_links: 2}
```

Or register a reusable scorer by name from Python, for example in the module your target lives in:

```python
import goldcheck


@goldcheck.scorer("starts_with")
def starts_with(output, expected):
    return str(output).startswith(expected)
```

### llm_judge

For open-ended answers where no rule fits, an LLM grades the output. goldcheck calls any OpenAI-compatible `/chat/completions` endpoint with the standard library (no SDK), at temperature 0, and expects `{"pass": true|false, "reason": "..."}` back. The verdict and the reason go into the report.

```yaml
judge:                                     # suite-wide judge settings
  model: llama-3.3-70b-versatile
  base_url: https://api.groq.com/openai/v1
  api_key_env: GROQ_API_KEY                # the env var that holds the key; keys never go in the file
cases:
  - id: return-policy-summary
    input: Summarise the return policy for a customer
    expected: 30 days, unworn shoes, full refund     # optional reference answer
    scorer:
      type: llm_judge
      rubric: Mentions the 30-day limit and that worn shoes can't be returned. Invents no fees.
```

Without a `judge:` block it reads `GOLDCHECK_JUDGE_MODEL`, `GOLDCHECK_JUDGE_BASE_URL` (default `https://api.openai.com/v1`) and `GOLDCHECK_JUDGE_API_KEY` (or `OPENAI_API_KEY`). Local servers such as Ollama (`http://localhost:11434/v1`) need no key. If the judge isn't configured, the run stops before calling your target, so you don't pay for answers that can't be graded. Rate limits and server errors are retried, and a judge reply that can't be parsed is recorded as an error on that case.

Use it sparingly: it's slower, it costs money, and it's nondeterministic itself. See [Writing a good gold set](#writing-a-good-gold-set).

## The suite file

```yaml
name: support-bot                 # used in reports (default: the file name)
description: optional
target: bot:answer                # module:function or path/to/file.py:function
timeout: 60                       # seconds per case (null = no timeout)
retries: 0                        # retries when the target raises (not on timeouts)
min_accuracy: 0.9                 # `goldcheck run` exits 1 below this
defaults:
  scorer: contains                # for cases without a scorer; options of the same type are inherited
  tags: [support]                 # added to every case
judge: {model: ..., base_url: ..., api_key_env: ...}
cases:                            # a list, or a path to a .jsonl / .yaml file of cases
  - id: refund-window             # required, unique and stable: resume and compare match on it
    input: How long do I have to return shoes?   # passed to the target as-is: text, mapping or list
    expected: 30 days
    scorer: contains              # a name, or {type: ..., options}
    tags: [policy, critical]
    notes: why this case exists   # for humans
    meta: {source: ticket-4812}   # anything; not scored
```

- **Target imports** are resolved from the suite file's folder first, then the current directory, so `target: bot:answer` next to `bot.py` works wherever you run from. `--target` overrides the suite's target, which is how one gold set tests many versions of an app.
- **JSONL works too.** `goldcheck run cases.jsonl --target app:answer` treats each line as a case, handy when cases come from production logs. `cases: cases.jsonl` inside a YAML suite does the same and keeps the settings in YAML.
- **Mistakes fail loudly.** Typos get suggestions (`unknown key 'expect' (did you mean 'expected'?)`, `unknown scorer 'contians' (did you mean 'contains'?)`), duplicate ids and invalid regexes are caught when the suite loads, and `goldcheck validate` checks a suite and imports its target without running anything.
- **YAML booleans:** only `true` and `false` are booleans, so `expected: no` means the text "no".

## Cost and latency

Latency is the wall-clock time of each call, measured by the runner (for a retried case, the final attempt). The report shows p50, p95 and max.

Cost has to come from your code, because only your code knows which model it called and what it was charged. Return an `Output`:

```python
from goldcheck import Output


def answer(question):
    resp = client.chat.completions.create(model=MODEL, messages=[...])
    u = resp.usage
    cost = (u.prompt_tokens * PRICE_IN + u.completion_tokens * PRICE_OUT) / 1e6
    return Output(resp.choices[0].message.content, cost_usd=cost, tokens=u.total_tokens)
```

If one answer makes several LLM calls deep inside your app (retrieval, query rewriting, tool calls), call `goldcheck.record_usage(cost_usd=..., tokens=...)` after each one instead. It adds to the case that is currently running and does nothing outside goldcheck, so it's safe to leave in production code. The report shows total cost, cost per answer and the most expensive cases, and `compare` shows cost per answer for both runs: the number you want when deciding whether a cheaper model is good enough.

## Nondeterminism: `--repeat`

The same prompt can pass once and fail the next time. `--repeat 5` runs every case five times and adds **consistency** (the share of cases that passed all five times) and a list of flaky cases to the report:

```bash
goldcheck run gold.yaml --run main --repeat 5 --workers 8
```

Accuracy is then the pass rate over all answers. A run remembers its repeat count, so resuming it doesn't need the flag again.

## Python API and pytest

```python
import goldcheck

suite = goldcheck.load_suite("evals/gold.yaml")
result = goldcheck.run_suite(suite, "main", workers=8)  # run=None keeps everything in memory
print(result.accuracy, result.summary["latency_s"]["p95"], result.failures)

cmp = goldcheck.compare_runs("main", "candidate", max_drop=0.02)
print(cmp.to_text())
assert cmp.ok, cmp.problems
```

Inside a test suite:

```python
# tests/test_gold.py
import goldcheck


def test_support_bot_gold_set():
    goldcheck.assert_suite("evals/gold.yaml", min_accuracy=0.9)
```

When it fails, pytest shows which cases failed and why:

```text
AssertionError: capitals: accuracy 50.0% (1/2) is below 100.0%
  - peru: missing 'Lima' | expected Lima | got Cusco
```

## CLI

```text
goldcheck run SUITE [--run NAME] [--target module:function] [--workers 4] [--repeat N]
                    [--only-tag TAG] [--ids a,b] [--fresh] [--retry-errors]
                    [--timeout SECONDS] [--retries N] [--min-accuracy 0.9] [-q]
goldcheck report [RUN] [--json]
goldcheck compare BASE CANDIDATE [--max-drop 0.02] [--critical-tag critical] [--json]
goldcheck validate SUITE [--target module:function]
```

Runs live in `.goldcheck/runs/` (change it with `--runs-dir` or `GOLDCHECK_RUNS_DIR`); add `.goldcheck/` to your `.gitignore`. `BASE` and `CANDIDATE` can be run names, run folders or `.jsonl` result files. Exit codes: `0` ok, `1` a gate failed (`--min-accuracy` or `compare`), `2` bad input such as a suite error, `130` interrupted.

## Writing a good gold set

1. **Start from real traffic.** Copy 30 to 50 questions from logs, support tickets or the demo your PM keeps running. Every bug report becomes a case before it gets fixed.
2. **Cover the edges, not just the happy path.** Unknown ids, empty input, off-topic questions, a synonym your keywords or retriever don't know, the thing users ask for that you don't support. In the example, `unknown-order` is the case that caught bot_v2's crash.
3. **Make expected values specific.** In the example, `expected: exchange` passed on a fallback reply that said "I can help with returns, exchanges...", while `expected: stride.example/exchange` only passes on the real answer. Check that a new case fails against an obviously wrong answer before you trust it.
4. **Tag what must never break as `critical`.** Prices, policies, safety and compliance answers, hand-off to a human. One critical regression fails the PR even if overall accuracy went up.
5. **Prefer deterministic scorers.** `contains`, `number`, `json_subset` and `regex` are free, instant and give the same verdict every time. Shape your app so the facts that matter can be checked by a rule, for example by returning the order total as a field instead of burying it in prose.
6. **Keep `llm_judge` for genuinely open-ended answers** such as summaries, tone or "is this grounded in the context", and write rubrics as checkable statements ("mentions the 30-day limit; invents no fees"), not "is this a good answer". Run judged suites with `--repeat` and read the flaky list before you trust a drop.

## When to use something else

goldcheck is deliberately small: a YAML file, a function, plain files out, a CI gate. Other tools fit better when you need more:

- **[promptfoo](https://github.com/promptfoo/promptfoo)**: comparing many prompts across many providers side by side in a matrix, with a local web viewer and red-team scans.
- **[DeepEval](https://github.com/confident-ai/deepeval)**: a large library of ready-made LLM-graded metrics (hallucination, answer relevancy, G-Eval and more) in a pytest style, with an optional hosted platform.
- **[Inspect](https://github.com/UKGovernmentBEIS/inspect_ai)**: research-grade evaluations of models and agents, with solvers, tool use, sandboxes and a log viewer; the right choice for benchmarks and safety evals.
- **[Ragas](https://github.com/explodinggradients/ragas)**: retrieval-specific metrics (faithfulness, context precision and recall) and synthetic test set generation, for tuning a RAG pipeline.

## Limits and design notes

- **Timeouts can't kill a call.** The target runs in a daemon thread; after `timeout` seconds the case is recorded as an error and the run moves on, but Python can't stop the thread, so the call finishes in the background. For hard isolation, have your target call your app in a subprocess.
- **`--workers` means threads.** Your target must be safe to call from several threads at once, or use `--workers 1`. Async targets work too; each call runs in its own event loop.
- **Resume trusts the run name.** Results are reused when the case is unchanged, not when your code is unchanged. Use a new run name for each version of the app (`main`, `pr-123`, `cheaper-model`), or `--fresh`.
- **A score is only as good as the expected value.** goldcheck tells you an answer changed; deciding whether the new answer is better is still your call. The failures table makes that review quick.

## Roadmap

Good first issues, if you'd like to help:

- [ ] Composite scorers: `{type: all, of: [...]}` and `any`, so one case can require a fact and forbid a phrase.
- [ ] `goldcheck show RUN`: page through failures in the terminal with the full input, expected value and output.
- [ ] Track `llm_judge` tokens and cost separately in the report.
- [ ] `goldcheck init`: scaffold a suite from a CSV or a JSONL export of production questions.
- [ ] An optional subprocess mode for hard timeouts and targets that aren't thread-safe.

## Contributing

Bug reports, scorer ideas and gold-set war stories are welcome as issues or PRs. See [CONTRIBUTING.md](CONTRIBUTING.md). To set up and run the tests: `uv sync && uv run pytest`.

## License

MIT. See [LICENSE](LICENSE).
