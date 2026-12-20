"""Migrations are the schema's source of truth: they must match the code exactly."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("alembic", reason="optional 'server' extra not installed")
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from livedesk.server.db import metadata
from livedesk.server.migrate import downgrade, upgrade

# LIVEDESK_TEST_POSTGRES_URL (e.g. postgresql+asyncpg://...) also runs these on PostgreSQL.
URLS = ["sqlite"] + (["postgres"] if os.environ.get("LIVEDESK_TEST_POSTGRES_URL") else [])


def url_for(kind: str, tmp_path: Path) -> str:
    if kind == "postgres":
        return os.environ["LIVEDESK_TEST_POSTGRES_URL"]
    return f"sqlite+aiosqlite:///{tmp_path / 'm.db'}"


async def inspect_db(url: str, fn: Any) -> Any:
    engine = create_async_engine(url)
    async with engine.connect() as conn:
        result = await conn.run_sync(fn)
    await engine.dispose()
    return result


@pytest.mark.parametrize("kind", URLS)
def test_upgrade_matches_the_code_and_downgrade_removes_everything(
    kind: str, tmp_path: Path
) -> None:
    url = url_for(kind, tmp_path)
    downgrade(url, "base")  # clean slate (no-op on a fresh database)
    upgrade(url)

    def diff(conn: Any) -> list[Any]:
        return list(compare_metadata(MigrationContext.configure(conn), metadata))

    assert asyncio.run(inspect_db(url, diff)) == []
    downgrade(url, "base")

    def tables(conn: Any) -> set[str]:
        return set(inspect(conn).get_table_names()) - {"alembic_version"}

    assert asyncio.run(inspect_db(url, tables)) == set()
