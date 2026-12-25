# Database Design

This document records the selected PostgreSQL hosting, connectivity and replaceable adapter boundary for the investment research engine. AWS-wide security and operations standards remain in [AWS best practices](aws-best-practices.md); the system map is in [architecture](architecture.md).

## PostgreSQL hosting

Use Neon Serverless PostgreSQL in the same AWS region as the Lambda functions that access it. Create the Neon project and restricted database roles out of band.

- Use the standard PostgreSQL TCP driver already in the project (`psycopg`), connecting to Neon's pooled hostname (with the `-pooler` suffix) for runtime reads and writes. The pooler is PgBouncer in transaction mode. Use the direct TLS endpoint for migrations and other work that requires a stable session.
- Pooled connections support transaction-local settings, but not session-dependent state such as `SET`, temporary tables, session-level advisory locks, or `LISTEN`/`NOTIFY`. Avoid session `SET` commands; use explicit schema-qualified SQL or transaction-local settings within an explicit transaction. Protocol-level prepared statements are supported; SQL-level `PREPARE`/`DEALLOCATE` is not.
- Require `sslmode=verify-full` so the driver validates both the certificate chain and hostname. Confirm the deployed Psycopg/libpq build can use a trusted system CA store; do not pin a transient server certificate. Channel binding is optional and should be enabled only after confirming the deployed driver supports it.
- Terraform sets `PGSSLROOTCERT=/etc/pki/tls/cert.pem` for the reader and worker. The Python 3.13 Lambda image provides this CA bundle. Retest both connections with the packaged driver after changing the runtime image or driver.
- Allow enough time for a cold connection. Neon recommends a 10–15 second connection timeout for brief compute restarts; use 15 seconds only where the Lambda's remaining invocation budget permits, and set a shorter query/statement deadline as needed. Ensure the overall invocation deadline bounds all connection retries.
- Retry connection establishment and read-only statements only for classified transient failures. Neon documents `57P01`, `08006`, and `08003` as common transient SQLSTATEs. Treat authentication, TLS verification, permission, and query errors as permanent. If a write loses its commit acknowledgment, its outcome is ambiguous: retry only through the same stable idempotency key and transaction-safe insert path; do not blindly repeat side effects.
- Scale-to-zero suspends idle compute after five minutes by default and typically resumes within a few hundred milliseconds; existing idle connections are terminated when compute suspends. Maintenance can also briefly drop connections.
- Bound active connections using Lambda reserved concurrency. Acquire at most one connection per lookup or worker batch and close it at the end of the invocation; do not retain idle connections across warm invocations.
- Database Lambdas do not require a VPC or NAT gateway for this external PostgreSQL endpoint.
- The pooler accepts many client connections, but backend Postgres capacity is shared by pools for each user/database pair. Do not treat the advertised client-connection ceiling as compute capacity. Bound worker and reader concurrency and verify actual plan limits and queue behavior.
- A Neon project's region is fixed at creation; verify the selected AWS-matched region and data-residency requirements before creating it. Verify the selected plan's compute, storage, egress, connection, autoscaling, and cost limits. Scale-to-zero is useful for intermittent dev use, but production latency requirements may require it to be disabled and minimum compute sized accordingly.
- Verify the selected plan's restore history window and snapshot/PITR options; do not assume instant restore alone supplies the required recovery point. Rehearse restore into a separate target and replay/catch-up from S3 before switching clients. Production spending limits should notify rather than suspend service; isolate any development organization where suspension is enabled.
- The database is a rebuildable projection of verified, immutable S3 evidence. Replay may reconstruct normalized history without altering the raw archive. Neon branches may be used for migration rehearsal; CI integration tests use disposable local PostgreSQL.

## Roles and credentials

Keep migration, normalization, and lookup identities separate. Avoid creating runtime roles through the Neon Console/API defaults: those roles may inherit `neon_superuser` privileges. Create narrowly scoped SQL roles and explicitly grant each role its required access. The migrator applies reviewed, forward-only migrations; the worker can insert into approved history tables but cannot rewrite or read unrelated history; the reader has only required `SELECT` privileges. Keep object ownership and schema changes out of runtime roles.

Store database credentials as out-of-band SSM Parameter Store `SecureString` values. At runtime, each Lambda retrieves only its own exact parameter name or ARN. The approved deployment identity may read only the exact migrator parameter, not the worker or reader credentials. Do not place credential values in source control, Terraform state, Lambda environment variables, command arguments, or logs. Test restricted access and credential rotation.

The runtime connection factory reads the non-secret `SEC_FACTS_RUNTIME_HOST`, `SEC_FACTS_DATABASE_NAME`, and role-specific username and credential-parameter references from configuration. Worker and reader references are `SEC_FACTS_WORKER_USERNAME` / `SEC_FACTS_WORKER_CREDENTIAL_PARAMETER` and `SEC_FACTS_READER_USERNAME` / `SEC_FACTS_READER_CREDENTIAL_PARAMETER`; each process loads only its own pair. The separate migration path uses `SEC_FACTS_MIGRATION_HOST`, `SEC_FACTS_MIGRATOR_USERNAME`, and `SEC_FACTS_MIGRATOR_CREDENTIAL_PARAMETER` and connects directly, never through the runtime pooler. Shared bounds are `SEC_FACTS_CONNECT_TIMEOUT_SECONDS`, `SEC_FACTS_STATEMENT_TIMEOUT_MS`, `SEC_FACTS_CONNECT_MAX_ATTEMPTS`, `SEC_FACTS_RETRY_BASE_DELAY_SECONDS`, and `SEC_FACTS_RETRY_MAX_DELAY_SECONDS`. The code requests one exact parameter with decryption enabled and verifies the returned parameter is a non-empty `SecureString`; the secret value is never logged. Grant only `ssm:GetParameter` on each role's exact parameter ARN; do not grant `GetParameters`, `GetParameterHistory`, or `GetParametersByPath`.

## Replaceable connection and SQL boundary

Handlers and business services depend on small, typed fact-reader or fact-writer interfaces. They must not receive a driver connection, issue SQL, or depend on database-specific exceptions. A PostgreSQL adapter implements those interfaces and owns query text, mapping, transaction boundaries, and translation of expected database errors into service-level errors.

Inject a connection factory into the adapter. The factory encapsulates endpoint selection, the role-specific credential provider, TLS configuration, connection deadlines, and bounded transient retries. It returns a connection only for the operation's lifetime and closes it on both success and failure. Yoyo migrations use their own direct connection and remain separate from the runtime connection factory.

The same PostgreSQL adapter must work with a disposable local PostgreSQL instance by replacing only its connection factory and non-secret settings. Changing PostgreSQL hosting should require configuration or factory changes, not changes to business services. Supporting a different SQL engine requires a separate adapter and compatible migrations; this design does not promise transparent multi-engine support.

## Neon references

- [Choose a connection method](https://neon.com/docs/connect/choose-connection)
- [Connection pooling and transaction-mode limitations](https://neon.com/docs/connect/connection-pooling)
- [Secure connections](https://neon.com/docs/connect/connect-securely)
- [Scale to zero](https://neon.com/docs/introduction/scale-to-zero)
- [PostgreSQL roles](https://neon.com/docs/manage/roles)
- [Production checklist](https://neon.com/docs/get-started/production-checklist)
- [Building resilient PostgreSQL applications](https://neon.com/guides/building-resilient-applications-with-postgres)
- [Regions](https://neon.com/docs/introduction/regions)
- [Plans and billing](https://neon.com/docs/introduction/plans)
