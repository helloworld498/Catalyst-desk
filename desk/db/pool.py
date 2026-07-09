from collections.abc import Iterator
from contextlib import contextmanager

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from config.settings import get_settings

_POOL: ConnectionPool | None = None


def get_pool() -> ConnectionPool:
    global _POOL
    if _POOL is None:
        settings = get_settings()
        _POOL = ConnectionPool(
            conninfo=settings.database_url,
            min_size=1,
            max_size=5,
            kwargs={"autocommit": False, "row_factory": dict_row},
            open=True,
        )
    return _POOL


@contextmanager
def connection() -> Iterator[Connection]:
    with get_pool().connection() as conn:
        yield conn


def close_pool() -> None:
    global _POOL
    if _POOL is not None:
        _POOL.close()
        _POOL = None
