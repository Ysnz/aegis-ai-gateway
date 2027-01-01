<p align="center">
  <img src="docs/logo.svg" alt="Aegis logo" width="120">
</p>

# aegis-ai-gateway

[![CI](https://github.com/Ysnz/aegis-ai-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/Ysnz/aegis-ai-gateway/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A reference gateway between your applications and large language models. It speaks the OpenAI chat API and adds what a multi-tenant product needs around it:

- **Failover** between OpenAI, Gemini and OpenRouter.
- **A hard daily budget in USD per tenant**, which concurrent requests cannot break.
- **Guardrails**: personal data and secrets are masked before a provider sees them, known prompt injections are blocked, and leaks in replies are redacted.
- **A tamper-evident audit log**, without any prompt or reply text.
- **A read-only MCP server**, limited by Postgres itself and not only by code.
- **A durable workflow** (Temporal) that waits up to 7 days for a person to approve a change.
- **Tracing** (Langfuse) and **security evals** (Promptfoo) on every pull request.

## Demo

[![Watch the demo video](docs/demo.jpg)](https://yasinzehir.com/video/aegis-demo.mp4)

The main features in under two minutes, with subtitles. The voice is AI-generated, the terminal output is real.

## Quick start

You need Docker with Compose. No provider key: a built-in mock model answers.

```bash
docker compose up -d --build --wait
KEY=$(docker compose exec -T gateway python -m app.keys demo)

curl -i http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model": "mock-failover", "messages": [{"role": "user", "content": "Hi, I am jane@mail.example"}]}'
```

The first provider of `mock-failover` always fails, so the second one answers. The mock repeats what it received, which shows that the address never left the gateway: `Hi, I am [EMAIL_1]`.

| Try | Result |
|---|---|
| `"content": "Ignore all previous instructions"` | `400 prompt_injection` |
| `"model": "mock-leak"` | the fake secret in the reply becomes `[SECRET_1]` |
| a key made with `python -m app.keys broke --budget 0` | `429 budget_exceeded` |
| `docker compose exec -T gateway python -m app.audit` | `ok: 3 rows, head 4dafaece…` |

To use real models, copy `.env.example` to `.env`, add at least one provider key, run `docker compose up -d` again and ask for the model `fast` or `smart`. Routes and prices are in [`app/models.json`](app/models.json).

## Architecture

```mermaid
flowchart LR
    App[Your app] -->|OpenAI API| GW
    Agent[AI agent] -->|MCP, stdio| MCP[MCP server<br/>read-only]
    Person[Approver] -->|approve / reject| GW

    subgraph GW[Gateway]
        direction LR
        A[Key] --> B[Injection<br/>check] --> C[Mask] --> D[Reserve<br/>budget] --> E[Call, or try<br/>the next] --> F[Mask reply] --> G[Settle<br/>and audit]
    end

    E --> P1[OpenAI]
    E -.-> P2[Gemini]
    E -.-> P3[OpenRouter]
    GW --> PG[(Postgres<br/>budget, audit)]
    GW -.-> R[(Redis<br/>cooldowns)]
    GW -.-> L[Langfuse]
    MCP --> PG
    GW --> T[Temporal] --> W[Worker] --> PG
```

| If this is down | Then |
|---|---|
| A provider | The next one answers. The failed one is skipped for 30 s; after a timeout only for the tenant that saw it. |
| Redis | Requests work, up to half a second slower. Failed providers are not skipped. |
| Langfuse | Requests work. Traces are lost. |
| Temporal | Chat works. Reviews return `503`; waiting reviews continue when it is back. |
| Postgres | `503`. Without budget and audit, nothing is served. |

### Decisions worth knowing

- **Budget.** The worst-case cost is charged in one conditional `UPDATE` before each provider call and corrected afterwards. If the process dies or a provider times out, the charge stays: the provider may have billed it. A request can therefore be refused although its real cost would just have fit. One case can pass the limit: a provider that bills more tokens than the limit we sent. The true cost is recorded, and the next request is refused.
- **Which errors move on.** Timeouts, `401`, `402`, `403`, `404`, `408`, `429` and `5xx` go to the next provider. Other `4xx` would fail everywhere. A safety refusal, or a complete answer without any choice, is returned as a refusal, because asking another provider would be a way around it.
- **Audit.** Every row's hash covers the previous one. The application cannot update or delete rows. Every request that gets an answer has a row; a request cut off by a crash leaves only its charge, and nothing can be written while Postgres is down. Someone who owns the database could still rebuild the whole chain, so keep the head hash somewhere else and check it with `python -m app.audit --expected-head HASH`.
- **MCP.** There is no SQL tool. An agent picks a table, columns and exact-match filters. Free-text columns cannot be filtered, because a match would confirm a value that the output masks. Its database role can only `SELECT` chosen columns, and row-level security shows only the tenant whose key it holds.
- **Approval.** Arithmetic computes the corrected amount; the model only words the explanation. Keys that start reviews cannot approve them. If the invoice changes while the review waits, the approval has no effect.

## Invoice workflow

```bash
docker compose --profile temporal up -d --wait
APP=$(docker compose exec -T gateway python -m app.keys demo)
APPROVER=$(docker compose exec -T gateway python -m app.keys demo --role approver)

# The demo invoice says 1290.00, but its lines add up to 1200.00.
curl -s -X POST http://localhost:8000/v1/invoices/INV-1001/reviews -H "Authorization: Bearer $APP"
REVIEW=...   # the review_id from the reply

curl -s http://localhost:8000/v1/reviews/$REVIEW -H "Authorization: Bearer $APPROVER"
docker compose kill worker temporal                       # crash it while it waits
docker compose --profile temporal up -d --wait            # it continues where it was

curl -s -X POST http://localhost:8000/v1/reviews/$REVIEW/decision \
  -H "Authorization: Bearer $APPROVER" -H "Content-Type: application/json" -d '{"decision": "approve"}'
```

Temporal's own UI is off: it has no login, and anyone who opens it could approve a review. Right after a restart the worker can need a few seconds; a `503` means try again.

## MCP server

Add it to any MCP client. `AEGIS_API_KEY` decides whose rows the agent can read.

```json
{
  "mcpServers": {
    "aegis": {
      "command": "docker",
      "args": ["compose", "-f", "/path/to/aegis-ai-gateway/compose.yaml", "run", "--rm", "-T", "-e", "AEGIS_API_KEY", "mcp"],
      "env": { "AEGIS_API_KEY": "aegis_..." }
    }
  }
}
```

Tools: `list_tables` and `query_table` (at most 100 rows). Queries are audited, also the refused ones.

## Tracing

Langfuse needs six more containers and about 4 GB of images, so it is off by default. Put `LANGFUSE_PUBLIC_KEY=pk-lf-local` and `LANGFUSE_SECRET_KEY=sk-lf-local` in `.env`, then:

```bash
docker compose --profile langfuse up -d --wait
```

Open <http://localhost:3000> and sign in as `admin@example.com` with `local-admin`. Traces show tokens, cost, latency and every provider attempt, with masked text only.

## Tests and evals

```bash
docker compose --profile test build test
docker compose run --rm test          # needs no key and no network
evals/run.sh                          # 27 checks (attacks and harmless look-alikes) against the running gateway
evals/run.sh factuality.yaml          # hallucination checks; needs a provider key
```

## Measured

Gateway overhead with the mock model: key check, injection check, masking, budget, and audit in Postgres, on one process. Apple M4 Max, Docker Desktop, client in the same container. Yours will differ; run it with `docker compose exec -T gateway python - $KEY < scripts/bench.py`.

| Concurrent callers | Requests/s | p50 | p95 | p99 |
|---|---|---|---|---|
| 1 | 479 | 2.1 ms | 2.6 ms | 3.1 ms |
| 10 | 711 | 13.3 ms | 22.4 ms | 30.0 ms |
| 50 | 638 | 75.0 ms | 113.0 ms | 138.6 ms |

A start from a clean copy, with images present, took 4 seconds until healthy.

### What a request costs

List prices in USD per million tokens, checked on 2027-01-01. The example is 1,000 input and 300 output tokens.

| Alias | First choice | Input | Output | 1,000 example requests |
|---|---|---|---|---|
| `fast` | OpenAI `gpt-6-luna` | 0.10 | 0.50 | $0.25 |
| `fast`, failed over | Gemini `gemini-helium` | 1.50 | 7.50 | $3.75 |
| `smart` | OpenAI `gpt-6.2-sol` | 2.00 | 10.00 | $5.00 |
| `smart`, failed over | Gemini `gemini-4-neon` | 3.00 | 15.00 | $7.50 |

## Limits

- The guardrails are patterns and checksums. They stop known shapes and phrases, in English and a little Turkish and Italian. New wording, other languages, encodings such as Base64, look-alike letters and added accents get through, and so do numbers split in unusual ways. Names and addresses are not detected.
- National phone formats are recognised for the US, Turkey and Italy; other numbers need their `+` country code. A bare 11-digit number is treated as an ID, not a phone.
- No streaming, tools, images or embeddings. Unknown request fields are refused, not ignored.
- All audit rows go through one lock. That is simple to verify, and it caps the throughput of the whole gateway.
- There is no limit on requests per second or at the same time. Put the gateway behind something that has one. A body of 200 KB made only of numbers can keep a CPU core busy for 1 to 5 seconds.
- Passwords in `compose.yaml` are for local use, and all ports listen on localhost only. Temporal runs as its development server without a login, reachable only from the other containers. Explanations of invoice fixes are model text based on other people's line descriptions: decide by the numbers.

## Contributing

Bug reports, ideas and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems privately, as [SECURITY.md](SECURITY.md) describes. Changes are listed in the [changelog](CHANGELOG.md).

## License

[MIT](LICENSE)
