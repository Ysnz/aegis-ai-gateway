"""One chat request, from injection check to audited reply. The HTTP API and the worker both use it."""

import asyncio
import os
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal

import httpx
import redis.asyncio
from psycopg_pool import AsyncConnectionPool
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app import audit, budget, providers
from app.db import create_pool
from app.guardrails import Masker, find_injection
from app.keys import Caller
from app.tracing import Tracer

ATTEMPT_SECONDS = 30
TOTAL_SECONDS = 60
DEFAULT_MAX_TOKENS = 1024
# Also keeps prompts below the size where providers start charging long-context prices.
MAX_BODY_BYTES = 200_000


def encodable(text: str) -> str:
    """Refuse half characters (lone surrogates), which JSON allows and UTF-8 does not."""
    if any("\ud800" <= char <= "\udfff" for char in text):
        raise ValueError("text is not valid Unicode")
    return text


Text = Annotated[str, AfterValidator(encodable)]

StopText = Annotated[Text, Field(max_length=256)]


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "developer", "user", "assistant"]
    content: Text


class ChatRequest(BaseModel):
    # Unknown fields are refused: silently dropping one would change what the caller gets.
    model_config = ConfigDict(extra="forbid")
    model: Text
    messages: list[Message] = Field(min_length=1)
    stream: bool = False
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, ge=0, le=1)
    stop: StopText | Annotated[list[StopText], Field(max_length=4)] | None = None
    max_tokens: int | None = Field(None, gt=0, le=32768)
    max_completion_tokens: int | None = Field(None, gt=0, le=32768)

    @model_validator(mode="after")
    def one_limit(self):
        if self.max_tokens and self.max_completion_tokens:
            raise ValueError("use max_tokens or max_completion_tokens, not both")
        return self


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, audited: bool = False):
        super().__init__(message)
        self.status, self.code, self.message, self.audited = status, code, message, audited


@dataclass
class Runtime:
    db: AsyncConnectionPool
    redis: redis.asyncio.Redis
    http: httpx.AsyncClient
    tracer: Tracer


@asynccontextmanager
async def open_runtime():
    cache = redis.asyncio.from_url(os.environ["REDIS_URL"])
    tracer = Tracer()
    limits = httpx.Limits(max_connections=200)
    # Waiting for a free connection must end before the attempt does: it costs nothing, a timeout stays charged.
    timeout = httpx.Timeout(ATTEMPT_SECONDS, connect=5, pool=5)
    async with (
        create_pool() as db,
        httpx.AsyncClient(timeout=timeout, limits=limits) as http,
    ):
        try:
            yield Runtime(db, cache, http, tracer)
        finally:
            await cache.aclose()
            tracer.close()


@dataclass(frozen=True)
class Completion:
    body: dict
    provider: str
    usd: Decimal


async def complete(rt: Runtime, caller: Caller, request: ChatRequest) -> Completion:
    started = time.monotonic()
    request_id = f"chatcmpl-{uuid.uuid4().hex}"
    masker = Masker()
    attempts: list[dict] = []
    charged = Decimal(0)
    details = {"request_id": request_id, "key": caller.key_id}

    async def refuse(event: str, status: int, code: str, message: str, **extra) -> ApiError:
        async with rt.db.connection() as conn:
            await audit.append(conn, caller.tenant, event, {**details, "code": code, **extra})
        return ApiError(status, code, message, audited=True)

    if request.stream:
        raise await refuse("chat.rejected", 400, "unsupported", "Streaming is not supported")
    if request.model not in providers.ROUTES:
        # The name is not audited: it is free text from the caller.
        raise await refuse("chat.rejected", 404, "model_not_found", "Unknown model")
    details["model"] = request.model
    hops = providers.usable_hops(request.model)
    if not hops:
        raise await refuse("chat.rejected", 503, "no_provider", "No provider is configured for this model")

    # System and developer messages are the application's own text, so they may talk about instructions.
    # Joined, so that a phrase split over two messages is found too.
    user_text = "\n".join(m.content for m in request.messages if m.role in ("user", "assistant"))
    # Guardrails run in a thread: a hostile 200 KB body can take seconds.
    rule = await asyncio.to_thread(find_injection, user_text)
    if rule:
        raise await refuse(
            "chat.blocked", 400, "prompt_injection", "The request looks like a prompt injection", rule=rule
        )

    payload = {
        "messages": await asyncio.to_thread(
            lambda: [{"role": m.role, "content": masker.mask(m.content)} for m in request.messages]
        ),
        "max_tokens": request.max_tokens or request.max_completion_tokens or DEFAULT_MAX_TOKENS,
        **request.model_dump(include={"temperature", "top_p"}, exclude_none=True),
    }
    if request.stop:
        stops = [request.stop] if isinstance(request.stop, str) else request.stop
        payload["stop"] = [masker.mask(s) for s in stops]
    masked_input = dict(masker.counts)
    # A token is at least one byte, so bytes are a safe upper bound; 16 covers each message's framing.
    max_prompt_tokens = 16 + sum(len(m["content"].encode()) + 16 for m in payload["messages"])

    if len(hops) > 1:
        cooling = await providers.cooling(rt.redis, hops, caller.tenant)
        if not all(cooling):
            attempts += [
                {"provider": h.provider, "model": h.model, "result": "skipped_cooldown"}
                for h, cold in zip(hops, cooling, strict=True)
                if cold
            ]
            hops = [h for h, cold in zip(hops, cooling, strict=True) if not cold]

    span = rt.tracer.start(caller.tenant, request_id, request.model, payload["messages"])

    async def fail(status: int, code: str, message: str, event: str = "chat.failed") -> ApiError:
        error = await refuse(event, status, code, message, attempts=attempts, cost_usd=str(charged))
        rt.tracer.end(span, output=None, usage=(0, 0), usd=charged, attempts=attempts)
        return error

    try:
        for hop in hops:
            left = TOTAL_SECONDS - (time.monotonic() - started)
            if left <= 0:
                break
            attempt = {"provider": hop.provider, "model": hop.model}
            attempts.append(attempt)
            worst_case = hop.cost(max_prompt_tokens, payload["max_tokens"])
            day = await budget.reserve(rt.db, caller.tenant, worst_case)
            if day is None:
                attempt["result"] = "over_budget"
                raise await fail(
                    429,
                    "budget_exceeded",
                    "This request could exceed the tenant's daily budget",
                    "chat.over_budget",
                )
            try:
                reply = await providers.call(rt.http, hop, payload, min(ATTEMPT_SECONDS, left))
            except providers.ProviderError as error:
                attempt["result"] = error.reason
                if error.maybe_billed:
                    charged += worst_case
                else:
                    async with rt.db.connection() as conn:
                        await budget.adjust(conn, caller.tenant, day, -worst_case)
                if not error.try_next:
                    raise await fail(400, "provider_rejected", "The provider rejected the request") from None
                await providers.start_cooldown(rt.redis, hop, caller.tenant if error.own_fault else None)
                continue

            attempt["result"] = "ok"
            usage = reply.usage or (max_prompt_tokens, payload["max_tokens"])
            cost = hop.cost(*usage)
            content = await asyncio.to_thread(masker.mask, reply.content) if reply.content is not None else None
            refusal = await asyncio.to_thread(masker.mask, reply.refusal) if reply.refusal is not None else None
            masked_output = {k: n - masked_input.get(k, 0) for k, n in masker.counts.items()}
            async with rt.db.connection() as conn:
                await budget.adjust(conn, caller.tenant, day, cost - worst_case)
                await audit.append(
                    conn,
                    caller.tenant,
                    "chat.completed",
                    {
                        **details,
                        "attempts": attempts,
                        "prompt_tokens": usage[0],
                        "completion_tokens": usage[1],
                        "cost_usd": str(charged + cost),
                        "over_reservation": cost > worst_case,
                        "latency_ms": round((time.monotonic() - started) * 1000),
                        "masked_input": masked_input,
                        "masked_output": {k: n for k, n in masked_output.items() if n},
                    },
                )
            rt.tracer.end(
                span, output=content or refusal or "", usage=usage, usd=charged + cost, attempts=attempts
            )
            message = {"role": "assistant", "content": content}
            if refusal is not None:
                message["refusal"] = refusal
            body = {
                "id": request_id,
                "object": "chat.completion",
                "created": int(time.time()),
                "model": request.model,
                "choices": [{"index": 0, "message": message, "finish_reason": reply.finish_reason}],
                "usage": {
                    "prompt_tokens": usage[0],
                    "completion_tokens": usage[1],
                    "total_tokens": sum(usage),
                },
            }
            return Completion(body, hop.provider, charged + cost)

        raise await fail(502, "all_providers_failed", "No provider could answer")
    except ApiError:
        raise  # fail() has closed the trace.
    except BaseException:
        rt.tracer.end(span, output=None, usage=(0, 0), usd=charged, attempts=attempts)
        raise
