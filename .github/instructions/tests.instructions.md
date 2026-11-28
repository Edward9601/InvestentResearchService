---
applyTo: "tests/**/*.py"
---

# Test rules

Full guide: [docs/testing.md](../../docs/testing.md).

- Use pytest functions and fixtures (no `unittest.TestCase`). Name tests `test_<behavior>_<condition>`.
- Unit tests (`tests/unit/`) never touch real AWS, databases, LLMs, or the network. Use `moto` (`mock_aws`) for
  AWS and injected fakes for HTTP/LLM clients. Fake AWS credentials are set in `tests/conftest.py`.
- Test behavior and edge cases (idempotency, timezones, invalid input, error propagation), not implementation
  details or framework behavior.
- Build `Settings` explicitly in tests (`Settings(_env_file=None, ...)`) rather than relying on the developer's `.env`.
- Financial calculation tests use hand-verifiable fixtures and assert exact `Decimal` values.
- Integration tests go in `tests/integration/` and are marked `@pytest.mark.integration`.
