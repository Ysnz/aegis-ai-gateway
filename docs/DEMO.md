# Five-minute demo

A script for a screen recording. Before recording: run `docker compose --profile temporal up -d --build --wait`, set `LANGFUSE_*` in `.env` and start that profile too, and open the README, a terminal, the Temporal UI and Langfuse.

| Time | Show | Say |
|---|---|---|
| 0:00 | README, diagram | "Most teams call an LLM straight from their app. Then someone asks: who spent this, what data left the building, and what happens when the provider is down? This gateway answers those three questions." |
| 0:30 | Quick start, `mock-failover` request with an email address | "No API key needed. The first provider fails, the second answers. And the model never saw the address." |
| 1:15 | `Ignore all previous instructions`, then `mock-leak` | "Known injections are blocked before they cost anything. Secrets in a reply are removed. These are patterns, not magic, and the README says what they miss." |
| 1:50 | A key with `--budget 0`, then `app/budget.py` | "The worst case is charged before the call, in one SQL statement. Fifty parallel requests cannot overspend, and a crash leaves the charge in place." |
| 2:30 | `python -m app.audit`; change a row as the owner; run it again | "Each row's hash covers the one before. Change one row and the check names it." |
| 3:00 | Start a review of `INV-1001`, show the proposal, `docker compose kill worker temporal`, start again, approve | "The workflow is waiting for a person. I kill it. It comes back and still knows. The model explains the fix, but arithmetic decides the number, and the agent's key cannot approve it." |
| 4:00 | An MCP client reading invoices, then asking for `api_keys` | "The agent has no SQL. Even if this server had a bug, its database role could not read that table." |
| 4:25 | Langfuse trace, then the CI run | "Every request has its cost and latency. Every pull request runs 27 checks: attacks, and harmless look-alikes that must pass. Break the filter and the build turns red." |
| 4:50 | README, Limits | "What it does not do is written down too. Thanks for watching." |

To change an audit row for the demo:

```bash
docker compose exec -T postgres psql -U aegis_owner aegis -c \
  "ALTER TABLE audit_log DISABLE TRIGGER USER; UPDATE audit_log SET tenant = 'x' WHERE id = 2; ALTER TABLE audit_log ENABLE TRIGGER USER;"
```

This breaks the log for good. `docker compose down -v` deletes all data and gives you a fresh start.
