import os
import uuid
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from app.keys import create_key

OWNER_URL = os.environ["OWNER_DATABASE_URL"]
DB_FILES = Path(__file__).parent.parent / "db"


def url_for(user: str, password: str, database: str) -> str:
    return psycopg.conninfo.make_conninfo(OWNER_URL, user=user, password=password, dbname=database)


@pytest.fixture(scope="session", autouse=True)
def database():
    """A throwaway database per pytest process, so suites can run side by side."""
    name = f"test_{uuid.uuid4().hex[:12]}"
    owner_url = psycopg.conninfo.make_conninfo(OWNER_URL, dbname=name)
    with psycopg.connect(OWNER_URL, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        with psycopg.connect(owner_url) as conn:
            for file in ("2-schema.sql", "3-demo.sql"):
                conn.execute((DB_FILES / file).read_text())
        os.environ["DATABASE_URL"] = url_for("aegis_app", os.environ["AEGIS_APP_PASSWORD"], name)
        os.environ["AUDIT_DATABASE_URL"] = url_for("aegis_audit", os.environ["AEGIS_AUDIT_PASSWORD"], name)
        os.environ["MCP_DATABASE_URL"] = url_for("aegis_mcp", os.environ["AEGIS_MCP_PASSWORD"], name)
        yield owner_url
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def owner(database):
    """A superuser connection, for looking behind the application's back."""
    with psycopg.connect(database, autocommit=True) as conn:
        yield conn


@pytest.fixture
def client(database):
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def tenant():
    return f"tenant-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def key(tenant):
    return create_key(tenant)


@pytest.fixture
def upstream(client, monkeypatch):
    """Replace the providers. Set `upstream.replies[host]`; calls are recorded in `upstream.requests`."""

    class Upstream:
        replies: dict = {}
        requests: list[httpx.Request] = []

    fake = Upstream()
    fake.replies, fake.requests = {}, []
    for name in ("OPENAI", "GEMINI", "OPENROUTER"):
        monkeypatch.setenv(f"{name}_API_KEY", f"{name.lower()}-key")
        monkeypatch.setenv(f"{name}_BASE_URL", f"http://{name.lower()}/v1")

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        reply = fake.replies.get(request.url.host, 200)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return httpx.Response(reply, json=chat_reply() if reply == 200 else {"error": "upstream-detail"})
        return reply

    client.app.state.rt.http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    client.portal.call(client.app.state.rt.redis.flushdb)
    return fake


def chat_reply(content="hi", finish="stop", usage=(10, 5), **message) -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": content, **message}, "finish_reason": finish}],
        "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1], "total_tokens": sum(usage)},
    }


def auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def chat(client, key, content="hello there", model="mock", **extra):
    body = {"model": model, "messages": [{"role": "user", "content": content}], **extra}
    return client.post("/v1/chat/completions", json=body, headers=auth(key))


def spent(owner, tenant) -> float:
    row = owner.execute("SELECT sum(charged_usd) FROM daily_spend WHERE tenant = %s", (tenant,)).fetchone()
    return row[0] or 0


def events(owner, tenant) -> list[tuple[str, dict]]:
    return owner.execute(
        "SELECT event, details FROM audit_log WHERE tenant = %s AND event <> 'key.created' ORDER BY id", (tenant,)
    ).fetchall()
