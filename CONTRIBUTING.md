# Contributing

Bug reports, ideas and pull requests are welcome. For a larger change, open an issue first, so that we can agree on the approach before you spend time on it.

**Found a security problem?** Do not open an issue. See [SECURITY.md](SECURITY.md).

## Run the checks

You need only Docker. These are the same commands CI runs.

```bash
docker compose --profile test build test
docker compose run --rm test                                                    # all tests
docker compose run --rm test tests/test_guardrails.py                           # one suite
docker compose run --rm --no-deps --entrypoint ruff test check --no-cache .     # lint
docker compose run --rm --no-deps --entrypoint ruff test format --no-cache --check .

docker compose up -d --build --wait && evals/run.sh                             # security evals
```

Build the test image again after each change: it contains a copy of the code.

## What a change needs

- **A test that fails without it.** For a new guardrail pattern, add both an example that must match and a harmless look-alike that must not.
- **No real data.** Use made-up names, `.example` domains and test card numbers, also in issues.
- **Honest documentation.** If a change has a limit, add it to the Limits section of the README.
- **No new dependency** where a few lines or the standard library do.

Things that must stay true:

- The budget is reserved before a provider is called, and the ledger never counts less than was spent.
- No prompt or reply text reaches the audit log, and only masked text reaches a trace.
- The MCP database role can read, and nothing else.

By contributing you agree that your work is published under the [MIT license](LICENSE), and that you follow the [code of conduct](CODE_OF_CONDUCT.md).
