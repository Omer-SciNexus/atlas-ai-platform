"""Load synthetic customers, accounts and transactions for the demo tenants.

Run with the owner role, after migrations and seed.py:  uv run python scripts/seed_analytics.py
Idempotent: each run replaces the demo tenants' analytics rows with the same data.
"""

import asyncio

import asyncpg

from app.core.config import get_settings
from app.modules.analytics.demo_data import ACME, GLOBEX, load


async def main() -> None:
    url = get_settings().migration_database_url.get_secret_value()
    conn = await asyncpg.connect(url.replace("postgresql+asyncpg://", "postgresql://"))
    try:
        for tenant_id, size, seed in (ACME, GLOBEX):
            counts = await load(conn, tenant_id, size, seed)
            print(f"{tenant_id}: " + ", ".join(f"{n} {t}" for t, n in counts.items()))
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
