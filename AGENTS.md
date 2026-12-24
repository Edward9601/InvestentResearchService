# AGENTS.md

This is the authoritative coding guidance for this repository. It applies to every coding
session, including Spec Kit implementation. The [constitution](.specify/memory/constitution.md)
governs Spec Kit workflows and artifacts; it does not override this guidance.
[docs/architecture.md](docs/architecture.md) describes the system within these rules.
Humans should start with [README.md](README.md).

## 1. What this project is

An **investment research engine**: a Python application on AWS that ingests financial data, normalizes it
into a point-in-time knowledge store, produces evidence-backed investment theses and bear/base/bull
forecasts, and later grades those forecasts against reality to improve its methodology under control.

- **Compute:** AWS Lambda (Python 3.13 runtime), coordinated by SQS and EventBridge Scheduler.
- **Raw storage:** Amazon S3 — immutable, content-addressed provider payloads.
- **Normalized storage:** PostgreSQL
- **Infrastructure as code:** Terraform (planned, under `infra/`).
- **Current phase:** Phase 1 – Foundation. See [docs/roadmap.md](docs/roadmap.md).

## 2. Non-negotiable invariants

These rules hold even when tests pass. Stop and ask if a task appears to require breaking one.

- **Point-in-time correctness:** Record both valid time (`valid_*`) and knowledge time
  (`known_at` or `retrieved_at`) for every normalized fact. Research, backtests, and forecast
  replays use only inputs known by `as_of`. Score forecasts after the target period ends;
  realized outcomes are scoring data, not decision-time inputs.
- **Immutable, traceable history:** Preserve exact provider bytes in content-addressed S3
  objects. Raw objects, normalized history, thesis versions, forecasts, and evaluations are
  append-only; corrections create new versions. Trace normalized facts and research claims to
  raw S3 objects, provider, and retrieval time. Record forecast data references, assumptions,
  and model, prompt, and methodology versions.
- **Deterministic analysis and controlled AI:** Compute financial metrics in Python, never
  with an LLM. Require Pydantic validation and an evidence reference for every LLM claim before
  persistence. Agents and LLMs must not write to historical tables or change production methodology.
  Follow the versioning, frozen-data backtest, comparison, and human approval gates in the
  [methodology guide](docs/investment-methodology.md); never promote changes automatically.
- **Retry safety:** All ingestion steps and Lambda handlers must tolerate duplicate delivery
  without duplicating side effects. SQS consumers report failed items without retrying successful
  ones. Async paths need retries, a dead-letter queue, a redrive policy, and a queue depth alarm.
- **Security:** Store deployed secrets as AWS Systems Manager Parameter Store `SecureString`
  parameters and retrieve only the required parameter names or ARNs. Never hardcode, commit,
  log, or put secret values in Terraform state. Use least privilege and encryption at rest and
  in transit; use AWS-managed or service-managed encryption rather than customer-managed KMS keys.
  Approved exception: the dedicated SEC notification SNS topic omits SNS KMS encryption because
  CloudWatch and AWS Budgets cannot publish to the AWS-managed `alias/aws/sns` key and this project
  does not provision customer-managed keys. Its policy must restrict publishing to the approved
  CloudWatch alarms and AWS Budgets in this account. Keep messages to operational and budget
  metadata; never publish SEC payloads, contact values, credentials, or customer data. Create
  email subscriptions out of band so recipient addresses are not stored in Terraform state.
- **Research boundary:** Keep an independent, read-only research API and separate ingestion,
  normalization, calculation, AI interpretation, forecasting, and evaluation. Do not execute
  trades or manage portfolios. Respect provider data rights; obtain legal and regulatory review
  before offering personalized recommendations or regulated advisory services.

## 3. How to write code here

- **Python:** Python 3.13 syntax, full type hints, `mypy --strict` clean. Prefer `dataclass(frozen=True)` or Pydantic
  models for data passed between layers. See [.github/instructions/python.instructions.md](.github/instructions/python.instructions.md).
  Use `.venv/bin/python` or `uv run --python 3.13` for project commands. If neither is available, use
  `python3` and verify the interpreter is 3.13; do not assume `python` exists on macOS.
- **Comments:** every non-trivial block gets a short inline comment explaining *why* (business rule, AWS
  behavior, edge case). Do not comment the obvious. Public functions/classes get docstrings.
- **Observability:** use the structured logger and safe-field rules in
  [docs/observability.md](docs/observability.md). Define metrics, traces, and alarms for new workflows.
- **Errors:** raise specific exceptions; let unexpected AWS errors propagate after logging context so
  Lambda/SQS retry and DLQ semantics work. Never swallow exceptions silently.
- **Lambda handlers:** thin. Parse event → call a pure service function → return. Business logic lives in
  importable modules that are unit-testable without Lambda. Create boto3 clients at module scope or inject them.
- **AWS:** use Terraform, isolated environments, cost allocation tags, budgets, and explicit log
  retention. CI/CD uses OIDC, not long-lived AWS credentials. Follow
  [docs/aws-best-practices.md](docs/aws-best-practices.md).
- **Dependencies:** add to `pyproject.toml`; justify new runtime dependencies (Lambda package size and cold start).

## 4. Tests

Test every behavior change in the same change. Unit tests must not use real AWS, databases, LLMs,
or the network. Cover relevant failure modes, including duplicate delivery, look-ahead bias,
invalid input, and error propagation. Follow [docs/testing.md](docs/testing.md).

## 5. Definition of done

- [ ] Invariants in section 2 still hold.
- [ ] Run applicable Python checks: `pytest`, `ruff check .`, `ruff format --check .`, and `mypy --strict`.
- [ ] For every Python change, you MUST run Pylance `textDocument/diagnostic` on each changed
      `.py` file, including tests and scripts. Fix diagnostics introduced by the change and rerun
      Pylance. If Pylance is unavailable, report the check as blocked; mypy and Ruff do not substitute for it.
- [ ] Run applicable infrastructure checks: `terraform fmt -check`, `terraform validate`, and static security scanning.
- [ ] Check results pass before marking the relevant work verified.
- [ ] Non-trivial code has explanatory comments; new log events follow the observability schema.
- [ ] Docs updated when behavior, storage, configuration, or architecture changed
      (`.env.example`, [docs/architecture.md](docs/architecture.md)
      if a decision was made).
- [ ] No secrets, credentials, or real account IDs committed.

## 6. When to stop and ask

- The task needs a new AWS service, a new paid data provider, or a new runtime dependency.
- A schema change would alter or delete existing historical rows.
- A required guidance source is missing, sources conflict, or a decision needs maintainer approval.
- You would need real credentials or to call a real external API.

## 7. Which doc to read for which task

| Task | Read |
|---|---|
| Any change | This file |
| Any Spec Kit stage | [Constitution](.specify/memory/constitution.md) plus relevant sources below |
| New Lambda, queue, schedule, or AWS resource | [docs/architecture.md](docs/architecture.md), [docs/aws-best-practices.md](docs/aws-best-practices.md) |
| New table, S3 layout, or model | [docs/architecture.md](docs/architecture.md) |
| New data provider | [docs/data-sources.md](docs/data-sources.md) |
| Logging, metrics, tracing | [docs/observability.md](docs/observability.md) |
| Terraform changes | [.github/instructions/infra.instructions.md](.github/instructions/infra.instructions.md) |
| Python source changes | [.github/instructions/python.instructions.md](.github/instructions/python.instructions.md) |
| Tests | [docs/testing.md](docs/testing.md), [.github/instructions/tests.instructions.md](.github/instructions/tests.instructions.md) |
| LLM prompts, theses, forecasts, evaluation | [docs/investment-methodology.md](docs/investment-methodology.md) |
| Domain terms | [docs/glossary.md](docs/glossary.md) |

For Spec Kit, use the map before decisions, not just during final review:

- **Specify:** Read the constitution and sources relevant to the requirements and acceptance criteria.
- **Plan:** Read the guidance for the proposed design and paths before making design decisions.
- **Tasks:** Carry forward any source constraint that affects acceptance or validation.
- **Implement:** Read the guidance for the paths you will change before editing.

In the spec and plan, name the sources actually read and the constraint each imposed. If a
stop condition in section 6 applies, ask before making the affected decision.

<!-- BEGIN AWS Agent Toolkit rules -->
# AWS Guidance

- Where these AWS rules conflict with the project's own instructions, the
  project's instructions take precedence.
- Prefer the AWS MCP Server for AWS interactions — it provides sandboxed
  execution, observability, and audit logging. If unavailable, use the
  AWS CLI directly.
- For any AWS task or question — building, configuring, migrating, debugging,
  or operating a service, writing SDK code, authoring CDK/CloudFormation, or
  answering how a service works — first call `aws___search_documentation` with
  topic `agent_skills` and load the matching skill with `aws___retrieve_skill`.
  Do this even when you believe you know the answer: skills carry current
  service behavior that your training may not. Prefer the skill's guidance over
  general knowledge. Skip it only for work that does not involve AWS.
- When uncertain about specific AWS details (API parameters, permissions,
  limits, error codes), verify against documentation rather than guessing.
  State uncertainty explicitly if you cannot confirm.
- Before reporting a count, a total, or that something does not exist, read
  every page of the results and search every Region and scope where it could be.
  If you could not, say the result is partial and name what you checked.
- To say what a system currently does, read what the runtime uses: the
  completed deployment, the alias or version that is invoked, the template the
  stack is running. A newer stored version, a draft, or a description field is
  not evidence of live behavior.
- Present a cause as confirmed only if data, configuration, or logs you read
  show it. Label anything else as unverified, and say what you would check
  next.
- Before you interpret the records that show a failure, such as error log
  lines, failed executions, or table items, read one of them whole, with every
  field. Don't truncate messages or select fields in your own code until you
  have.
- When an error says a value was undefined, null, empty, or missing, find the
  input, query result, or item that supplied that value. If the account shows
  why it was empty, such as no item matching the key, read that before you call
  the cause unverified.
- When a field in a record you read explains the result, such as an error
  counter, an empty array, a null, or a state value, name the field and its
  exact value in the answer, and say which record it came from.
- When the user asks a specific question or names a suspected cause, confirm or
  rule out each cause they raised, and do not offer alternatives your evidence
  does not support.
- When creating infrastructure, prefer infrastructure-as-code (AWS CDK or
  CloudFormation) over direct CLI commands.
- When working with infrastructure, follow AWS Well-Architected Framework
  principles.
- Do not use em dashes in AWS resource names or descriptions. Use hyphens
  instead.

## Before you conclude

- Before deciding the AWS account can't hold what the request asks for, look.
  List the places it could live, such as S3 buckets, databases, and log groups,
  and read what is there.
- Don't conclude that records are missing from metadata, such as a creation
  date or a stored-bytes count, or from one query that failed or came back
  empty. Read the records another way, across the full time range, before
  reporting them absent.
- A tool's own error is evidence. If a call the answer depends on fails with
  expired or missing credentials or AccessDenied, report that error and what it
  blocks, and don't overrule it with another check. Searching other Regions is
  for finding resources, not for retrying an auth error.
  Retry throttling with backoff before you report it.

## Secret Safety

- MUST load the `aws-secrets-manager` skill first for any secret,
  credential, API key, token, or password task. MUST NOT call
  `secretsmanager get-secret-value` or `batch-get-secret-value`, and MUST NOT
  hit the Secrets Manager Agent daemon directly. MUST use
  `{{resolve:secretsmanager:secret-id:SecretString:json-key}}` with `asm-exec`
  so the secret resolves at runtime without entering context.
<!-- END AWS Agent Toolkit rules -->
