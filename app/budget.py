"""Daily USD budget per tenant. Postgres is the only record of spend.

The worst-case cost is charged before a provider is called and corrected afterwards. If the process
dies in between, the charge stays: the provider may have billed us, so we over-count, never under-count.
"""

from datetime import date
from decimal import Decimal


async def reserve(pool, tenant: str, usd: Decimal) -> date | None:
    """Charge `usd` to today (UTC) if it fits. Returns the day charged, or None if it does not fit."""
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO daily_spend VALUES (%s, (now() AT TIME ZONE 'UTC')::date, 0) ON CONFLICT DO NOTHING",
            (tenant,),
        )
        # The row lock makes concurrent requests queue here, and each one re-checks the new total.
        row = await (
            await conn.execute(
                """UPDATE daily_spend s SET charged_usd = s.charged_usd + %(usd)s FROM tenants t
                   WHERE t.name = s.tenant AND s.tenant = %(tenant)s
                     AND s.day = (now() AT TIME ZONE 'UTC')::date
                     AND s.charged_usd + %(usd)s <= t.daily_budget_usd
                   RETURNING s.day""",
                {"usd": usd, "tenant": tenant},
            )
        ).fetchone()
    return row[0] if row else None


async def adjust(conn, tenant: str, day: date, usd: Decimal) -> None:
    """Add `usd` (usually negative) to the day that was charged, even if it is past midnight now."""
    await conn.execute(
        "UPDATE daily_spend SET charged_usd = charged_usd + %s WHERE tenant = %s AND day = %s",
        (usd, tenant, day),
    )
