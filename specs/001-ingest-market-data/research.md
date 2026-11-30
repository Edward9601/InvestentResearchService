# Research: SEC EDGAR First

**Revised**: 2026-11-26. The earlier market-price vendor comparison is superseded for this milestone. No commercial price provider, paid plan, or written commercial-vendor retention agreement is a prerequisite.

## Source evidence

- The SEC describes [data.sec.gov APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) for company submissions and XBRL financial facts. Its documentation says these APIs require no authentication or API key. Company facts and the primary submissions JSON are the selected sources; the submissions response can reference older files that are not in this milestone.
- The SEC's [developer resources](https://www.sec.gov/about/developer-resources) and [access guidance](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) state that EDGAR data is freely accessible and give a current maximum of 10 requests/second per user across machines. The repository's [provider guide](../../docs/data-sources.md) calls for a descriptive User-Agent with contact email. Use a conservative lower configured rate and recheck the official guidance before activation.
- The APIs provide filings metadata and financial facts, not daily OHLCV prices. Commercial market-price selection is deferred until price ingestion is actually requested.

The SEC pages were identified through search results; direct retrieval returned HTTP 403 in this environment. The maintainer subsequently reviewed and supplied a summary of the official guidance; see the evidence record below. Recheck applicable terms and access guidance before live activation. This limited SEC-specific check does not require surveying other vendors or obtaining speculative commercial licensing.

## Source check: 2026-11-27

See [SEC source and access evidence](./sec-compliance.md) for the maintainer-provided policy
summary, proposed request configuration and remaining checks.

Search-indexed excerpts from official SEC pages supported the mappings below. The maintainer
subsequently confirmed both using the SEC submissions endpoints; the response evidence and
explicit mappings are in [sec-compliance.md](./sec-compliance.md).

| Ticker | Company | CIK | SEC source |
|---|---|---|---|
| AMD | Advanced Micro Devices, Inc. | `0000002488` | [Entity page](https://www.sec.gov/edgar/browse/?CIK=0000002488); [filing index](https://www.sec.gov/Archives/edgar/data/2488/000000248826000018/0000002488-26-000018-index.html) |
| RDDT | Reddit, Inc. | `0001713445` | [Entity page](https://www.sec.gov/edgar/browse/?CIK=1713445); [filing index](https://www.sec.gov/Archives/edgar/data/1713445/000192458126000005/0001924581-26-000005-index.htm) |

The indexed [SEC access guidance](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)
describes free downloads, a maximum of 10 requests per second, and gives a User-Agent example
with a name and contact email. The indexed [developer guidance](https://www.sec.gov/about/developer-resources)
states that the limit is per user across machines and that excessive requests can be blocked.
Use a descriptive contact User-Agent and a conservative rate, accounting for other clients.

Direct retrieval of the SEC access, developer and API documentation, as well as the
maintainer-supplied [rules and regulations page](https://www.sec.gov/rules-regulations),
returned HTTP 403; these observations are from search excerpts, not a complete direct review
by the assistant. The maintainer reported reviewing SEC guidance and finding no specific
retention restriction in that material; that is not proof that none applies. T013 requires a
fresh check before live collection.

## Practical design tradeoffs

- S3-first avoids provisioning a database before there is data to normalize. It also means no normalized fact queries or historical point-in-time reconstruction yet.
- One bounded, serial fetch Lambda with durable shared rate/cooldown state keeps SEC access coordination simple across its invocations. Its rate control does not govern other independently operated clients; the operator must account for all use under the SEC policy. An unresolved send pauses collection for operator review rather than risking an undocumented retry.
- The maintainer selected Scheduler -> fetch Lambda -> S3 receipt notification -> SQS -> processing Lambda. [S3 notifications are at least once](https://docs.aws.amazon.com/AmazonS3/latest/userguide/EventNotifications.html), so processing and reconciliation must be idempotent. An SQS message carries a receipt reference, not the SEC body; the [SQS message limit](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/quotas-messages.html) is 1 MiB.
- [S3 destination guidance](https://docs.aws.amazon.com/AmazonS3/latest/userguide/grant-destinations-permissions-to-s3.html) requires a source-scoped queue policy and discusses a key policy when SSE-KMS uses a customer-managed key. An [AWS re:Post article](https://www.repost.aws/knowledge-center/sqs-s3-event-notification-sse) broadly prescribes a customer-managed key for an encrypted destination without distinguishing SSE-SQS. The selected SSE-SQS path therefore remains subject to an approved isolated-cloud delivery smoke; do not silently switch to a customer-managed key if it fails.
- Content-addressed bodies plus separate receipts avoid repeated body copies while preserving each observation. A failure between object creation and receipt can leave an orphan and require refetching; do not claim exactly-once capture or silently delete evidence.
- The maintainer selected Parameter Store and no customer-managed KMS keys repository-wide. [Standard Parameter Store pricing](https://aws.amazon.com/systems-manager/pricing/) has no additional charge for standard parameters at standard throughput; higher throughput and other resources may incur charges. This does not make the deployment free.
- [SecureString uses AWS KMS](https://docs.aws.amazon.com/systems-manager/latest/userguide/secure-string-parameter-kms-encryption.html), defaulting to the AWS-managed `aws/ssm` key; ordinary `String` is not a substitute for secrets. [Scheduler uses an AWS-owned KMS key](https://docs.aws.amazon.com/scheduler/latest/UserGuide/encryption-rest.html) by default. These keys do not require customer-managed key provisioning, but have less customer control over key policies and lifecycle. Use scoped IAM and verify effective permissions.
- [SSE-S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/UsingEncryption.html) and [SSE-SQS](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-configure-sqs-sse-queue.html) provide service-managed encryption without provisioning customer-managed keys. Check actual service configuration, regional pricing and remaining operating costs before deployment.
