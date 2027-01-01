"""HTTP side of invoice reviews. Ownership is always checked in Postgres, never taken from the request."""

import asyncio
import os
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict
from temporalio.client import Client, WorkflowUpdateFailedError, WorkflowUpdateRPCTimeoutOrCancelledError
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from app import audit
from app.keys import Caller
from app.pipeline import ApiError
from app.workflow import TASK_QUEUE, DecisionInput, InvoiceReview, ReviewInput, workflow_id

_client: Client | None = None


def unavailable() -> ApiError:
    # A new one each time: a shared exception would collect every traceback, and the requests in them.
    return ApiError(503, "workflow_unavailable", "Temporal or its worker is not running")


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject"]


async def connect_temporal() -> Client:
    return await Client.connect(os.environ.get("TEMPORAL_ADDRESS") or "localhost:7233")


async def temporal() -> Client:
    """Connect on first use: Temporal is optional, and the gateway must start without it."""
    global _client
    if _client is None:
        try:
            async with asyncio.timeout(5):
                _client = await connect_temporal()
        except (RuntimeError, OSError):
            raise unavailable() from None
    return _client


async def start(db, caller: Caller, invoice_id: str) -> dict:
    async with db.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT status FROM invoices WHERE tenant = %s AND id = %s", (caller.tenant, invoice_id)
            )
        ).fetchone()
    if row is None:
        raise ApiError(404, "not_found", "No such invoice")
    if row[0] != "open":
        raise ApiError(409, "conflict", "Only open invoices can be reviewed")
    try:
        handle = await (await temporal()).start_workflow(
            InvoiceReview.run,
            ReviewInput(caller.tenant, invoice_id, caller.key_id),
            id=workflow_id(caller.tenant, invoice_id),
            task_queue=TASK_QUEUE,
            rpc_timeout=timedelta(seconds=5),
        )
    except WorkflowAlreadyStartedError:
        raise ApiError(409, "conflict", "This invoice already has an open review") from None
    except RPCError:
        raise unavailable() from None
    run_id = handle.result_run_id
    async with db.connection() as conn:
        # The worker inserts the same row; whoever is first wins. This makes GET work at once.
        await conn.execute(
            """INSERT INTO reviews (run_id, tenant, invoice_id, status) VALUES (%s, %s, %s, 'proposing')
               ON CONFLICT (run_id) DO NOTHING""",
            (run_id, caller.tenant, invoice_id),
        )
        details = {"run_id": run_id, "invoice": invoice_id, "key": caller.key_id}
        await audit.append(conn, caller.tenant, "review.started", details)
    return {"review_id": run_id, "status": "proposing"}


async def get(db, caller: Caller, run_id: str) -> dict:
    async with db.connection() as conn:
        row = await (
            await conn.execute(
                """SELECT invoice_id, status, old_total::text, new_total::text, explanation FROM reviews
                   WHERE tenant = %s AND run_id = %s""",
                (caller.tenant, run_id),
            )
        ).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "No such review")
        await audit.append(conn, caller.tenant, "review.read", {"run_id": run_id, "key": caller.key_id})
    fields = ("invoice_id", "status", "old_total", "new_total", "explanation")
    return {"review_id": run_id, **dict(zip(fields, row, strict=True))}


async def decide(db, caller: Caller, run_id: str, decision: str) -> dict:
    review = await get(db, caller, run_id)
    outcome = "approved" if decision == "approve" else "rejected"
    handle = (await temporal()).get_workflow_handle(
        workflow_id(caller.tenant, review["invoice_id"]), run_id=run_id
    )
    try:
        await handle.execute_update(
            InvoiceReview.decide, DecisionInput(outcome, caller.key_id), rpc_timeout=timedelta(seconds=10)
        )
    except WorkflowUpdateFailedError:
        raise ApiError(409, "conflict", "This review is not waiting for a decision") from None
    except WorkflowUpdateRPCTimeoutOrCancelledError:
        raise unavailable() from None
    except RPCError as error:
        if error.status == RPCStatusCode.NOT_FOUND:
            raise ApiError(409, "conflict", "This review is already closed") from None
        raise unavailable() from None
    return {"review_id": run_id, "decision": outcome}
