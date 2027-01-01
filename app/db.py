import os

from psycopg_pool import AsyncConnectionPool


def create_pool(env: str = "DATABASE_URL", max_size: int = 20) -> AsyncConnectionPool:
    """Return a closed pool; use it with `async with`. Waiting over 3 s for a connection is an outage."""
    return AsyncConnectionPool(
        os.environ[env],
        min_size=1,
        max_size=max_size,
        timeout=3,
        open=False,
        check=AsyncConnectionPool.check_connection,
    )
