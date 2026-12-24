# AWS best practices for this project

Applies the [AWS Well-Architected Framework](https://docs.aws.amazon.com/wellarchitected/latest/framework/welcome.html)
and its [Serverless Lens](https://docs.aws.amazon.com/wellarchitected/latest/serverless-applications-lens/welcome.html)
to this repository. Treat items here as requirements unless [architecture.md](architecture.md) says otherwise.

## Security
- **Accounts:** separate AWS accounts per environment (dev, staging, prod) under AWS Organizations.
- **Identity:** CI/CD uses GitHub Actions OIDC roles — no long-lived access keys. Humans use IAM Identity Center.
- **Least privilege:** one IAM role per Lambda; scope actions and resource ARNs (e.g. `s3:PutObject` on
  `arn:aws:s3:::<raw-bucket>/provider=sec_edgar/*`). The ingestion role cannot delete raw objects.
- **Secrets:** Store deployed secrets as Standard Parameter Store `SecureString` parameters encrypted with the
  AWS-managed `aws/ssm` key; application configuration contains only parameter names or ARNs. Scope reads
  to exact parameter ARNs and verify effective access, including path and history reads. The shared AWS-managed
  key provides less independent key-policy control than a customer-managed key. Create and rotate values out
  of band, not through Terraform state, logs or command-line arguments; document and test credential rotation.
  Cache secrets in memory with a bounded lifetime.
- **Encryption:** Use SSE-S3 for S3, SSE-SQS for SQS, and service-default or AWS-managed encryption for
  other services where supported. Do not provision customer-managed KMS keys. AWS-managed or AWS-owned KMS
  keys may still be used by services, including Parameter Store `SecureString`. Use TLS in transit.
  The dedicated SEC notification SNS topic is the sole approved exception to SNS KMS encryption:
  CloudWatch and AWS Budgets cannot publish to a topic encrypted with `alias/aws/sns`, and this
  project does not provision customer-managed keys. Scope its publish policy to those services,
  this account and the approved alarm/budget ARNs. Keep messages to operational and budget metadata;
  never publish SEC payloads, contact values, credentials or customer data. Create recipient
  subscriptions out of band to keep email addresses out of Terraform state.
- **Configuration:** Prefer Lambda environment variables for Terraform-owned non-secret deployment
  settings and exact resource references. Use Parameter Store only for values that require
  controlled secret storage or out-of-band rotation.
- **Network:** Use private connectivity for private AWS databases and TLS for external database
  connections. Do not add a VPC or NAT gateway unless the selected architecture requires it.
- **Data integrity:** S3 versioning + conditional writes; consider S3 Object Lock (governance mode) for raw data.
- **Detection:** CloudTrail (org trail), GuardDuty, Security Hub, IAM Access Analyzer.
- **Supply chain:** pin dependencies, scan with `pip-audit` and Dependabot; sign Lambda code (optional).

## Reliability
- Every async path has a DLQ, a redrive policy, and an alarm on DLQ depth > 0.
- Handlers are idempotent; use natural/content keys and conditional writes, or Powertools Idempotency
  (DynamoDB-backed) for handlers with side effects that cannot be made naturally idempotent.
- Retries with exponential backoff and jitter for provider calls; respect provider rate limits.
- Connect workflow stages with events and queues rather than chaining Lambdas directly; split long work
  into bounded, retry-safe items.
- Verify database backup and restore capabilities and rehearse recovery into a separate target.
  Preserve canonical evidence sources during recovery.
- Set Lambda reserved concurrency for consumers that hit rate-limited providers or the database.

## Performance efficiency
- `arm64` (Graviton) Lambdas; right-size memory with AWS Lambda Power Tuning.
- Initialize clients outside the handler; keep deployment packages small; avoid heavy imports at module scope.
- Bound database connections with pooling or connection limits, Lambda reserved concurrency and
  scoped connect/retry/statement deadlines. Use an appropriate connection mode for migrations.

## Cost optimization
- AWS Budgets with alerts per environment; cost allocation tags (`project`, `environment`, `owner`, `cost-center`).
- S3 lifecycle tiering for raw data; CloudWatch log retention set explicitly (e.g. 30 days dev, 365 prod).
- Verify selected database capacity limits, costs and data residency. Test scale-to-zero wake-up
  behavior against the application's connection deadline.
- LLM calls: per-run token budgets, caching of unchanged inputs, and thresholds so only meaningful changes
  trigger research (see [investment-methodology.md](investment-methodology.md)).
- Prefer VPC endpoints over NAT Gateway for AWS service traffic.

## Operational excellence
- Manage AWS infrastructure in Terraform; no ad hoc console changes in staging/prod.
- Structured logs, metrics, and traces per [observability.md](observability.md); dashboards and alarms as code.
- Deploy with Lambda aliases and gradual traffic shifting (CodeDeploy) in prod; automatic rollback on alarms.
- Runbooks for DLQ redrive, provider outage, and data backfill (add under `docs/runbooks/` as they arise).

## Sustainability
- Event-driven processing over polling; Graviton; avoid reprocessing unchanged data (content hashes).
