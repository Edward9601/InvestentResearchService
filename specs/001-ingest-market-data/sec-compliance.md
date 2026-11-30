# SEC source and access evidence

**Status:** Mapping and guidance evidence recorded for [T003](./tasks.md). This record
does not approve deployment or live collection; recheck current guidance before activation.

## Company mappings

The maintainer ran the approved local submissions checks and supplied the results below.
Each HTTP 200 response contained the listed CIK, name and ticker. The explicit mappings are
in [sec-company-mappings.json](./sec-company-mappings.json); future code should use them
rather than resolve tickers dynamically. The timestamps below are the local script's
post-response observation times in UTC.

| Ticker | CIK | Returned name | Source | Observed at (UTC) | Status | Retry-After |
|---|---|---|---|---|---|---|
| AMD | `0000002488` | ADVANCED MICRO DEVICES INC | [Submissions](https://data.sec.gov/submissions/CIK0000002488.json) | 2026-11-27T20:43:35.4095524Z | 200 | None reported |
| RDDT | `0001713445` | Reddit, Inc. | [Submissions](https://data.sec.gov/submissions/CIK0001713445.json) | 2026-11-27T20:43:35.8191211Z | 200 | None reported |

The reported AMD former-names list was empty. The RDDT list contained `Reddit, Inc.`; no
effective dates were included in the output. The current ticker arrays confirm AMD and RDDT,
but the supplied output does not establish a complete ticker-change history.

## Access and use guidance

On 2026-11-27, the maintainer reported reviewing SEC guidance and supplied the following
summary. Direct retrieval of the SEC access, developer and API documentation from this
environment returned HTTP 403, so these entries are not represented as an independent
full-page review.

| Source | Maintainer-reported guidance |
|---|---|
| [Accessing EDGAR Data](https://www.sec.gov/os/accessing-edgar-data) | Declare a User-Agent; its example includes a name and contact email. Limit requests and download only what is needed. The current maximum is 10 requests per second. |
| [Developer Resources](https://www.sec.gov/developer) | The maximum applies per user across machines; excessive requests can be blocked. |
| [EDGAR APIs](https://www.sec.gov/page/sec-api-documentation) | Submissions and XBRL APIs are updated throughout the day; nightly bulk downloads are an option for large collections. |
| [Rate control announcement](https://www.sec.gov/filergroup/announcements-old/new-rate-control-limits) | The SEC publishes rate-control guidance; recheck the current linked policy before live activation. |

The maintainer reported finding no retention restriction in the material reviewed; this is
not proof that no restriction exists elsewhere. Filings can contain personal information.
Before live activation, review applicable collection, retention and reuse guidance directly,
and do not imply SEC affiliation.

## Planned request configuration and observations

- **User-Agent:** The local checks used `PersonalResearch/1.0 (contact: <email>)`. The contact
  value is omitted from this record and must be supplied out of band for future requests.
- **Rate:** A maximum of 5 requests per second is a proposed starting cap, not an implemented
  or verified configuration. The operator must account for other clients under the SEC's
  user-wide limit and recheck the policy before activation.
- **Observed restriction:** Direct documentation requests from this environment returned
  HTTP 403. The two maintainer-run submissions requests returned 200 with no `Retry-After`
  reported. A successful response does not establish permission for every future use or
  prove that no restriction exists.
- **Local verification attempt:** PowerShell rejected the proposed User-Agent format with
  `System.FormatException` while constructing the AMD request. No HTTP response was received;
  the submissions endpoint's access status remains unknown.
- **Live checks:** The maintainer approved the two manual read-only submissions requests
  for mapping verification before the deployment prerequisites in [T013](./tasks.md).
  The local script waited 250 ms between them; this is not a configured collector-wide cap.
