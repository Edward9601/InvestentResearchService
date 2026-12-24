# Contract: Facts Lookup API v1

## Request and caller

`GET /v1/facts/{company}[?as_of=YYYY-MM-DD][&period_from=YYYY-MM-DD][&period_to=YYYY-MM-DD][&limit=100][&cursor=...]`

- Only `AMD` or `RDDT`, uppercase.
- `as_of` is the **knowledge cutoff**: the response contains facts for any reporting period that were publicly disclosed and archived by the end of that date. It does not select facts about that date. It is an actual calendar date, not an instant, and uses the exclusive next-midnight boundary defined in the [data model](../data-model.md#as-of-selection).
- `as_of` is optional. When it is omitted, the reader resolves it once to the current calendar date in `America/New_York` at request time and returns `as_of_defaulted: true`; otherwise `as_of_defaulted` is `false`. A defaulted cutoff is still open, so repeated calls on the same day may return newly archived facts. Defaulting happens only at this API edge: internal research, backtest and forecast code must pass an explicit `as_of`.
- Optional `period_from` and `period_to` filter by **valid time**: they keep facts whose period end date (the instant date for point-in-time facts, the end date for durations) is within the inclusive range. Either bound may be omitted for an open range; `period_from` after `period_to` is invalid input. The filter is applied after as-of version resolution and never changes which version is selected. A period filter does not relax the as-of cutoff.
- Optional `limit` is an integer from 1 to 200 (default 100). Only the returned opaque `next_cursor` is supported for continuation with the same company, resolved `as_of`, period range and limit; a continuation never re-resolves a defaulted `as_of`. Validate length, format and binding before using cursor fields as query parameters. Reject duplicate or unknown parameters. A malformed cursor is invalid input, not a request for page one.
- Internet-reachable HTTPS API Gateway HTTP API. The Angular app calls its separate .NET backend, which forwards `Authorization: Bearer <user access token>` over TLS. Use OAuth authorization code with PKCE for the user flow and mint `facts/read` on the designated app client for all approved signed-in users. Cognito self sign-up is disabled; no groups, ID tokens, client-credentials tokens or AWS IAM identity grant read access. Configure bearer as the sole authorizer identity source.
- The JWT authorizer checks the designated issuer, expected audience/client, signature/time claims and `facts/read`. The Lambda accepts only API Gateway's validated context with `token_use=access`, exact approved `client_id`, issuer and required scope. Missing trusted context is denied, never inferred from caller-supplied headers. No JWT processing library in the handler.

## Response

On `200`, the JSON object contains `company`, `as_of` (the resolved date), `as_of_defaulted`, `period_from` and `period_to` (echoed dates or null), `timezone` (`America/New_York`), `status`, `items`, and `next_cursor` (string or null). `status` is `ok` for a page of facts, `partial` for a mix, or `conflict` when the page contains only conflicts. An already authorized continuation that reaches the end returns `ok` with an empty `items` array and `next_cursor: null`. Resolve facts before pagination and order by canonical natural key. Each page uses the requested as-of cutoff, but separate pages are not a frozen snapshot across concurrent replay; restart after replay if the caller needs a single consistent enumeration.

| Item fields | Shape |
|---|---|
| Shared | `kind`: `fact` or `conflict`. `key`: `{taxonomy, concept, unit, period: {kind, start, end}}`. Period kind is `duration` or `instant`; `start` is null for `instant`; non-null dates are ISO `YYYY-MM-DD`. |
| `fact` | `amount` as an exact decimal string; `accession`; `known_at` as UTC RFC 3339; `public_availability`: `{date, precision, timestamp}` (`date` or `instant` precision, `timestamp: null` for date only); `value_evidence`; `disclosure_evidence`; `exact_time_evidence` only if applicable and distinct from the chosen disclosure proof. |
| `conflict` | The key and a stable `code`: `unresolved_version_order` or `contradictory_disclosure`; no candidate amount. |
| Each evidence object | `{provider, dataset, accession, retrieved_at, receipt_key, receipt_version_id, raw_key, raw_version_id, sha256, size_bytes}`. Keys and versions identify objects in the configured evidence bucket; no presigned URL or AWS permission is conferred. |

An authorized maintainer can match the response to the evidence bucket using a separately approved read-only AWS role and verify both the returned value and any separate disclosure proof. Neither the gateway, Lambda nor caller should log raw keys, response bodies, token claims or evidence payloads. Application responses use `Cache-Control: no-store`; no shared lookup cache.

## Errors and throttling

| HTTP | Meaning |
|---|---|
| `400` | `invalid_input`: unsupported company, invalid calendar date, `period_from` after `period_to`, or invalid paging arguments. |
| `401` / `403` | No valid access token, invalid app/issuer/token use or insufficient scope; no facts. Gateway-managed responses need not use the application error envelope. |
| `404` | `no_eligible_evidence`: first page has no eligible values or eligible conflicts for the resolved cutoff and period range; says nothing about whether a public filing exists. |
| `429` | API Gateway throttled the request; use bounded client retry and honor `Retry-After` if provided. |
| `503` | `read_unavailable`: a bounded transient database read/connection failure; not an empty result. |
| `500` | `read_failure`: unexpected read or processing failure; no partial success result. |

Application errors use `{ "error": { "code": "...", "request_id": "..." } }` with a safe service correlation ID and no raw text. The .NET caller normalizes gateway-generated authorization/throttling errors and unexpected gateway `5xx` by HTTP status, without assuming the application envelope there.
