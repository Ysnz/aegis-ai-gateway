"""Create an API key: python -m app.keys <tenant> [--role app|approver] [--budget USD]"""

import argparse
import hashlib
import os
import secrets
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import psycopg

DEFAULT_BUDGET_USD = Decimal(5)


@dataclass(frozen=True)
class Caller:
    tenant: str
    role: str
    key_id: str  # Start of the key's hash: names a key in the audit log without revealing it.


def hash_key(key: str) -> str:
    # Keys are 256-bit random values, so a fast hash is enough; slow hashes protect weak passwords.
    return hashlib.sha256(key.encode()).hexdigest()


def create_key(tenant: str, role: str = "app", budget: Decimal | None = None) -> str:
    """Add a key. Creates the tenant if needed; changes an existing budget only if one is given."""
    key = f"aegis_{secrets.token_urlsafe(32)}"
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute(
            """INSERT INTO tenants VALUES (%s, %s) ON CONFLICT (name) DO UPDATE
               SET daily_budget_usd = coalesce(%s, tenants.daily_budget_usd)""",
            (tenant, DEFAULT_BUDGET_USD if budget is None else budget, budget),
        )
        conn.execute("INSERT INTO api_keys VALUES (%s, %s, %s)", (hash_key(key), tenant, role))
        conn.execute(
            "SELECT append_audit(%s, 'key.created', jsonb_build_object('key', %s::text, 'role', %s::text))",
            (tenant, hash_key(key)[:12], role),
        )
    return key


async def find_caller(pool, key: str) -> Caller | None:
    key_hash = hash_key(key)
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT * FROM resolve_api_key(%s)", (key_hash,))).fetchone()
    return Caller(row[0], row[1], key_hash[:12]) if row else None


def usd(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not an amount: {value}") from None
    if not amount.is_finite() or amount < 0:
        raise argparse.ArgumentTypeError("budget must be zero or more")
    return amount


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m app.keys", description="Create an API key.")
    parser.add_argument("tenant")
    parser.add_argument("--role", choices=["app", "approver"], default="app")
    parser.add_argument("--budget", type=usd, help="daily budget in USD (new tenants get 5)")
    args = parser.parse_args()
    if not args.tenant.strip():
        parser.error("tenant must not be empty")
    print(create_key(args.tenant, args.role, args.budget))
