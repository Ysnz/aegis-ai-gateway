"""Read-only MCP server over stdio: python -m app.mcp_server, with an API key in AEGIS_API_KEY.

There is no SQL tool. Agents pick a table, columns and exact-match filters, and Postgres enforces the
same limits again: the role can only SELECT granted columns, in rows of the tenant that owns the key.
"""

import os
import sys
from contextlib import asynccontextmanager

import psycopg
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from psycopg import sql
from psycopg.rows import dict_row

from app import audit
from app.db import create_pool
from app.guardrails import Masker
from app.keys import hash_key

TABLES = {
    "invoices": ["id", "customer", "currency", "total", "status"],
    "invoice_lines": ["id", "invoice_id", "description", "quantity", "unit_price"],
}
# Free text is masked in the output, so a filter on it would confirm a guess of the hidden value.
NO_FILTER = {"customer", "description"}
MAX_ROWS = 100


@asynccontextmanager
async def lifespan(server: MCPServer):
    async with (
        create_pool("MCP_DATABASE_URL", 4) as server.reader,
        create_pool("AUDIT_DATABASE_URL", 4) as server.auditor,
    ):
        yield


server = MCPServer("aegis-readonly-db", lifespan=lifespan)


@asynccontextmanager
async def reading():
    """Yield (connection, tenant) in a read-only transaction that is bound to the caller's key."""
    key_hash = hash_key(os.environ.get("AEGIS_API_KEY", ""))
    async with server.reader.connection() as conn:
        await conn.execute("SET TRANSACTION READ ONLY")
        await conn.execute("SELECT set_config('app.key_hash', %s, true)", (key_hash,))
        row = await (await conn.execute("SELECT tenant, role FROM resolve_api_key(%s)", (key_hash,))).fetchone()
        yield conn, row[0] if row and row[1] == "app" else None


async def record(tenant: str | None, event: str, details: dict) -> None:
    async with server.auditor.connection() as conn:
        await audit.append(conn, tenant, event, details)


@server.tool()
async def list_tables() -> dict[str, list[str]]:
    """List the tables and columns that query_table can read."""
    async with reading() as (_, tenant):
        pass
    await record(tenant, "mcp.list_tables" if tenant else "mcp.refused", {})
    if tenant is None:
        raise ToolError("AEGIS_API_KEY is missing, unknown, or not an 'app' key")
    return TABLES


@server.tool()
async def query_table(
    table: str, columns: list[str] | None = None, filters: dict[str, str] | None = None, limit: int = 20
) -> list[dict]:
    """Read rows from one table. At most 100 rows.

    `filters` are exact matches, e.g. {"status": "open"}. Customer and description cannot be filtered.
    """
    columns, filters = columns or TABLES.get(table, []), filters or {}
    allowed = TABLES.get(table, [])
    async with reading() as (conn, tenant):
        problem = rows = None
        if tenant is None:
            problem = "AEGIS_API_KEY is missing, unknown, or not an 'app' key"
        elif table not in TABLES:
            problem = f"Unknown table. Available: {', '.join(TABLES)}"
        elif not set(columns) | set(filters) <= set(allowed):
            problem = f"Unknown column. Available: {', '.join(allowed)}"
        elif NO_FILTER & set(filters):
            problem = f"These columns cannot be filtered: {', '.join(sorted(NO_FILTER))}"
        elif not 1 <= limit <= MAX_ROWS:
            problem = f"limit must be between 1 and {MAX_ROWS}"
        else:
            query = sql.SQL("SELECT {} FROM {} WHERE {} ORDER BY id LIMIT {}").format(
                sql.SQL(", ").join(map(sql.Identifier, columns)),
                sql.Identifier(table),
                sql.SQL(" AND ").join(
                    [sql.SQL("true"), *(sql.SQL("{} = %s").format(sql.Identifier(c)) for c in filters)]
                ),
                sql.Literal(limit),
            )
            try:
                async with conn.cursor(row_factory=dict_row) as cursor:
                    rows = await (await cursor.execute(query, list(filters.values()))).fetchall()
            except psycopg.Error as error:
                await conn.rollback()
                problem = f"The database refused the query ({type(error).__name__})"
    # Names only: filter values may be personal data, and refused names are free text from the agent.
    if problem:
        await record(tenant, "mcp.refused", {"table": table if table in TABLES else None})
        raise ToolError(problem)
    await record(
        tenant, "mcp.query", {"table": table, "columns": columns, "filters": list(filters), "rows": len(rows)}
    )
    masker = Masker()
    return [
        {name: masker.mask(v) if isinstance(v, str) and name != "id" else str(v) for name, v in row.items()}
        for row in rows
    ]


if __name__ == "__main__":
    if not os.environ.get("AEGIS_API_KEY"):
        sys.exit("Set AEGIS_API_KEY to an API key of the tenant whose data the agent may read.")
    server.run("stdio")
