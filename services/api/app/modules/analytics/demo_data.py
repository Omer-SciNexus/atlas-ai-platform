"""Synthetic customers, accounts and transactions for the demo tenants.

Deterministic: the same seed always gives the same rows, so evaluation questions have
stable answers. All names are invented. Nothing here is real customer data.
"""

import datetime as dt
import random
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg

FIRST = [
    "Ana",
    "Ben",
    "Chen",
    "Dara",
    "Eli",
    "Fatima",
    "Gus",
    "Hana",
    "Ivan",
    "Jade",
    "Kofi",
    "Lena",
    "Mateo",
    "Nia",
    "Omar",
    "Priya",
    "Quinn",
    "Rosa",
    "Sam",
    "Tariq",
    "Uma",
    "Vera",
]
LAST = [
    "Abbott",
    "Baker",
    "Castillo",
    "Dimitrov",
    "Evans",
    "Fischer",
    "Garcia",
    "Haddad",
    "Ito",
    "Jensen",
    "Khan",
    "Lopez",
    "Moreau",
    "Nakamura",
    "Okafor",
    "Patel",
    "Rossi",
]
COMPANY = [
    "Harbor",
    "Summit",
    "Pinecrest",
    "Bluewater",
    "Ironwood",
    "Northgate",
    "Redline",
    "Silverleaf",
    "Granite",
    "Lakeside",
]
COMPANY_KIND = [
    "Logistics",
    "Dental",
    "Bakery",
    "Software",
    "Builders",
    "Farms",
    "Studio",
    "Motors",
    "Consulting",
    "Foods",
]
REGIONS = ["Northeast", "Southeast", "Midwest", "Southwest", "West"]
MERCHANTS: dict[str, list[str]] = {
    "groceries": ["FreshMart", "GreenGrocer", "Daily Basket"],
    "dining": ["Corner Bistro", "Noodle House", "Taco Stop", "Brew Cafe"],
    "travel": ["SkyJet Airlines", "Rail Express", "Stayhere Hotels"],
    "utilities": ["City Power", "AquaWorks", "FiberNet"],
    "shopping": ["MegaStore", "StyleHub", "TechZone", "BookNook"],
    "healthcare": ["Wellness Clinic", "CarePharmacy"],
    "rent": ["Oakview Properties", "Metro Leasing"],
}
SPEND_RANGE: dict[str, tuple[int, int]] = {
    "groceries": (15, 220),
    "dining": (8, 140),
    "travel": (60, 1400),
    "utilities": (40, 260),
    "shopping": (10, 600),
    "healthcare": (20, 450),
    "rent": (900, 3200),
}


@dataclass(frozen=True, slots=True)
class Size:
    customers: int
    months: int


ACME = (UUID("3f6c1c2e-8a4b-4f0e-9d51-2b7a6c1e0a01"), Size(customers=400, months=23), 7)
GLOBEX = (UUID("9b2d7e4a-1c3f-4a8b-b6e2-5d4f3a2c1b02"), Size(customers=120, months=12), 11)
END = dt.datetime(2026, 11, 28, 18, 0, tzinfo=dt.UTC)


def _money(value: float) -> Decimal:
    return Decimal(str(round(value, 2)))


def generate(tenant_id: UUID, size: Size, seed: int) -> dict[str, list[tuple[Any, ...]]]:
    rng = random.Random(seed)  # noqa: S311 - demo data, not security
    start = END - dt.timedelta(days=30 * size.months)
    customers: list[tuple[Any, ...]] = []
    accounts: list[tuple[Any, ...]] = []
    transactions: list[tuple[Any, ...]] = []
    account_id = 0
    tx_id = 0

    for customer_id in range(1, size.customers + 1):
        segment = rng.choices(["retail", "small_business", "corporate"], [75, 20, 5])[0]
        if segment == "retail":
            name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        else:
            name = f"{rng.choice(COMPANY)} {rng.choice(COMPANY_KIND)}"
            if segment == "corporate":
                name += " Inc."
        risk = rng.choices(["low", "medium", "high"], [80, 16, 4])[0]
        joined = (start - dt.timedelta(days=rng.randint(0, 2000))).date()
        customers.append((customer_id, tenant_id, name, segment, rng.choice(REGIONS), risk, joined))

        products = ["checking"]
        if rng.random() < 0.6:
            products.append("savings")
        if rng.random() < 0.45:
            products.append("credit_card")
        if segment == "retail" and rng.random() < 0.2:
            products.append("mortgage")
        if segment != "retail" and rng.random() < 0.5:
            products.append("business_loan")

        scale = {"retail": 1.0, "small_business": 6.0, "corporate": 40.0}[segment]
        for product in products:
            account_id += 1
            opened = max(joined, (start - dt.timedelta(days=rng.randint(0, 900))).date())
            status = rng.choices(["open", "closed", "frozen"], [92, 6, 2])[0]
            closed_on = (
                (END - dt.timedelta(days=rng.randint(5, 200))).date()
                if status == "closed"
                else None
            )
            limit = None
            if product == "checking":
                balance = rng.uniform(50, 9000) * scale
            elif product == "savings":
                balance = rng.uniform(200, 40000) * scale
            elif product == "credit_card":
                limit = rng.choice([2000, 5000, 10000, 15000, 25000]) * (1 if scale == 1 else 3)
                balance = rng.uniform(0, 0.8) * limit
            elif product == "mortgage":
                balance = rng.uniform(80_000, 520_000)
            else:
                balance = rng.uniform(20_000, 900_000) * (1 if segment == "small_business" else 5)
            accounts.append(
                (
                    account_id,
                    tenant_id,
                    customer_id,
                    product,
                    status,
                    opened,
                    closed_on,
                    _money(balance),
                    _money(limit) if limit else None,
                )
            )

            if product not in ("checking", "credit_card", "savings"):
                # One monthly payment on loans.
                for month in range(size.months):
                    tx_id += 1
                    posted = start + dt.timedelta(days=30 * month + 1, hours=9)
                    payment = balance * rng.uniform(0.004, 0.008)
                    transactions.append(
                        (
                            tx_id,
                            tenant_id,
                            account_id,
                            posted,
                            _money(payment),
                            "USD",
                            "loan_payment",
                            None,
                            "ach",
                            False,
                        )
                    )
                continue

            per_month = {"checking": 14, "credit_card": 18, "savings": 1}[product]
            for month in range(size.months):
                month_start = start + dt.timedelta(days=30 * month)
                if product == "savings":
                    tx_id += 1
                    transactions.append(
                        (
                            tx_id,
                            tenant_id,
                            account_id,
                            month_start + dt.timedelta(days=28),
                            _money(balance * 0.0035),
                            "USD",
                            "interest",
                            None,
                            "online",
                            False,
                        )
                    )
                    continue
                if product == "checking":
                    tx_id += 1
                    transactions.append(
                        (
                            tx_id,
                            tenant_id,
                            account_id,
                            month_start + dt.timedelta(days=1, hours=6),
                            _money(rng.uniform(2800, 7500) * scale),
                            "USD",
                            "salary",
                            None,
                            "ach",
                            False,
                        )
                    )
                for _ in range(rng.randint(per_month // 2, per_month)):
                    tx_id += 1
                    category = rng.choices(
                        [*SPEND_RANGE, "transfer", "fees"],
                        [24, 20, 6, 8, 18, 5, 3, 10, 6],
                    )[0]
                    if category == "rent" and product == "credit_card":
                        category = "shopping"
                    low, high = SPEND_RANGE.get(category, (20, 900))
                    amount = -rng.uniform(low, high) * (1 if scale == 1 else scale / 3)
                    if category == "fees":
                        amount = -rng.choice([2.5, 5.0, 12.0, 35.0])
                    merchant = rng.choice(MERCHANTS[category]) if category in MERCHANTS else None
                    channel = (
                        "card"
                        if product == "credit_card"
                        else rng.choices(
                            ["card", "online", "atm", "branch", "wire"], [60, 25, 8, 4, 3]
                        )[0]
                    )
                    if category == "transfer":
                        channel = rng.choice(["online", "wire", "ach"])
                    posted = month_start + dt.timedelta(
                        days=rng.randint(0, 29),
                        hours=rng.randint(7, 22),
                        minutes=rng.randint(0, 59),
                    )
                    flagged = rng.random() < (
                        0.002 if risk == "low" else 0.01 if risk == "medium" else 0.05
                    )
                    if flagged:
                        amount *= rng.uniform(3, 12)
                    transactions.append(
                        (
                            tx_id,
                            tenant_id,
                            account_id,
                            posted,
                            _money(amount),
                            "USD",
                            category,
                            merchant,
                            channel,
                            flagged,
                        )
                    )
    return {"customers": customers, "accounts": accounts, "transactions": transactions}


COLUMNS = {
    "customers": ["id", "tenant_id", "name", "segment", "region", "risk_rating", "joined_on"],
    "accounts": [
        "id",
        "tenant_id",
        "customer_id",
        "product",
        "status",
        "opened_on",
        "closed_on",
        "balance",
        "credit_limit",
    ],
    "transactions": [
        "id",
        "tenant_id",
        "account_id",
        "posted_at",
        "amount",
        "currency",
        "category",
        "merchant",
        "channel",
        "is_flagged",
    ],
}


async def load(conn: asyncpg.Connection, tenant_id: UUID, size: Size, seed: int) -> dict[str, int]:
    """Replace one tenant's analytics rows. ``conn`` is the owner role; runs in a transaction."""
    data = generate(tenant_id, size, seed)
    async with conn.transaction():
        await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_id))
        await conn.execute("DELETE FROM analytics.customers WHERE tenant_id = $1", tenant_id)
        for table in ("customers", "accounts", "transactions"):
            await conn.copy_records_to_table(
                table, schema_name="analytics", columns=COLUMNS[table], records=data[table]
            )
    return {table: len(rows) for table, rows in data.items()}
