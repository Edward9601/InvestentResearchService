# Validation Quickstart: Normalize Archived SEC Facts

This is the acceptance guide for the implementation, not a record that the checks have passed. No validation scenario calls the SEC or changes the recurring schedules.

## Local validation

Use the repository Python 3.13 environment and lockfile for the platform, including the `migrate` dependency group. For integration tests, put `pg_config` on `PATH` and install the PostgreSQL server tools (`initdb`, `pg_ctl`, `postgres`) for the same major as the intended Neon project; run as an unprivileged user. The fixture starts and stops its own loopback cluster, applies Yoyo migrations, and provisions separate worker, reader, and migrator logins. Do not supply a remote DSN, AWS profile or real credentials to the tests.

Run the local feature validation checks from the repo root. This example uses a Linux ARM64 environment with the locked development and migration groups, Terraform and Checkov installed. Terraform provider initialization and dependency audit can access their public registries; the unit and integration test processes stay offline except for loopback. Confirm every Lambda uses `PassThrough`, no IAM policy grants X-Ray trace writes, and the built package contains neither the X-Ray SDK nor its distribution metadata.

```bash
source .venv/bin/activate
python --version
pg_config --version
# Replace <major> with the selected Neon PostgreSQL major.
export RESEARCH_TEST_POSTGRES_MAJOR="<major>"
python -m pytest
python -m ruff check .
python -m ruff format --check .
python -m mypy --strict
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra init -backend=false -input=false
terraform -chdir=infra validate
terraform -chdir=infra/bootstrap init -backend=false -input=false
terraform -chdir=infra/bootstrap validate
checkov -d infra --framework terraform
python -m pip_audit --require-hashes --no-deps -r requirements-runtime-linux-arm64.lock
python -m pip_audit --require-hashes --no-deps -r requirements-dev-linux-arm64.lock
```

Use the pinned Linux ARM64 Lambda Python 3.13 AL2023 image, staged locally and set as `LAMBDA_BUILD_IMAGE`. Stage the wheels in the matching build environment, then run the [existing builder](../../scripts/build_market_data_zip.sh). It installs offline and validates package size, imports, ABI and native notices. Record the SHA-256 of the resulting package.

```bash
python -m pip download --require-hashes --only-binary=:all: \
  -r requirements-runtime-linux-arm64.lock --dest wheelhouse/linux-arm64
bash scripts/build_market_data_zip.sh
sha256sum build/market-data.zip
```

After implementation, cover these acceptance scenarios in the pytest run above:

| Scenario | Expected evidence |
|---|---|
| Disclosure and knowledge matrix (both companies) | `tests/unit/test_facts.py` and `tests/integration/test_facts_lookup.py` cover later filings about earlier periods, late value/disclosure receipts, restatements, withholding, cutoff-day evidence and DST/UTC boundaries. Date-only results do not carry a precise timestamp. |
| Fact keys and version conflicts | `tests/unit/test_facts.py` verifies separate units and periods, zero values, no inferred retractions, unordered same-day conflicts, and that later archive evidence cannot resolve an earlier tie. |
| Evidence and replay | `tests/unit/test_sec_normalization.py` and `tests/integration/test_sec_normalization.py` compare forward, reverse, duplicate and concurrent deliveries; verify exact version/checksum lineage and preserve distinct receipt links. |
| Queue and DB errors | `tests/unit/test_sec_normalization.py`, `tests/unit/test_sec_normalize_replay.py`, and `tests/integration/test_sec_normalization.py` cover invalid evidence, partial SQS failures, unavailable storage, archive-only replay and recovery semantics. Queue depth/redrive checks require separately approved dev resources. |
| Live check safety | `tests/unit/test_sec_normalize_live_check.py` exercises the CLI with fake AWS and API clients. `tests/unit/test_sec_normalization.py` checks probe acknowledgment and fingerprint-only persistence, and `tests/unit/test_s3_bucket_policies.py` checks the verifier permissions. |
| SQL authorization | `tests/integration/test_sec_facts_schema.py` verifies worker/reader/migrator grants, append-only triggers, uniqueness and future-object/default privileges in the disposable local PostgreSQL fixture. |
| Connection replacement | `tests/unit/test_database.py` and the PostgreSQL integration tests verify injected local connection factories and closure on success and failure without contacting Neon or SSM. |
| API and safe output | `tests/unit/test_facts_api.py`, `tests/unit/test_facts.py`, and `tests/integration/test_facts_lookup.py` cover token context, errors, deterministic paging, `as_of` defaults, period boundaries and conflicts. `tests/unit/test_sec_normalization.py` uses log canaries to assert secrets, contact values, raw keys and payloads are absent from logs. |

For the no-tracing checks, inspect `infra/lambda.tf` for `PassThrough`, `infra/iam.tf` for the
absence of `AWSXRayDaemonWriteAccess`, and the runtime lock for the absence of `aws-xray-sdk`.
After building the Lambda artifact, confirm it contains no X-Ray SDK package or distribution
metadata:

```bash
python -c 'from zipfile import ZipFile; z = ZipFile("build/market-data.zip"); assert not any("aws_xray_sdk" in n.lower() or "aws-xray-sdk" in n.lower() for n in z.namelist())'
```

## Optional approved dev live check

A live dev deployment is not required for feature acceptance. If a dev release is separately approved, follow the manual [release procedure](../../docs/runbooks/sec-normalization.md) and run the optional [live check](plan.md#live-check-user-story-4); do not contact the SEC or alter collection schedules.

1. Preview with `python -m scripts.sec_normalize_live_check --target dev`. A preview shows every check as `not-run` and exits non-zero. It opens no AWS sessions.
2. Follow the [live-check invocation](../../docs/runbooks/sec-normalization.md#run-the-live-check) with the short-lived replay, verifier, and evidence profiles after a separately approved release. It covers the missing-evidence probe, archive-only AMD and RDDT replay with a repeat, one authenticated lookup per company re-verified against the exact archived version, the bucket notification routes and the read-only configuration and alarm inspection.
3. If deployed, confirm all project-managed functions use `PassThrough` tracing and have no X-Ray trace-write grants. When there is no deployment, the source configuration and package inspection in Local validation are sufficient.

Record a concise per-check pass/fail result in the runbook. A blocking failure is reported as failed; a recovery rehearsal is not required for feature acceptance.
