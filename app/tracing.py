"""Optional Langfuse traces. Only masked text is sent, and a Langfuse outage never affects a request."""

import logging
import os
from decimal import Decimal

from langfuse import Langfuse, propagate_attributes

log = logging.getLogger(__name__)


class Tracer:
    def __init__(self) -> None:
        enabled = os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")
        self.client = Langfuse(timeout=5) if enabled else None

    def start(self, tenant: str, request_id: str, model: str, messages: list[dict]):
        if self.client is None:
            return None
        try:
            with propagate_attributes(user_id=tenant, trace_name="chat.completion"):
                return self.client.start_observation(
                    name="chat.completion",
                    as_type="generation",
                    model=model,
                    input=messages,
                    metadata={"request_id": request_id},
                )
        except Exception:
            log.exception("could not start a trace")
            return None

    def end(self, span, *, output: str | None, usage: tuple[int, int], usd: Decimal, attempts: list) -> None:
        if span is None:
            return
        try:
            span.update(
                output=output,
                usage_details={"input": usage[0], "output": usage[1]},
                cost_details={"total": float(usd)},
                metadata={"attempts": attempts},
                level="DEFAULT" if output is not None else "ERROR",
            )
            span.end()
        except Exception:
            log.exception("could not finish a trace")

    def close(self) -> None:
        if self.client is not None:
            self.client.shutdown()
