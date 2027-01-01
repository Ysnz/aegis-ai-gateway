"""Model routes, provider calls, and the rules for when to try the next provider."""

import asyncio
import json
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import httpx
from redis.exceptions import RedisError

from app import mock_model

COOLDOWN_SECONDS = 30
MILLION = Decimal(1_000_000)
# name: (key variable, base URL variable, default base URL, name of the output limit field)
PROVIDERS = {
    "openai": ("OPENAI_API_KEY", "OPENAI_BASE_URL", "https://api.openai.com/v1", "max_completion_tokens"),
    "gemini": (
        "GEMINI_API_KEY",
        "GEMINI_BASE_URL",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "max_tokens",
    ),
    "openrouter": ("OPENROUTER_API_KEY", "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1", "max_tokens"),
}


@dataclass(frozen=True)
class Hop:
    provider: str
    model: str
    input: Decimal
    output: Decimal

    def cost(self, prompt_tokens: int, completion_tokens: int) -> Decimal:
        # shortcut: ignores cached-token discounts, so it can over-count; add cached prices if that matters.
        return (self.input * prompt_tokens + self.output * completion_tokens) / MILLION


@dataclass(frozen=True)
class Reply:
    content: str | None
    refusal: str | None
    finish_reason: str
    usage: tuple[int, int] | None  # (prompt, completion) tokens, if the provider reported them


class ProviderError(Exception):
    def __init__(self, reason: str, *, try_next: bool = True, maybe_billed: bool = False):
        super().__init__(reason)
        self.reason, self.try_next, self.maybe_billed = reason, try_next, maybe_billed


ROUTES = {
    alias: [Hop(**hop) for hop in hops]
    for alias, hops in json.loads(Path(__file__).with_name("models.json").read_text(), parse_float=Decimal).items()
    if alias != "//"
}


def usable_hops(alias: str) -> list[Hop]:
    """The alias's hops, without providers that have no API key configured."""
    return [h for h in ROUTES[alias] if h.provider == "mock" or os.environ.get(PROVIDERS[h.provider][0])]


async def call(http: httpx.AsyncClient, hop: Hop, payload: dict, timeout: float) -> Reply:
    if hop.provider == "mock":
        if hop.model == "mock-down":
            raise ProviderError("http_503")
        return parse_reply(mock_model.complete(hop.model, payload["messages"]))

    key_env, url_env, default_url, limit_field = PROVIDERS[hop.provider]
    body = {**payload, "model": hop.model, limit_field: payload["max_tokens"]}
    if limit_field != "max_tokens":
        del body["max_tokens"]
    try:
        async with asyncio.timeout(timeout):
            response = await http.post(
                f"{(os.environ.get(url_env) or default_url).rstrip('/')}/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {os.environ[key_env]}"},
            )
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        raise ProviderError("unreachable") from None
    except (TimeoutError, httpx.TimeoutException):
        raise ProviderError("timeout", maybe_billed=True) from None
    except httpx.HTTPError:
        raise ProviderError("connection_lost", maybe_billed=True) from None

    status = response.status_code
    if status != 200:
        # Anything wrong with our key, our quota, our model name or the provider itself: the next may work.
        # Other 4xx mean the request is bad, and it would be bad everywhere.
        try_next = status in (401, 402, 403, 404, 408, 429) or not 400 <= status < 500
        # A timeout behind the provider's own proxy can come after the tokens were generated.
        raise ProviderError(f"http_{status}", try_next=try_next, maybe_billed=status in (408, 504, 524))
    try:
        return parse_reply(response.json())
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError("malformed_reply", maybe_billed=True) from None


def parse_reply(data: dict) -> Reply:
    choice = data["choices"][0]
    message, usage = choice["message"], data.get("usage")
    content, refusal = message.get("content"), message.get("refusal")
    if not all(part is None or isinstance(part, str) for part in (content, refusal)):
        raise TypeError("content is not text")
    tokens = None
    if usage:
        prompt, completion = int(usage["prompt_tokens"]), int(usage["completion_tokens"])
        # Some providers report hidden reasoning tokens only in the total.
        tokens = (prompt, max(completion, int(usage.get("total_tokens") or 0) - prompt))
    return Reply(content, refusal, choice.get("finish_reason") or "stop", tokens)


def _cooldown_key(hop: Hop) -> str:
    return f"aegis:cooldown:{hop.provider}:{hop.model}"


async def cooling(redis, hops: list[Hop]) -> list[bool]:
    """Which hops failed recently. Redis is optional: without it nothing is skipped."""
    try:
        async with asyncio.timeout(0.25):
            return [v is not None for v in await redis.mget([_cooldown_key(h) for h in hops])]
    except (RedisError, OSError):
        return [False] * len(hops)


async def start_cooldown(redis, hop: Hop) -> None:
    try:
        async with asyncio.timeout(0.25):
            await redis.set(_cooldown_key(hop), 1, ex=COOLDOWN_SECONDS)
    except (RedisError, OSError):
        pass
