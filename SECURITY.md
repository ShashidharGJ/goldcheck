# Security policy

goldcheck runs code you point it at: the suite's `target`, any `custom` scorer functions, and whatever those import. Treat a suite file like a test file and only run suites you trust.

It never sends your data anywhere on its own. The only network calls it makes are the `llm_judge` requests to the endpoint you configure, carrying the case input, expected value and output for grading. API keys are read from environment variables and never written to results or reports; a suite that contains `api_key` is rejected.

## Reporting a vulnerability

If you find a way for goldcheck to leak a key, write outside its runs folder, or run code that the suite didn't ask for, please report it privately through **GitHub → Security → Report a vulnerability** on this repository rather than in a public issue.

I aim to reply within 7 days and to release a fix with a test.

## Supported versions

The latest release on PyPI.
