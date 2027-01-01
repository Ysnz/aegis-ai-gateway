import logging
from contextlib import asynccontextmanager
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg_pool import PoolTimeout
from starlette.exceptions import HTTPException

from app import audit, pipeline, reviews
from app.keys import Caller, find_caller
from app.pipeline import ApiError, ChatRequest

# Also keeps prompts below the size where providers start charging long-context prices.
MAX_BODY_BYTES = 200_000
ERROR_HEADERS = {
    "invalid_api_key": {"WWW-Authenticate": "Bearer"},
    # OpenAI clients retry a 429 by default, which cannot help before the next UTC day.
    "budget_exceeded": {"x-should-retry": "false"},
}
log = logging.getLogger(__name__)


class BodyLimit:
    """Refuse large bodies while reading them, before any parsing."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        body, more = bytearray(), True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > MAX_BODY_BYTES:
                error = ApiError(413, "request_too_large", f"The body is over {MAX_BODY_BYTES} bytes")
                response = await error_response(Request(scope), error)
                return await response(scope, receive, send)
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with pipeline.open_runtime() as app.state.rt:
        yield


app = FastAPI(title="aegis-ai-gateway", version="0.1.0", lifespan=lifespan)
app.add_middleware(BodyLimit)
bearer = HTTPBearer(auto_error=False)


async def error_response(request: Request, error: ApiError) -> JSONResponse:
    """Build an OpenAI-shaped error, and audit it unless that was already done."""
    if request.url.path.startswith("/v1/") and not error.audited:
        caller: Caller | None = getattr(request.state, "caller", None)
        details = {"code": error.code, "status": error.status, "key": caller.key_id if caller else None}
        try:
            async with request.app.state.rt.db.connection() as conn:
                await audit.append(conn, caller.tenant if caller else None, "request.rejected", details)
        except (psycopg.Error, PoolTimeout):
            log.error("could not audit a rejected request: %s", error.code)
            error = ApiError(503, "unavailable", "The gateway cannot reach its database")
    kind = "server_error" if error.status >= 500 else "invalid_request_error"
    return JSONResponse(
        {"error": {"message": error.message, "type": kind, "param": None, "code": error.code}},
        error.status,
        ERROR_HEADERS.get(error.code),
    )


@app.exception_handler(ApiError)
async def on_api_error(request: Request, error: ApiError):
    return await error_response(request, error)


@app.exception_handler(HTTPException)
async def on_http_error(request: Request, error: HTTPException):
    return await error_response(request, ApiError(error.status_code, "http_error", str(error.detail)))


@app.exception_handler(RequestValidationError)
async def on_invalid(request: Request, error: RequestValidationError):
    # Name the field and the problem, never the value: it may be personal data.
    problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5])
    return await error_response(request, ApiError(422, "invalid_request", problems))


@app.exception_handler(Exception)
async def on_bug(request: Request, error: Exception):
    # Starlette logs the traceback; the caller only learns that it was our fault.
    return await error_response(request, ApiError(500, "internal_error", "Internal error"))


@app.exception_handler(psycopg.DataError)
async def on_bad_value(request: Request, error: psycopg.DataError):
    return await error_response(request, ApiError(422, "invalid_request", "A value cannot be stored or compared"))


@app.exception_handler(psycopg.Error)
@app.exception_handler(PoolTimeout)
async def on_database_error(request: Request, error: Exception):
    # No budget check and no audit without the database, so nothing is served.
    log.error("database error: %s", type(error).__name__)
    return await error_response(
        request, ApiError(503, "unavailable", "The gateway cannot reach its database", audited=True)
    )


async def require_key(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Caller:
    caller = await find_caller(request.app.state.rt.db, credentials.credentials) if credentials else None
    if caller is None:
        raise ApiError(401, "invalid_api_key", "Invalid or missing API key")
    request.state.caller = caller
    return caller


def require_role(role: str):
    async def check(caller: Annotated[Caller, Depends(require_key)]) -> Caller:
        if caller.role != role:
            raise ApiError(403, "forbidden", f"This needs a key with the '{role}' role")
        return caller

    return check


AnyKey = Annotated[Caller, Depends(require_key)]
AppKey = Annotated[Caller, Depends(require_role("app"))]
ApproverKey = Annotated[Caller, Depends(require_role("approver"))]


@app.get("/health")
async def health(request: Request) -> dict:
    async with request.app.state.rt.db.connection() as conn:
        await conn.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/v1/chat/completions")
async def chat_completions(body: ChatRequest, caller: AppKey, request: Request, response: Response) -> dict:
    result = await pipeline.complete(request.app.state.rt, caller, body)
    response.headers["x-aegis-provider"] = result.provider
    response.headers["x-aegis-cost-usd"] = f"{result.usd:f}"
    return result.body


@app.post("/v1/invoices/{invoice_id}/reviews", status_code=202)
async def start_review(invoice_id: str, caller: AppKey, request: Request) -> dict:
    return await reviews.start(request.app.state.rt.db, caller, invoice_id)


@app.get("/v1/reviews/{run_id}")
async def get_review(run_id: str, caller: AnyKey, request: Request) -> dict:
    return await reviews.get(request.app.state.rt.db, caller.tenant, run_id)


@app.post("/v1/reviews/{run_id}/decision")
async def decide_review(run_id: str, body: reviews.Decision, caller: ApproverKey, request: Request) -> dict:
    return await reviews.decide(request.app.state.rt.db, caller, run_id, body.decision)
