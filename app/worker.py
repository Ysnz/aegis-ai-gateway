"""Temporal worker: python -m app.worker"""

import asyncio
import logging
import os
from decimal import Decimal

from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

from app import audit, pipeline
from app.keys import Caller
from app.reviews import connect_temporal
from app.workflow import TASK_QUEUE, InvoiceReview, ReviewInput


class Activities:
    def __init__(self, rt: pipeline.Runtime):
        self.rt = rt

    @activity.defn
    async def propose(self, run_id: str, review: ReviewInput) -> str:
        """Compare the total with the lines. Returns 'pending' or 'consistent'."""
        async with self.rt.db.connection() as conn:
            await conn.execute(
                """INSERT INTO reviews (run_id, tenant, invoice_id, status) VALUES (%s, %s, %s, 'proposing')
                   ON CONFLICT (run_id) DO NOTHING""",
                (run_id, review.tenant, review.invoice_id),
            )
            # One statement, so the version always belongs to the lines that were added up.
            version, currency, old_total, new_total, lines = await (
                await conn.execute(
                    """SELECT i.version, i.currency, i.total,
                              round(coalesce(sum(l.quantity * l.unit_price), 0), 2),
                              coalesce(string_agg(l.description || ': ' || l.quantity || ' x ' || l.unit_price,
                                                  '; ' ORDER BY l.id), 'none')
                       FROM invoices i LEFT JOIN invoice_lines l ON l.tenant = i.tenant AND l.invoice_id = i.id
                       WHERE i.tenant = %s AND i.id = %s GROUP BY i.id""",
                    (review.tenant, review.invoice_id),
                )
            ).fetchone()
        if old_total == new_total:
            return "consistent"

        explanation = await self.explain(review, currency, old_total, new_total, lines)
        async with self.rt.db.connection() as conn:
            await conn.execute(
                """UPDATE reviews SET status = 'pending', invoice_version = %s, old_total = %s, new_total = %s,
                          explanation = %s WHERE run_id = %s""",
                (version, old_total, new_total, explanation, run_id),
            )
            await audit.append(
                conn,
                review.tenant,
                "review.proposed",
                {"run_id": run_id, "invoice": review.invoice_id, "old": str(old_total), "new": str(new_total)},
            )
        return "pending"

    async def explain(
        self, review: ReviewInput, currency: str, old: Decimal, new: Decimal, lines: str
    ) -> str | None:
        """The model only words the explanation. The corrected amount is arithmetic, never model output."""
        prompt = (
            f"In one sentence, explain to an accountant why an invoice total should change from {old} to {new} "
            f"{currency}. Invoice lines: {lines}"
        )
        request = pipeline.ChatRequest(
            model=os.environ.get("AEGIS_WORKFLOW_MODEL") or "mock",
            messages=[{"role": "user", "content": prompt}],
        )
        try:
            result = await pipeline.complete(self.rt, Caller(review.tenant, "app", review.key_id), request)
        except pipeline.ApiError as error:
            raise ApplicationError(error.code, non_retryable=error.status < 500) from None
        return result.body["choices"][0]["message"]["content"]

    @activity.defn
    async def finish(self, run_id: str, outcome: str, decided_by: str | None) -> str:
        """Record the outcome and, if approved, correct the invoice. Safe to run more than once."""
        async with self.rt.db.connection() as conn:
            tenant, invoice_id, status, version, new_total = await (
                await conn.execute(
                    """SELECT tenant, invoice_id, status, invoice_version, new_total FROM reviews
                       WHERE run_id = %s FOR UPDATE""",
                    (run_id,),
                )
            ).fetchone()
            if status not in ("proposing", "pending"):
                return status  # An earlier attempt committed, but its answer was lost.
            if outcome == "approved":
                (current,) = await (
                    await conn.execute(
                        "SELECT version FROM invoices WHERE tenant = %s AND id = %s FOR UPDATE",
                        (tenant, invoice_id),
                    )
                ).fetchone()
                outcome = "applied" if current == version else "stale"
                if outcome == "applied":
                    await conn.execute(
                        "UPDATE invoices SET total = %s WHERE tenant = %s AND id = %s",
                        (new_total, tenant, invoice_id),
                    )
            await conn.execute(
                "UPDATE reviews SET status = %s, decided_by = %s WHERE run_id = %s", (outcome, decided_by, run_id)
            )
            await audit.append(
                conn, tenant, f"review.{outcome}", {"run_id": run_id, "invoice": invoice_id, "key": decided_by}
            )
        return outcome


def create_worker(client, rt: pipeline.Runtime) -> Worker:
    activities = Activities(rt)
    return Worker(
        client,
        task_queue=TASK_QUEUE,
        workflows=[InvoiceReview],
        activities=[activities.propose, activities.finish],
    )


async def main() -> None:
    async with pipeline.open_runtime() as rt:
        await create_worker(await connect_temporal(), rt).run()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
