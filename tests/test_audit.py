import os
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from app.audit import GENESIS, verify

APPEND = "SELECT append_audit('demo', 'test', '{\"n\": 1, \"text\": \"ünï\"}')"


@pytest.fixture
def app_db(database):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        yield conn


@pytest.fixture(autouse=True)
def rows(owner):
    """Start each test with five rows, whatever the previous test did to the table."""
    with owner.transaction():
        owner.execute("ALTER TABLE audit_log DISABLE TRIGGER USER")
        owner.execute("TRUNCATE audit_log")
        owner.execute("ALTER TABLE audit_log ENABLE TRIGGER USER")
    for _ in range(5):
        owner.execute(APPEND)


def tamper(owner, statement):
    with owner.transaction():
        owner.execute("ALTER TABLE audit_log DISABLE TRIGGER USER")
        owner.execute(statement)
        owner.execute("ALTER TABLE audit_log ENABLE TRIGGER USER")


def test_intact_log_verifies(app_db):
    count, head = verify(app_db)
    assert count == 5 and head != GENESIS


def test_concurrent_writers_keep_one_chain(database, app_db):
    def write(_):
        with psycopg.connect(os.environ["AUDIT_DATABASE_URL"]) as conn:
            for _ in range(10):
                conn.execute(APPEND)
                conn.commit()

    with ThreadPoolExecutor(20) as threads:
        list(threads.map(write, range(20)))
    assert verify(app_db)[0] == 205


@pytest.mark.parametrize(
    "statement", ["UPDATE audit_log SET event = 'x'", "DELETE FROM audit_log", "TRUNCATE audit_log"]
)
def test_log_cannot_be_changed(owner, app_db, statement):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_db.execute(statement)
    with pytest.raises(psycopg.errors.RaiseException):  # Not even by the owner, while the triggers are on.
        owner.execute(statement)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_log SET details = '{\"n\": 2}' WHERE id = 3",
        "UPDATE audit_log SET tenant = 'other' WHERE id = 3",
        "UPDATE audit_log SET at = at + interval '1 microsecond' WHERE id = 3",
        "DELETE FROM audit_log WHERE id = 3",
        "DELETE FROM audit_log WHERE id = 1",
    ],
)
def test_tampering_is_detected(owner, app_db, statement):
    tamper(owner, statement)
    with pytest.raises(ValueError, match="altered|missing"):
        verify(app_db)


def test_expected_head_detects_a_cut_off_end(owner, app_db):
    _, head = verify(app_db)
    app_db.commit()
    tamper(owner, "DELETE FROM audit_log WHERE id = 5")
    assert verify(app_db)[0] == 4  # The shorter chain is valid on its own.
    with pytest.raises(ValueError, match="expected head"):
        verify(app_db, head)


def test_expected_head_accepts_later_rows(owner, app_db):
    _, head = verify(app_db)
    app_db.commit()
    owner.execute(APPEND)
    assert verify(app_db, head)[0] == 6
