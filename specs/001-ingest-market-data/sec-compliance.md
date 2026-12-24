# SEC source and access evidence

Guidance checked: 2026-12-06. Recheck the linked SEC policy before live collection. This review
supports the source choice; it does not authorize provisioning or SEC collection under [T013](./tasks.md).

## Company mappings

The CIKs were validated against the linked SEC submissions responses. The exact validation
timestamps are in [sec-company-mappings.json](./sec-company-mappings.json).

| Ticker | CIK | SEC submissions response |
|---|---|---|
| AMD | `0000002488` | [ADVANCED MICRO DEVICES INC](https://data.sec.gov/submissions/CIK0000002488.json) |
| RDDT | `0001713445` | [Reddit, Inc.](https://data.sec.gov/submissions/CIK0001713445.json) |

Use these explicit mappings; do not infer CIKs from an ambiguous ticker.

## Official guidance

| Source | Applicable guidance |
|---|---|
| [Developer Resources](https://www.sec.gov/about/developer-resources) and [Privacy and Security Policy](https://www.sec.gov/about/privacy-information) | Moderate downloads; at most 10 requests/second per user across machines. Excessive or unclassified automated access may be blocked. |
| [Accessing EDGAR Data](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) | Download only what is needed and declare a descriptive User-Agent with a contact address. Published filings may later be corrected or removed. |
| [EDGAR data APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) | Public submissions and XBRL company-facts JSON require no API key. The primary submissions response may reference additional history files outside this milestone. |

These pages state no specific retention period for public API responses. That limited observation
does not establish rights for every use or redistribution. Keep archived snapshots tied to their
retrieval time and do not present them as current SEC data. Filings can contain personal information.

## Collector settings

- Maximum request rate: **1 request/second** for this collector. Account for other clients under
  the SEC's user-wide limit; honor any `Retry-After` and durable cooldown. When a `403`, `429` or
  `503` carries no usable `Retry-After`, back off for a default **600 seconds** (about the length
  of an SEC automated-access block); this is a project choice, not a documented SEC value.
- Maximum complete response: **25 MiB**. Surface oversize responses; verify suitability in the
  approved smoke rather than truncating archived data.
- User-Agent: descriptive, contact-bearing value to be provisioned out of band as Parameter Store
  `SecureString` at `/research-engine/sec/user-agent`; omit its value from chat, Terraform state,
  logs and receipts.
- Cost alert threshold: **$10/month**. This sends notifications; it does not cap spending.
- Recurring schedule: **disabled** until a successful T014 smoke and separate T015 approval.
