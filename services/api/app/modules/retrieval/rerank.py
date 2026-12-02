"""Reranking: score each candidate passage against the question, together.

An embedding is computed for the question and the passage separately, so it can only say
they are about similar things. A reranker (a cross-encoder) reads the question and one
passage at once and scores whether the passage answers it. It is too slow to run over a
whole corpus, so it reorders the few dozen candidates the searches found.

``VoyageReranker`` uses Voyage AI's rerank models, covered by the same free allowance and
key as the embeddings. Without a reranker the fused order is kept.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx
import structlog

from app.core.config import Settings

log = structlog.get_logger(__name__)


class RerankError(Exception):
    """The reranker failed. Retrieval falls back to the fused order."""


@dataclass(frozen=True, slots=True)
class Ranked:
    index: int  # position in the list that was passed in
    score: float


class Reranker(Protocol):
    @property
    def model(self) -> str: ...

    async def rerank(self, query: str, passages: Sequence[str], *, top_k: int) -> list[Ranked]:
        """Best first, at most ``top_k``."""
        ...


class VoyageReranker:
    URL = "https://api.voyageai.com/v1/rerank"

    # A rerank of 30 passages normally takes well under a second. Past this the fused order
    # is used instead: waiting longer would add the delay to every question while Voyage is
    # slow, for a small gain in order.
    TIMEOUT_SECONDS = 3.0

    def __init__(
        self,
        api_key: str,
        model: str,
        client: httpx.AsyncClient,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._client = client
        self._timeout = timeout

    @property
    def model(self) -> str:
        return self._model

    async def rerank(self, query: str, passages: Sequence[str], *, top_k: int) -> list[Ranked]:
        if not passages:
            return []
        try:
            response = await self._client.post(
                self.URL,
                json={
                    "query": query,
                    "documents": list(passages),
                    "model": self._model,
                    "top_k": min(top_k, len(passages)),
                    # Long passages are cut to the model's window instead of failing.
                    "truncation": True,
                },
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=self._timeout,
            )
        except httpx.TransportError as exc:  # a timeout is a transport error too
            raise RerankError(type(exc).__name__) from exc
        if response.status_code != 200:
            raise RerankError(f"status {response.status_code}")
        try:
            rows = response.json()["data"]
            ranked = [Ranked(int(r["index"]), float(r["relevance_score"])) for r in rows]
        except (KeyError, TypeError, ValueError) as exc:
            raise RerankError("unexpected response") from exc
        if any(not 0 <= r.index < len(passages) for r in ranked):
            raise RerankError("index out of range")
        return sorted(ranked, key=lambda r: r.score, reverse=True)[:top_k]


def create_reranker(settings: Settings, client: httpx.AsyncClient) -> Reranker | None:
    if settings.rerank_provider == "voyage":
        if settings.voyage_api_key is None:  # also checked when settings load
            raise ValueError("ATLAS_VOYAGE_API_KEY is not set")
        return VoyageReranker(
            settings.voyage_api_key.get_secret_value(), settings.rerank_model, client
        )
    return None
