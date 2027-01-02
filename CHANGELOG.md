# Changelog

Notable changes, in the format of [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

First version:

- OpenAI-compatible chat endpoint with failover between OpenAI, Gemini and OpenRouter, and a mock model that needs no key.
- Daily budget in USD per tenant, reserved before each provider call.
- Masking of personal data and secrets, blocking of known prompt injections, redaction of replies.
- Append-only, hash-chained audit log with a verify command.
- Read-only MCP server, limited by a Postgres role and row-level security.
- Invoice review workflow on Temporal with human approval.
- Optional Langfuse tracing, and Promptfoo security evals in CI.

### Security

Found in a review of the first version. The database rules apply to new volumes only.

- Two kinds of hostile text could block the gateway for seconds to minutes: repeated token starts, and long runs of separators after a number.
- A timeout, or another failure that a tenant's own request may cause, no longer makes other tenants skip the provider.
- Requests refused while Temporal is down no longer stay in memory.
- Waiting for a free connection is no longer charged as if a provider had been called.
- Temporal's UI, which has no login, is off and its port is not published.
- The audit check reads the log table itself. Starting and reading a review write audit rows.
- An answer without choices counts as a refusal and is not retried elsewhere.
- Invoice lines that look like an injection, or are too long, no longer make the review fail; it has no explanation then.
- The MCP server refuses filters on free text, and its role cannot create temporary tables or large objects.
- Workflow ids of different tenants cannot collide.
- Gemini API keys in the newer `AQ.` format are masked too.
