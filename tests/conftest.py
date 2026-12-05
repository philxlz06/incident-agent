import os

# Point P1's code at the agent's own database (port 5433), before anything imports it.
os.environ.setdefault("DATABASE_URL", "postgresql://runtime:runtime@localhost:5433/runtime")

import psycopg
import pytest_asyncio

from agent_runtime.db import DSN
from agent_runtime.migrate import migrate


@pytest_asyncio.fixture
async def conn():
    async with await psycopg.AsyncConnection.connect(DSN, autocommit=True) as conn:
        await migrate(conn)                               # create P1's tables if missing
        await conn.execute("TRUNCATE steps, approvals, runs")  # start every test clean
        yield conn