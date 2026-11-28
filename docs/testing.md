# Testing

Follow the [test requirements in AGENTS.md](../AGENTS.md#4-tests).

## Levels

| Level | Location | Scope | External calls |
|---|---|---|---|
| Unit | `tests/unit/` | Pure logic, calculations, normalization, storage adapters | None. AWS via `moto`; HTTP/LLM via fakes |
| Integration | `tests/integration/` | Real PostgreSQL (container), provider contract tests with recorded responses | Local containers / recorded fixtures; mark `@pytest.mark.integration` |
| Evaluation | `tests/evaluation/` | Methodology comparisons on frozen point-in-time datasets | None; deterministic datasets |

Run: `pytest` (all), `pytest tests/unit`, `pytest -m "not integration"`,
`pytest --cov=research_engine --cov-report=term-missing`.

## Conventions
- pytest functions + fixtures; shared fixtures in `tests/conftest.py`.
- `tests/conftest.py` sets fake AWS credentials so a mistake can never reach a real account.
- Name tests after behavior: `test_put_is_idempotent_for_identical_content`.
- Cover edge cases that matter here: idempotency, timezone/UTC boundaries, point-in-time cut-offs,
  restatements, missing/invalid provider fields, currency/units, and error propagation.
- Financial calculations: hand-verifiable inputs, exact `Decimal` assertions, cite the formula source in a comment.
- LLM code: test prompt rendering, schema validation of outputs, and failure handling with a fake client;
  never assert on live model text.
- Don't test framework behavior, constants, or trivial accessors.

## What to add as the project grows
- Provider contract tests using recorded responses (sanitized of API keys).
- Property-based tests (`hypothesis`) for normalization and calculations.
- Point-in-time leakage tests: assert no query used in a backtest can return rows with `known_at > as_of`.
- CI on every PR: lint, format, mypy, unit tests, coverage threshold, `pip-audit`, Terraform validate/scan.
