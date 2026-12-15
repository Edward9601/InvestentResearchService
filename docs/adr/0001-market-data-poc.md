# ADR 0001: Local market-data ingestion POC

**Status:** Accepted for local implementation  
**Date:** 2026-11-25  
**Approval:** The maintainer explicitly approved the scope, proposed dependency groups and licensing conditions, and publication protocol for the then-current T001 on 2026-11-25. That approval applied to the original fixture-only implementation plan.

**Historical scope notice (2026-11-26):** The maintainer has since selected an SEC-first raw S3 archive for this feature. The [revised plan](../../specs/001-ingest-market-data/plan.md) and [tasks](../../specs/001-ingest-market-data/tasks.md) supersede the fixture-only market-price scope below. This ADR records the earlier decision; it does not approve the new live integration, cloud deployment, or its dependencies.

## Scope

Build and verify the POC locally using synthetic fixtures for RDDT (NYSE/XNYS) and AMD (Nasdaq/XNAS) only. Cover company profiles and unadjusted daily OHLCV, with exact response retention, shared request budgeting, incremental updates, and point-in-time reads. Use disposable local PostgreSQL and fake AWS services for validation. A paid provider, live collection, and cloud provisioning or activation are outside this approval.

## Dependencies and licensing

| Group | Approved for the local POC |
|---|---|
| Python 3.13 runtime | boto3, Pydantic 2, Psycopg 3 binary with parameterized SQL, AWS Lambda Powertools with tracing, and tzdata |
| Development, tests, and calendar generation | pytest, moto for the services used, HTTPX for offline transport tests, Ruff, mypy, pip-audit, and exchange-calendars with a compatible pandas version below 3.1 |
| Migrations only | Yoyo with Psycopg 3 |

No ORM or live-provider transport in the fixture runtime package. This approves the proposed groups and licensing conditions, not unreviewed versions or transitive dependencies. At lock generation, verify licenses and any redistribution obligations for the resolved packages and bundled native libraries on the target platforms. Stop and obtain review if a license is unclear or incompatible; do not substitute or add a runtime dependency without approval. The original fixture stack research has been superseded by the [SEC research](../../specs/001-ingest-market-data/research.md).

## Publication and historical reads

Preserve and verify the exact response bytes before interpreting them. Keep distinct retrieval records even when response bodies match. Append changed facts with effective time, provenance, and normalization rule version; do not overwrite prior facts or let older evidence supersede newer observations.

Stage facts before release. A batch is eligible only once its release is certified and its scheduled knowledge timestamp has been reached. Use that timestamp as `known_at`, not the session date or retrieval time. Readers filter by `known_at <= as_of` before choosing an applicable version and fail closed if an applicable release is unresolved. Expired uncertified releases are rescheduled without backdating. The detailed fixture-only publication protocol and acceptance scenarios have been superseded; normalization is outside the current SEC raw-archive milestone.

## Separate deployment decisions

At the time of this decision, Parameter Store `SecureString` with the AWS-managed `aws/ssm` key and service-default encryption were scoped to a possible dev-only POC. On 2026-11-26, the maintainer subsequently selected these approaches repository-wide; see [AWS guidance](../aws-best-practices.md) and the [SEC plan](../../specs/001-ingest-market-data/plan.md#decisions-and-approval-gates). Neither decision authorizes deployment or live collection.
