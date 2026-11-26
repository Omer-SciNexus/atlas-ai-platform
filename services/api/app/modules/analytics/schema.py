"""What the model is told about the analytics data, and what the SQL guard allows."""

from typing import Any

TABLES: dict[str, dict[str, str]] = {
    "customers": {
        "id": "integer, the customer number",
        "name": "text, the customer's name",
        "segment": "text: 'retail', 'small_business' or 'corporate'",
        "region": "text: 'Northeast', 'Southeast', 'Midwest', 'Southwest' or 'West'",
        "risk_rating": "text: 'low', 'medium' or 'high' (anti-money-laundering risk)",
        "joined_on": "date the customer joined",
    },
    "accounts": {
        "id": "integer, the account number",
        "customer_id": "integer, references customers.id",
        "product": "text: 'checking', 'savings', 'credit_card', 'mortgage' or 'business_loan'",
        "status": "text: 'open', 'closed' or 'frozen'",
        "opened_on": "date",
        "closed_on": "date, null while the account is not closed",
        "balance": "numeric, current balance in USD; for credit cards and loans, the amount owed",
        "credit_limit": "numeric, credit cards only, otherwise null",
    },
    "transactions": {
        "id": "bigint",
        "account_id": "integer, references accounts.id",
        "posted_at": "timestamptz, when the transaction was posted",
        "amount": "numeric in USD; negative = money out of the account, positive = money in",
        "currency": "char(3), always 'USD'",
        "category": (
            "text: 'groceries', 'dining', 'travel', 'utilities', 'rent', 'salary', 'transfer',"
            " 'shopping', 'healthcare', 'fees', 'interest', 'loan_payment'"
        ),
        "merchant": "text, null for transfers, salary and interest",
        "channel": "text: 'card', 'ach', 'wire', 'atm', 'branch' or 'online'",
        "is_flagged": "boolean, true when fraud monitoring flagged the transaction",
    },
}

ALLOWED_TABLES = frozenset(TABLES)
# Every table also has tenant_id; queries never need it (row-level security applies it),
# so the model is not told about it.
ALLOWED_COLUMNS = frozenset(c for columns in TABLES.values() for c in columns) | {"tenant_id"}


def schema_prompt() -> str:
    lines = []
    for table, columns in TABLES.items():
        lines.append(f"Table {table}:")
        lines.extend(f"  - {name}: {meaning}" for name, meaning in columns.items())
    return "\n".join(lines)


def schema_payload() -> list[dict[str, Any]]:
    return [
        {"table": table, "columns": [{"name": n, "description": d} for n, d in columns.items()]}
        for table, columns in TABLES.items()
    ]
