"""Append-only audit log. Check it with: python -m app.audit [--expected-head HASH]

Each row's hash covers the row and the previous hash, so editing or removing a row breaks the chain.
Someone who controls the database could rebuild the whole chain or cut off its end. To detect that,
store the head hash outside the database and pass it back with --expected-head.
"""

import argparse
import hashlib
import os
import sys

import psycopg
from psycopg.types.json import Jsonb

GENESIS = "0" * 64
# The same text as in append_audit(). Built here from the table: a view could be swapped for one that hides edits.
ROWS = """
    SELECT id, prev_hash, hash,
           jsonb_build_array(prev_hash, id, to_char(at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'),
                             tenant, event, details)::text
    FROM public.audit_log ORDER BY id"""


async def append(conn, tenant: str | None, event: str, details: dict) -> None:
    """Write one row. Call it last in a transaction: it holds a lock until commit."""
    await conn.execute("SELECT append_audit(%s, %s, %s)", (tenant, event, Jsonb(details)))


def verify(conn: psycopg.Connection, expected_head: str | None = None) -> tuple[int, str]:
    """Return (rows, head hash), or raise ValueError naming the first problem."""
    count, head, found = 0, GENESIS, expected_head is None
    with conn.cursor(name="audit") as cursor:
        cursor.execute(ROWS)
        for row_id, prev_hash, row_hash, canonical in cursor:
            count += 1
            if row_id != count:
                raise ValueError(f"row {count} is missing")
            if prev_hash != head or row_hash != hashlib.sha256(canonical.encode()).hexdigest():
                raise ValueError(f"row {row_id} was altered")
            head = row_hash
            found = found or head == expected_head
    if not found:
        raise ValueError("the expected head is not in the chain: rows were removed or rewritten")
    return count, head


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m app.audit", description="Verify the audit log.")
    parser.add_argument("--expected-head", help="a head hash printed by an earlier run")
    args = parser.parse_args()
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        try:
            rows, head_hash = verify(connection, args.expected_head)
        except ValueError as error:
            sys.exit(f"AUDIT LOG BROKEN: {error}")
    print(f"ok: {rows} rows, head {head_hash}")
