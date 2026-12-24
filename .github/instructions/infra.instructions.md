---
applyTo: "infra/**"
---

# Infrastructure (Terraform) rules

Full guide: [docs/aws-best-practices.md](../../docs/aws-best-practices.md).

- One IAM role per Lambda with least-privilege, resource-scoped policies. No `*` actions or resources unless
  AWS requires it (document why in a comment).
- S3 buckets: Block Public Access on, versioning on, SSE-S3 default encryption, TLS-only bucket policy,
  lifecycle rules for raw data tiering, access logging.
- Use SQS-managed encryption (SSE-SQS) and service-default encryption where supported; do not
  provision customer-managed KMS keys. AWS-managed or AWS-owned keys may still be used by services.
  The dedicated SEC notification SNS topic is an approved exception: omit SNS KMS encryption
  because CloudWatch and AWS Budgets cannot publish to `alias/aws/sns`. Restrict its policy to
  those services and this account, limit messages to operational/budget metadata, and manage
  email subscriptions out of band so recipient addresses stay out of Terraform state.
- Store deployed secrets as Parameter Store `SecureString` using the AWS-managed `aws/ssm` key.
  Scope reads to exact parameter ARNs, verify effective access, and manage values outside Terraform
  state. Use standard parameters and standard throughput unless a documented need requires more.
- Every SQS queue has a DLQ with a redrive policy and an alarm on DLQ depth. Queue visibility timeout ≥ 6×
  the consuming Lambda timeout.
- Every Lambda sets explicit timeout, memory, reserved/maximum concurrency where needed, log retention,
  architecture `arm64`, and `PassThrough` tracing. Use structured logs, metrics, and alarms instead
  of active tracing.
- Neon: follow the [architecture's connection and recovery requirements](../../docs/architecture.md#neon-postgresql).
  Do not provision Neon projects or roles in Terraform or place database credentials in state.
- Tag every resource with `project`, `environment`, `owner`, `cost-center` (use provider `default_tags`).
- Remote state in S3 with locking; no secrets in `.tfvars` committed to git.
- Run `terraform fmt -check`, `terraform validate`, and a static scanner (e.g. `checkov`/`tfsec`) before finishing.
