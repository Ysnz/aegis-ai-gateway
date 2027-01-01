"""Measure gateway overhead with the mock model:

docker compose exec -T gateway python - KEY < scripts/bench.py
"""

import asyncio
import statistics
import sys
import time

import httpx

SECONDS = 8
BODY = {
    "model": "mock",
    "max_tokens": 50,
    "messages": [
        {"role": "user", "content": "Summarise the contract for jane@mail.example, phone +1 415 555 2671."}
    ],
}


async def measure(client: httpx.AsyncClient, workers: int) -> None:
    timings: list[float] = []
    stop = time.perf_counter() + SECONDS

    async def worker() -> None:
        while time.perf_counter() < stop:
            started = time.perf_counter()
            (await client.post("/v1/chat/completions", json=BODY)).raise_for_status()
            timings.append((time.perf_counter() - started) * 1000)

    await asyncio.gather(*(worker() for _ in range(workers)))
    cuts = statistics.quantiles(timings, n=100)
    print(
        f"| {workers} | {len(timings) / SECONDS:.0f} | {cuts[49]:.1f} ms | {cuts[94]:.1f} ms | {cuts[98]:.1f} ms |"
    )


async def main() -> None:
    headers = {"Authorization": f"Bearer {sys.argv[1]}"}
    limits = httpx.Limits(max_connections=100)
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", headers=headers, limits=limits) as client:
        for _ in range(50):
            (await client.post("/v1/chat/completions", json=BODY)).raise_for_status()
        print("| Concurrent callers | Requests/s | p50 | p95 | p99 |\n|---|---|---|---|---|")
        for workers in (1, 10, 50):
            await measure(client, workers)


asyncio.run(main())
