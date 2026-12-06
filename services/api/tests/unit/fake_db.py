"""A stand-in for the async sessionmaker, for unit tests of handlers that use the database.

It counts open sessions, so a test can check that no connection is held while a model is
called, and keeps what each transaction added: committed objects (for example audit events)
go to ``committed``, those of a rolled-back transaction to ``rolled_back``.
"""

from dataclasses import dataclass, field
from types import TracebackType
from typing import Any


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def first(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class _Scalars:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def all(self) -> list[Any]:
        return list(self._items)

    def one(self) -> Any:
        assert len(self._items) == 1
        return self._items[0]


@dataclass
class FakeDb:
    # The status the tenant check reads; None means the tenant has no row.
    tenant_status: str | None = "active"
    # What session.get returns, by model class.
    rows: dict[type, Any] = field(default_factory=dict)
    # What session.scalars(...).all() returns, by the first table name in the statement.
    lists: dict[str, list[Any]] = field(default_factory=dict)
    # Returned by session.scalar, in order (None once used up).
    scalars: list[Any] = field(default_factory=list)
    open_sessions: int = 0
    sessions_opened: int = 0
    committed: list[Any] = field(default_factory=list)
    rolled_back: list[Any] = field(default_factory=list)
    statements: list[str] = field(default_factory=list)

    def __call__(self) -> "FakeSession":
        return FakeSession(self)

    def committed_actions(self) -> list[str]:
        return [o.action for o in self.committed if hasattr(o, "action")]


class _Transaction:
    def __init__(self, session: "FakeSession") -> None:
        self._session = session

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        target = self._session.db.committed if exc_type is None else self._session.db.rolled_back
        target.extend(self._session.added)


class FakeSession:
    def __init__(self, db: FakeDb) -> None:
        self.db = db
        self.added: list[Any] = []

    async def __aenter__(self) -> "FakeSession":
        self.db.open_sessions += 1
        self.db.sessions_opened += 1
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.db.open_sessions -= 1

    def begin(self) -> _Transaction:
        return _Transaction(self)

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(statement)
        self.db.statements.append(sql)
        if "FROM tenants" in sql:
            status = self.db.tenant_status
            return _Result([] if status is None else [(status,)])
        return _Result([])

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        return None

    async def get(self, model: type, ident: Any, **kwargs: Any) -> Any:
        return self.db.rows.get(model)

    async def scalars(self, statement: Any) -> _Scalars:
        sql = str(statement)
        for table, items in self.db.lists.items():
            if f"FROM {table}" in sql:
                return _Scalars(items)
        return _Scalars([])

    async def scalar(self, statement: Any) -> Any:
        return self.db.scalars.pop(0) if self.db.scalars else None
