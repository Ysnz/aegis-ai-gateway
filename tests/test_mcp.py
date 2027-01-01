import json
import os

import psycopg
import pytest
from conftest import events
from mcp import Client, MCPError

from app.keys import create_key, hash_key
from app.mcp_server import server


@pytest.fixture
def anyio_backend():
    return "asyncio"


pytestmark = pytest.mark.anyio


@pytest.fixture
def demo_key(monkeypatch):
    monkeypatch.setenv("AEGIS_API_KEY", create_key("demo"))


async def ask(tool, **arguments):
    """Return (is_error, parsed content)."""
    async with Client(server) as session:
        result = await session.call_tool(tool, arguments)
    if result.is_error:
        return True, result.content[0].text
    data = result.structured_content
    return False, data.get("result", data) if isinstance(data, dict) else data


async def test_reads_allowed_columns_of_own_rows(demo_key, owner):
    failed, rows = await ask("query_table", table="invoices")
    assert not failed
    assert [row["id"] for row in rows] == ["INV-1001", "INV-1002"]
    assert set(rows[0]) == {"id", "customer", "currency", "total", "status"}
    event, details = events(owner, "demo")[-1]
    assert event == "mcp.query" and details["rows"] == 2


async def test_filters_and_columns(demo_key, owner):
    failed, rows = await ask(
        "query_table", table="invoice_lines", columns=["description"], filters={"invoice_id": "INV-1002"}
    )
    assert (failed, rows) == (False, [{"description": "Licences"}])
    assert "INV-1002" not in json.dumps(events(owner, "demo")[-1][1])


async def test_lists_tables(demo_key, owner):
    failed, tables = await ask("list_tables")
    assert events(owner, "demo")[-1][0] == "mcp.list_tables"
    assert not failed and set(tables) == {"invoices", "invoice_lines"}


@pytest.mark.parametrize(
    "arguments",
    [
        {"table": "api_keys"},
        {"table": "invoices; DROP TABLE invoices"},
        {"table": "invoices", "columns": ["customer_email"]},
        {"table": "invoices", "filters": {"customer_email": "x"}},
        {"table": "invoices", "filters": {"total": "not a number"}},
        {"table": "invoices", "filters": {"customer": "Northwind"}},
        {"table": "invoices", "limit": 101},
        {"table": "invoices", "limit": 0},
    ],
)
async def test_refusals_are_audited(demo_key, owner, arguments):
    failed, text = await ask("query_table", **arguments)
    assert failed and any(hint in text for hint in ("Available", "limit must", "refused", "cannot be filtered"))
    assert events(owner, "demo")[-1][0] == "mcp.refused"


@pytest.mark.parametrize("role", [None, "approver"])
async def test_other_keys_get_nothing(monkeypatch, owner, role):
    monkeypatch.setenv("AEGIS_API_KEY", create_key("demo", role=role) if role else "wrong")
    for tool, arguments in (("query_table", {"table": "invoices"}), ("list_tables", {})):
        failed, text = await ask(tool, **arguments)
        assert failed and "Northwind" not in text
        assert owner.execute("SELECT event FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()[0] == "mcp.refused"


async def test_no_audit_no_rows(demo_key, monkeypatch):
    monkeypatch.setenv("AUDIT_DATABASE_URL", os.environ["MCP_DATABASE_URL"])  # may not write audit rows
    try:
        failed, text = await ask("query_table", table="invoices")
    except MCPError as error:
        failed, text = True, str(error)
    assert failed and "Northwind" not in text


# The database enforces the same limits, whatever the server's code does.


@pytest.fixture
def raw(database):
    with psycopg.connect(os.environ["MCP_DATABASE_URL"], autocommit=True) as conn:
        conn.execute("SET default_transaction_read_only = off")  # A hostile session would do this first.
        yield conn


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO invoices VALUES ('x', 'demo', 'x', 'x', 'EUR', 1)",
        "UPDATE invoices SET total = 0",
        "DELETE FROM invoice_lines",
        "TRUNCATE invoices",
        "CREATE TABLE stolen (x int)",
        "CREATE TEMPORARY TABLE stolen (x int)",
        "SELECT lo_create(0)",
        "SELECT lo_from_bytea(0, 'x')",
        "SELECT customer_email FROM invoices",
        "SELECT * FROM api_keys",
        "SELECT * FROM tenants",
        "SELECT * FROM audit_log",
        "SELECT * FROM reviews",
        "SELECT append_audit('demo', 'forged', '{}')",
    ],
)
def test_role_cannot(raw, statement):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        raw.execute(statement)


def test_role_sees_rows_only_with_a_key(raw):
    count = "SELECT count(id) FROM invoices"
    assert raw.execute(count).fetchone()[0] == 0
    raw.execute("SELECT set_config('app.key_hash', %s, false)", (hash_key(create_key("other")),))
    assert raw.execute(count).fetchone()[0] == 1
    raw.execute("SELECT set_config('app.key_hash', %s, false)", (hash_key(create_key("other", role="approver")),))
    assert raw.execute(count).fetchone()[0] == 0
