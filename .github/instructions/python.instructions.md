---
applyTo: "src/**/*.py"
---

# Python source rules

- Target Python 3.13; the project runtime and `.python-version` require Python 3.13.
  Code must be `mypy --strict` clean and `ruff` clean.
- Use the repository environment for Python commands. Prefer `.venv/bin/python` or
  `uv run --python 3.13` when available. Do not assume `python` exists: on macOS
  use `python3` first, then fall back to `uv run --python 3.13 python`.
- Before running Spec Kit or project scripts, check `python3 --version` or
  `uv python find 3.13`. Restore dependencies from the platform lockfile with
  `uv pip install --python .venv/bin/python -r requirements-dev-macos-arm64.lock`
  on Apple Silicon; do not install from an unrelated platform lockfile.
- Activate `.venv` before direct `pytest`, `ruff`, or `mypy` commands:
  `source .venv/bin/activate`.
- Use `datetime` objects that are timezone-aware and stored/compared in UTC. Reject naive datetimes at boundaries.
- Use `decimal.Decimal` (not `float`) for money and reported financial statement values; floats are acceptable
  for statistical/technical indicators. Always carry currency and units alongside amounts.
- Get loggers with `from research_engine.core.logging import get_logger`. Log a stable `snake_case` event name
  with context in `extra={...}`. Use `logger.exception(...)` only inside `except` blocks when re-raising or
  handling. Never log secrets, raw payloads, or PII. See [docs/observability.md](../../docs/observability.md).
- Read configuration only through `research_engine.core.config.get_settings()`; do not call `os.environ` elsewhere.
- Inject AWS clients (constructor/function arguments) so code is testable; default to a module-level client
  for Lambda connection reuse.
- Lambda handlers live in `handlers/`, stay thin, and delegate to service functions. Use AWS Lambda
  Powertools (`Logger.inject_lambda_context`, `Metrics`, batch processing with partial failures for
  SQS); do not add tracing instrumentation.
- Comment every non-trivial block with the reason (business rule, AWS behavior, edge case), not a restatement.
- Public modules, classes, and functions have docstrings stating inputs, outputs, and raised errors.
- Do not add a runtime dependency without justification (Lambda package size, cold start, licensing).
