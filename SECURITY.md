# Security

## Report a problem

Please report it privately: open the [Security tab](https://github.com/Ysnz/aegis-ai-gateway/security) and choose **Report a vulnerability**. Do not open a public issue.

Tell us what an attacker can do, and the steps or the request that show it. Use made-up data. This is a project maintained by one person in spare time, so there is no guaranteed response time.

## What counts

Examples of what we want to hear about:

- One tenant can read or change another tenant's data, or spend its budget.
- A tenant can spend more than its budget.
- The MCP role can write, or can read something outside its tables and columns.
- Text from a prompt or reply ends up in the audit log, or unmasked text in a trace.
- An audit row can be changed without `python -m app.audit --expected-head` noticing.

A new wording that gets past the injection or masking patterns is a known limit, described in the README. Open a normal issue or a pull request for it, with made-up data.

## Supported versions

Only the newest commit on `main` gets fixes.

This is a reference project. The passwords in `compose.yaml` are public and for local use only. Change them, and read the Limits section of the README, before you let anyone else reach it.
