"""Storage for uploaded files.

``BlobStore`` is the interface. ``LocalBlobStore`` writes to a directory, which the API and
the worker share. ``PostgresBlobStore`` keeps the bytes in the database, for hosting with no
shared disk (the free deploy, docs/adr/0017); its rows are behind row-level security like
every other tenant table. Keys are built only from UUIDs, so user input (file names) never
becomes part of a path.
"""

import asyncio
from pathlib import Path
from typing import Protocol
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import tenant_session
from app.modules.documents.models import DocumentBlob


class BlobNotFoundError(Exception):
    pass


def blob_key(tenant_id: UUID, document_id: UUID) -> str:
    return f"{tenant_id}/{document_id}"


class BlobStore(Protocol):
    async def put(self, key: str, data: bytes) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def delete(self, key: str) -> None: ...


class LocalBlobStore:
    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def _path(self, key: str) -> Path:
        path = (self._root / key).resolve()
        if not path.is_relative_to(self._root):
            raise ValueError("Blob key escapes the storage root")
        return path

    async def put(self, key: str, data: bytes) -> None:
        def write() -> None:
            path = self._path(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            # Write then rename, so a reader never sees a half-written file.
            temporary = path.with_name(path.name + ".tmp")
            temporary.write_bytes(data)
            temporary.replace(path)

        await asyncio.to_thread(write)

    async def get(self, key: str) -> bytes:
        def read() -> bytes:
            try:
                return self._path(key).read_bytes()
            except FileNotFoundError:
                raise BlobNotFoundError(key) from None

        return await asyncio.to_thread(read)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(lambda: self._path(key).unlink(missing_ok=True))


class PostgresBlobStore:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    @staticmethod
    def _parse(key: str) -> tuple[UUID, UUID]:
        tenant, _, document = key.partition("/")
        return UUID(tenant), UUID(document)

    async def put(self, key: str, data: bytes) -> None:
        tenant_id, document_id = self._parse(key)
        async with tenant_session(self._sessionmaker, tenant_id) as session:
            stmt = insert(DocumentBlob).values(
                tenant_id=tenant_id, document_id=document_id, data=data
            )
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=[DocumentBlob.document_id], set_={"data": stmt.excluded.data}
                )
            )

    async def get(self, key: str) -> bytes:
        tenant_id, document_id = self._parse(key)
        async with tenant_session(self._sessionmaker, tenant_id) as session:
            data = await session.scalar(
                select(DocumentBlob.data).where(DocumentBlob.document_id == document_id)
            )
        if data is None:
            raise BlobNotFoundError(key)
        return bytes(data)

    async def delete(self, key: str) -> None:
        tenant_id, document_id = self._parse(key)
        async with tenant_session(self._sessionmaker, tenant_id) as session:
            await session.execute(
                delete(DocumentBlob).where(DocumentBlob.document_id == document_id)
            )


def create_blob_store(
    settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]
) -> BlobStore:
    if settings.blob_store == "postgres":
        return PostgresBlobStore(sessionmaker)
    return LocalBlobStore(settings.blob_dir)
