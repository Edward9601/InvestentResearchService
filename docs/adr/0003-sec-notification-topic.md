# ADR 0003: Low-cost SEC notification topic

**Status:** Approved for implementation  
**Date:** 2026-12-06

## Context

The SEC ingestion environment needs CloudWatch alarm and AWS Budgets notifications. The
maintainer prefers a low-cost portfolio setup, no customer-managed KMS keys, and no recipient
email address in Terraform state.

AWS guidance states CloudWatch alarms cannot publish to an SNS topic encrypted with the
AWS-managed `alias/aws/sns` key. AWS Budgets also requires a topic policy that permits its
service principal to publish. A customer-managed KMS key could support service publishing but
would add key costs and conflict with the project's no-CMK rule.

## Decision

- Create a dedicated SNS topic without SNS KMS encryption. This is a narrow exception to the
  repository's at-rest encryption preference, approved only for this notification topic.
- Restrict `sns:Publish` to `cloudwatch.amazonaws.com` for the SEC alarm-name prefix and
  `budgets.amazonaws.com` for this account, using `aws:SourceAccount` and `aws:SourceArn`.
- Keep messages to operational alarm and budget metadata. Never publish SEC response data,
  the SEC contact/User-Agent, credentials or customer data.
- Create email subscriptions out of band through the SNS console. Do not place recipient
  addresses in Terraform variables, state or command history.
- Do not reuse the account's existing billing topic unless its subscriber and intended use are
  separately confirmed.

## Consequences

This avoids customer-managed key costs and keeps recipient addresses out of Terraform state,
but notification messages are not protected by SNS KMS server-side encryption. SNS publishes
and email delivery may still incur usage-based charges. The topic policy and message contents
must remain narrowly scoped. The recurring SEC schedule remains disabled until separate T015
approval.

## References

- [AWS CloudWatch encrypted SNS topic guidance](https://repost.aws/knowledge-center/cloudwatch-receive-sns-for-alarm-trigger)
- [AWS Budgets SNS topic policy guidance](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-sns-policy.html)
- [SEC ingestion plan](../../specs/001-ingest-market-data/plan.md)
