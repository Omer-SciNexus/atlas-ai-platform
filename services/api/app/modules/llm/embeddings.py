"""Text embeddings behind one small interface.

``VoyageEmbedder`` is the real model. ``HashEmbedder`` needs no key and no network: it is
what local development and the test suite use, and it is refused in staging and production.
Both return unit-length vectors of ``EMBEDDING_DIMENSIONS`` numbers.
"""

import asyncio
import hashlib
import itertools
import math
import re
from array import array
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol

import httpx
import structlog

from app.core.config import Settings
from app.modules.documents.models import EMBEDDING_DIMENSIONS

log = structlog.get_logger(__name__)


class EmbeddingError(Exception):
    """The embedding provider failed after retries."""


class Embedder(Protocol):
    @property
    def model(self) -> str: ...

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


_WORD = re.compile(r"[a-z0-9]+")


class HashEmbedder:
    """Feature hashing: each word and word pair adds weight at a hashed position.

    Texts that share words get similar vectors, so retrieval works well enough to run the
    whole pipeline offline. It does not understand meaning ("revenue" and "sales" are
    unrelated to it), which is why it is not allowed outside local and test.
    """

    model = "hash-v1"

    def __init__(self, dimensions: int = EMBEDDING_DIMENSIONS) -> None:
        self._dimensions = dimensions

    def _embed(self, text: str) -> list[float]:
        words = _WORD.findall(text.lower())
        counts: dict[str, int] = {}
        for feature in [*words, *(f"{a} {b}" for a, b in itertools.pairwise(words))]:
            counts[feature] = counts.get(feature, 0) + 1

        vector = [0.0] * self._dimensions
        for feature, count in counts.items():
            digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self._dimensions
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign * (1.0 + math.log(count))

        norm = math.sqrt(sum(v * v for v in vector))
        if norm == 0.0:
            # pgvector's cosine distance is undefined for a zero vector.
            vector[0] = 1.0
            return vector
        return [v / norm for v in vector]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


# Voyage's free allowance without a payment method is about 3 requests and 10K tokens per
# minute. A batch is cut by an estimate of its tokens, so one request stays under that.
DEFAULT_BATCH_TOKENS = 8_000
# English averages about 4 characters per token. 3 leaves room for numbers, code and other
# languages, so the estimate errs on the high side.
CHARS_PER_TOKEN = 3


def estimate_tokens(text: str) -> int:
    return len(text) // CHARS_PER_TOKEN + 1


def token_batches(texts: Sequence[str], *, max_tokens: int, max_texts: int) -> list[range]:
    """Split ``texts`` into runs of positions, each under both limits.

    A single text over ``max_tokens`` gets a batch of its own; the provider truncates or
    rejects it, which is the same as sending it in any other batch.
    """
    batches: list[range] = []
    start, tokens = 0, 0
    for index, text in enumerate(texts):
        cost = estimate_tokens(text)
        if index > start and (tokens + cost > max_tokens or index - start >= max_texts):
            batches.append(range(start, index))
            start, tokens = index, 0
        tokens += cost
    if start < len(texts):
        batches.append(range(start, len(texts)))
    return batches


def parse_retry_after(value: str) -> float | None:
    """Seconds from a Retry-After header: a number of seconds or an HTTP date."""
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - datetime.now(UTC)).total_seconds()
    return seconds if math.isfinite(seconds) else None


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    attempts: int
    # First wait after a server error or a network failure; doubles with each attempt.
    backoff: float
    # First wait after a 429 without Retry-After. Free-tier limits are per minute, so a
    # short wait mostly earns another 429.
    rate_limit_backoff: float
    # No wait is longer than this, whatever Retry-After asks for.
    max_wait: float

    def delay(self, attempt: int, *, status: int | None, retry_after: str | None) -> float:
        """Seconds to wait after failed attempt number ``attempt`` (counted from 1)."""
        asked = parse_retry_after(retry_after) if retry_after is not None else None
        if asked is not None:
            return min(max(asked, 0.0), self.max_wait)
        base = self.rate_limit_backoff if status == 429 else self.backoff
        return float(min(base * 2 ** (attempt - 1), self.max_wait))


class VoyageEmbedder:
    """Voyage AI embeddings over HTTP.

    Documents and queries are embedded with different ``input_type`` values, as the model
    was trained for: a question and the passage that answers it are not worded alike.
    """

    URL = "https://api.voyageai.com/v1/embeddings"
    BATCH_SIZE = 64
    # Ingestion runs in the background and can wait out a per-minute rate limit.
    DOCUMENT_RETRY = RetryPolicy(attempts=6, backoff=2.0, rate_limit_backoff=20.0, max_wait=60.0)
    # A person is waiting on a query: give up quickly instead of holding the request.
    QUERY_RETRY = RetryPolicy(attempts=4, backoff=2.0, rate_limit_backoff=2.0, max_wait=10.0)
    # Document vectors kept in memory (about 4 KB each). When a job fails at a later batch,
    # its retry only pays for the batches that did not finish.
    CACHE_SIZE = 2048

    def __init__(
        self,
        api_key: str,
        model: str,
        client: httpx.AsyncClient,
        *,
        batch_tokens: int = DEFAULT_BATCH_TOKENS,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._client = client
        self._batch_tokens = batch_tokens
        self._cache: OrderedDict[bytes, array[float]] = OrderedDict()

    @property
    def model(self) -> str:
        return self._model

    async def _request(
        self, texts: Sequence[str], input_type: str, retry: RetryPolicy
    ) -> list[list[float]]:
        payload = {
            "input": list(texts),
            "model": self._model,
            "input_type": input_type,
            "output_dimension": EMBEDDING_DIMENSIONS,
        }
        for attempt in range(1, retry.attempts + 1):
            status: int | None = None
            retry_after: str | None = None
            try:
                response = await self._client.post(
                    self.URL,
                    json=payload,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    timeout=30.0,
                )
            except httpx.TransportError as exc:
                failure = type(exc).__name__
            else:
                if response.status_code == 200:
                    return self._vectors(response.json(), expected=len(texts))
                if response.status_code != 429 and response.status_code < 500:
                    # Our request is wrong (bad key, bad model): retrying cannot help.
                    raise EmbeddingError(f"Embedding request rejected: {response.status_code}")
                status = response.status_code
                retry_after = response.headers.get("retry-after")
                failure = str(status)
            if attempt < retry.attempts:
                wait = retry.delay(attempt, status=status, retry_after=retry_after)
                log.warning("embeddings.retry", attempt=attempt, failure=failure, wait=wait)
                await asyncio.sleep(wait)
            else:
                log.warning("embeddings.retry", attempt=attempt, failure=failure)
        raise EmbeddingError("Embedding provider unavailable")

    @staticmethod
    def _vectors(body: Any, *, expected: int) -> list[list[float]]:
        try:
            rows = sorted(body["data"], key=lambda row: row["index"])
            vectors = [[float(v) for v in row["embedding"]] for row in rows]
        except (KeyError, TypeError, ValueError) as exc:
            raise EmbeddingError("Unexpected embedding response") from exc
        if len(vectors) != expected or any(len(v) != EMBEDDING_DIMENSIONS for v in vectors):
            raise EmbeddingError("Embedding response has the wrong shape")
        return vectors

    @staticmethod
    def _cache_key(text: str) -> bytes:
        return hashlib.blake2b(text.encode(), digest_size=16).digest()

    def _remember(self, key: bytes, vector: list[float]) -> None:
        # Stored as 32-bit floats, the precision pgvector keeps anyway.
        self._cache[key] = array("f", vector)
        self._cache.move_to_end(key)
        while len(self._cache) > self.CACHE_SIZE:
            self._cache.popitem(last=False)

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        keys = [self._cache_key(t) for t in texts]
        vectors: dict[int, list[float]] = {}
        for index, key in enumerate(keys):
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                vectors[index] = cached.tolist()
        missing = [i for i in range(len(texts)) if i not in vectors]
        missing_texts = [texts[i] for i in missing]
        batches = token_batches(
            missing_texts, max_tokens=self._batch_tokens, max_texts=self.BATCH_SIZE
        )
        for batch in batches:
            embedded = await self._request(
                [missing_texts[i] for i in batch], "document", self.DOCUMENT_RETRY
            )
            # Kept as each batch finishes: if a later batch fails, these are not paid twice.
            for i, vector in zip(batch, embedded, strict=True):
                vectors[missing[i]] = vector
                self._remember(keys[missing[i]], vector)
        return [vectors[i] for i in range(len(texts))]

    async def embed_query(self, text: str) -> list[float]:
        return (await self._request([text], "query", self.QUERY_RETRY))[0]


def create_embedder(settings: Settings, client: httpx.AsyncClient) -> Embedder:
    if settings.embedding_provider == "voyage":
        if settings.voyage_api_key is None:  # also checked when settings load
            raise ValueError("ATLAS_VOYAGE_API_KEY is not set")
        return VoyageEmbedder(
            settings.voyage_api_key.get_secret_value(), settings.embedding_model, client
        )
    return HashEmbedder()
