from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import psycopg
import pytest
from psycopg.rows import dict_row

from config.settings import get_settings
from desk.db.migrate import apply_migrations
from desk.db.pool import close_pool

TRUNCATE_TABLES = [
    "operational_alert_deliveries",
    "operational_alerts",
    "health_reports",
    "source_runs",
    "job_events",
    "alerts_sent",
    "dislocation_signals",
    "scores",
    "resolutions",
    "forecasts",
    "forecast_contracts",
    "agent_calls",
    "case_events",
    "cases",
    "macro_events",
    "consensus_snapshots",
    "option_surface_snapshots",
    "price_snapshots",
    "documents",
    "entity_aliases",
    "entities",
    "jobs",
]


def with_search_path(database_url: str, schema: str) -> str:
    parsed = urlparse(database_url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query["options"] = f"-csearch_path={schema},public"
    return urlunparse(parsed._replace(query=urlencode(query)))


@pytest.fixture(scope="session")
def db_schema() -> Iterator[str]:
    base_url = os.environ.get("DATABASE_URL", "postgresql://desk:desk@localhost:5432/desk")
    schema = "test_" + uuid.uuid4().hex
    try:
        with psycopg.connect(base_url, connect_timeout=2) as admin:
            admin.execute(f'CREATE SCHEMA "{schema}"')
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable for DB integration tests: {exc}")

    test_url = with_search_path(base_url, schema)
    previous_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = test_url
    get_settings.cache_clear()
    close_pool()
    apply_migrations()

    try:
        yield schema
    finally:
        close_pool()
        get_settings.cache_clear()
        if previous_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_url
        with psycopg.connect(base_url, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


@pytest.fixture
def conn(db_schema: str) -> Iterator[psycopg.Connection]:
    database_url = os.environ["DATABASE_URL"]
    with psycopg.connect(database_url, row_factory=dict_row) as connection:
        table_sql = ", ".join(TRUNCATE_TABLES)
        connection.execute(f"TRUNCATE {table_sql} RESTART IDENTITY CASCADE")
        connection.commit()
        yield connection
