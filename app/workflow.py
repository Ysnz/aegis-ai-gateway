"""Invoice review: propose a fix, wait for a person, then apply it. Survives crashes while it waits."""

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

TASK_QUEUE = "invoice-reviews"
DECISION_TIMEOUT = timedelta(days=7)


@dataclass(frozen=True)
class ReviewInput:
    tenant: str
    invoice_id: str
    key_id: str


@dataclass(frozen=True)
class DecisionInput:
    decision: str  # "approved" or "rejected"
    key_id: str


def workflow_id(tenant: str, invoice_id: str) -> str:
    """One id per invoice, so Temporal itself refuses a second open review."""
    # Escaped, so that tenant "a:b" with invoice "c" is not tenant "a" with invoice "b:c".
    tenant = tenant.replace("%", "%25").replace(":", "%3A")
    return f"invoice-review:{tenant}:{invoice_id}"


@workflow.defn
class InvoiceReview:
    def __init__(self) -> None:
        self.status = "proposing"
        self.decided_by: str | None = None

    @workflow.run
    async def run(self, review: ReviewInput) -> str:
        run_id = workflow.info().run_id
        try:
            self.status = await workflow.execute_activity(
                "propose",
                args=[run_id, review],
                result_type=str,
                start_to_close_timeout=timedelta(seconds=90),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except ActivityError:
            self.status = "failed"
        if self.status == "pending":
            try:
                await workflow.wait_condition(lambda: self.status != "pending", timeout=DECISION_TIMEOUT)
            except TimeoutError:
                self.status = "expired"
        # No attempt limit: once a person has decided, a database outage must only delay the result.
        self.status = await workflow.execute_activity(
            "finish",
            args=[run_id, review, self.status, self.decided_by],
            result_type=str,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_interval=timedelta(minutes=1)),
        )
        return self.status

    @workflow.update
    async def decide(self, decision: DecisionInput) -> None:
        self.status = decision.decision
        self.decided_by = decision.key_id

    @decide.validator
    def check_decide(self, decision: DecisionInput) -> None:
        if self.status != "pending":
            raise ValueError("This review is not waiting for a decision")
