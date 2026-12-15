# ADR 0002: SEC-first raw ingestion

**Status:** Selected for planning and offline implementation  
**Date:** 2026-11-27

## Context

The maintainer wants a personal research project to begin collecting SEC data in AWS without
first selecting a commercial price provider or deploying a database. The earlier
[fixture-only ADR](./0001-market-data-poc.md) remains a historical decision and does not
authorize live SEC collection or deployment.

## Decision

- Start with SEC EDGAR company facts and primary submissions for AMD and RDDT. Archive raw
  responses and retrieval metadata; prices, full filing history, normalization and PostgreSQL
  are outside this milestone.
- Use EventBridge Scheduler to invoke a fetch Lambda. Archive complete response bytes and a
  separate immutable receipt in S3; receipt notifications send references through SQS to a
  processing Lambda. A receipt is not itself proof of a successful item.
- Protect append-only evidence, verify integrity, coordinate SEC request rates durably, and
  make duplicate delivery, partial failures and recovery observable. The
  [implementation plan](../../specs/001-ingest-market-data/plan.md) defines the details.
- Use Terraform-managed Lambda environment variables for non-secret deployment configuration,
  and Standard Parameter Store `SecureString` only for the contact-bearing User-Agent.
  Use service-managed encryption without provisioning customer-managed KMS keys.

## Dependencies and approvals

Prefer the standard library and already approved components where suitable. Obtain maintainer
approval before adding any new runtime dependency; this ADR does not approve any new package
or live transport. The previous ADR's dependency approval was limited to its local POC.

Offline tests must not use real AWS or SEC endpoints. The maintainer separately approved up
to two manual read-only submissions requests to verify CIK mappings before deployment
prerequisites. Verify current SEC guidance and mappings, and obtain separate approval before
provisioning or live collection. Approve recurring schedule activation separately after the
cloud smoke test.

## Consequences

Raw evidence can be collected without a database or commercial price vendor, but it does not
provide normalized facts, historical point-in-time queries or complete filing history. AWS
costs, permissions, effective overwrite protections and receipt-notification delivery still
need verification in the approved environment. The
[SEC research](../../specs/001-ingest-market-data/research.md) records evidence and unresolved
source-access limitations.
