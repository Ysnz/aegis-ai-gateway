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
