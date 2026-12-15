# Research: SEC EDGAR first

This milestone archives SEC company facts and primary submissions for AMD and RDDT. It does not
include prices, a commercial provider, PostgreSQL normalization or full filing history. The
[SEC evidence record](./sec-compliance.md) holds the CIK mappings, current official guidance
and collector settings. No commercial-provider agreement is a prerequisite for this scope.

## Design decisions

- [SEC data APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)
  provide public JSON submissions and XBRL facts without an API key. The initial submissions
  response can point to older files; fetching those is deferred.
- S3-first storage preserves raw, point-in-time evidence without provisioning a database.
  It does not provide normalized fact queries or historical reconstruction yet.
- A serial fetch Lambda uses durable shared rate and cooldown state. Its 1 request/second cap
  does not govern unrelated clients. Uncertain sends pause collection for operator review.
- Content-addressed objects and distinct immutable receipts preserve each retrieval without
  copying unchanged bodies. [S3 notifications are at least once](https://docs.aws.amazon.com/AmazonS3/latest/userguide/EventNotifications.html),
  so SQS processing and receipt reconciliation must be idempotent. A receipt points to the raw
  body; it does not place the body in an SQS message.
- The receipt notification uses SSE-SQS and a source-scoped queue policy. The
  [S3 destination guidance](https://docs.aws.amazon.com/AmazonS3/latest/userguide/grant-destinations-permissions-to-s3.html)
  informs the policy; effective delivery remains a T014 smoke check. Do not change to a
  customer-managed key without a separate design decision.
- Terraform supplies non-secret bucket names, Scheduler ARNs and limits as Lambda environment
  variables. The contact-bearing User-Agent uses out-of-band `SecureString` with the AWS-managed
  `aws/ssm` key. S3 uses SSE-S3 and queues use SSE-SQS. No customer-managed KMS key is provisioned.
  Review actual service configuration and cost before deployment.
- CloudWatch alarm and AWS Budgets publishers cannot use an SNS topic encrypted with
  `alias/aws/sns`; a customer-managed key conflicts with the project decision and adds cost.
  The maintainer approved a dedicated notification topic without SNS KMS encryption, scoped
  publisher policies, and an out-of-band email subscription. This exception is limited to
  operational and budget metadata; see [ADR 0003](../../docs/adr/0003-sec-notification-topic.md).

Provisioning and live collection remain gated by [T013](./tasks.md); recurring scheduling
requires successful T014 smoke and separate T015 approval.
