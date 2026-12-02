"""/v1/ask and /v1/search hold no database connection while a model or a service works.

The embedder, the reranker and the answer model wait on the network for seconds. These tests
replace them with probes that note how many sessions are open when they run, and use a fake
session factory (``tests.unit.fake_db``) that keeps what each transaction committed.
"""

import json
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.modules.conversations.models import Conversation, ConversationMessage
from app.modules.gateway.counters import MemoryCounterStore
from app.modules.gateway.gateway import Gateway, UsageRecorder
from app.modules.llm.answers import AnswerEvent, Citation, Finished, Passage, TextDelta
from app.modules.retrieval.rerank import Ranked
from app.modules.retrieval.service import Retriever
from app.modules.retrieval.store import SearchHit
from tests.support import FakeIdP, make_settings
from tests.unit.fake_db import FakeDb

TENANT = uuid.uuid4()
CONVERSATION = uuid.uuid4()
TEXT = "Net interest income rose 12 percent to 4.2 billion in 2025."


class Probes:
    """Open sessions seen by each network-bound step, in the order the steps ran."""

    def __init__(self, db: FakeDb) -> None:
        self.db = db
        self.seen: list[tuple[str, int]] = []

    def note(self, step: str) -> None:
        self.seen.append((step, self.db.open_sessions))


class ProbeEmbedder:
    model = "probe"

    def __init__(self, probes: Probes) -> None:
        self.probes = probes

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        raise NotImplementedError

    async def embed_query(self, text: str) -> list[float]:
        self.probes.note("embed")
        return [1.0]


class ProbeStore:
    def __init__(self, probes: Probes) -> None:
        self.probes = probes
        self.hit = SearchHit(
            chunk_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            document_title="10-K 2025",
            ordinal=0,
            content=TEXT,
            heading=None,
            page=3,
            char_start=0,
            char_end=len(TEXT),
            score=0.9,
        )

    async def replace_document(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError

    async def search(self, session: Any, embedding: Any, **kwargs: Any) -> list[SearchHit]:
        self.probes.note("vector search")
        return [self.hit]

    async def keyword_search(self, session: Any, query: str, *, top_k: int) -> list[SearchHit]:
        self.probes.note("keyword search")
        return [self.hit]


class ProbeReranker:
    model = "probe-rerank"

    def __init__(self, probes: Probes) -> None:
        self.probes = probes

    async def rerank(self, query: str, passages: Sequence[str], *, top_k: int) -> list[Ranked]:
        self.probes.note("rerank")
        return [Ranked(0, 0.99)]


class ProbeAnswers:
    def __init__(self, probes: Probes) -> None:
        self.probes = probes
        self.questions: list[str] = []

    async def stream_answer(
        self, question: str, passages: Sequence[Passage]
    ) -> AsyncIterator[AnswerEvent]:
        self.probes.note("model")
        self.questions.append(question)
        yield TextDelta(0, "Income rose 12 percent.")
        yield Citation(segment=0, passage_index=0, cited_text=TEXT[:35], start_char=0, end_char=35)
        yield Finished("probe-model", "stop", input_tokens=10, output_tokens=5)


class Setup:
    def __init__(
        self, client: TestClient, idp: FakeIdP, db: FakeDb, probes: Probes, answers: ProbeAnswers
    ) -> None:
        self.client = client
        self.idp = idp
        self.db = db
        self.probes = probes
        self.answers = answers

    def auth(self) -> dict[str, str]:
        token = self.idp.token(sub="dana", tenant_id=TENANT, roles=["editor"])
        return {"Authorization": f"Bearer {token}"}

    def messages(self) -> list[ConversationMessage]:
        return [o for o in self.db.committed if isinstance(o, ConversationMessage)]


@pytest.fixture
def make_setup() -> Iterator[Any]:
    clients: list[TestClient] = []

    def build(**overrides: Any) -> Setup:
        values: dict[str, Any] = {"redis_url": "", "gateway_daily_token_budget": 0}
        values.update(overrides)
        settings = make_settings(**values)
        idp = FakeIdP()
        app = create_app(settings)
        app.state.token_verifier = idp.verifier(settings)
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        db = FakeDb(
            rows={
                Conversation: Conversation(
                    id=CONVERSATION, tenant_id=TENANT, owner_sub="dana", title="Income"
                )
            },
            lists={
                "conversation_messages": [
                    ConversationMessage(role="user", content="How did income change?"),
                    ConversationMessage(role="assistant", content="It rose 12 percent."),
                ]
            },
        )
        probes = Probes(db)
        answers = ProbeAnswers(probes)
        app.state.sessionmaker = db
        app.state.retriever = Retriever(
            ProbeEmbedder(probes), ProbeStore(probes), ProbeReranker(probes)
        )
        app.state.gateway = Gateway(
            settings=settings,
            counters=MemoryCounterStore(),
            usage=UsageRecorder(db),  # type: ignore[arg-type]
            routes={},
            answer_chain=[("probe", answers)],
        )
        return Setup(client, idp, db, probes, answers)

    yield build
    for client in clients:
        client.__exit__(None, None, None)


# The embedding, the rerank and the model run with no session open; the searches with one.
EXPECTED = [
    ("embed", 0),
    ("vector search", 1),
    ("keyword search", 1),
    ("rerank", 0),
    ("model", 0),
]


def test_a_question_holds_no_connection_while_services_and_the_model_work(
    make_setup: Any,
) -> None:
    setup = make_setup()
    ask = {"question": "And the year before?", "conversation_id": str(CONVERSATION)}
    resp = setup.client.post("/v1/ask", json={**ask, "stream": False}, headers=setup.auth())
    assert resp.status_code == 200, resp.text
    assert resp.json()["grounded"] is True
    assert setup.probes.seen == EXPECTED
    assert setup.db.open_sessions == 0
    assert setup.db.committed_actions() == ["rag.asked"]
    # The question, then the answer, each in a transaction of its own.
    assert [m.role for m in setup.messages()] == ["user", "assistant"]


def test_a_streamed_answer_holds_no_connection_either(make_setup: Any) -> None:
    setup = make_setup()
    ask = {"question": "And the year before?", "conversation_id": str(CONVERSATION)}
    resp = setup.client.post("/v1/ask", json=ask, headers=setup.auth())
    assert resp.status_code == 200, resp.text
    assert "event: done" in resp.text
    assert setup.probes.seen == EXPECTED
    assert [m.role for m in setup.messages()] == ["user", "assistant"]


def test_save_false_stores_nothing_also_when_continuing_a_conversation(make_setup: Any) -> None:
    setup = make_setup()
    resp = setup.client.post(
        "/v1/ask",
        json={
            "question": "And the year before?",
            "conversation_id": str(CONVERSATION),
            "save": False,
            "stream": False,
        },
        headers=setup.auth(),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["conversation_id"] is None
    assert setup.messages() == []
    audit = [o for o in setup.db.committed if getattr(o, "action", None) == "rag.asked"]
    assert audit[0].resource_id == str(CONVERSATION)  # asked in that conversation
    assert audit[0].details["saved"] is False


def test_a_saved_follow_up_is_added_to_its_conversation(make_setup: Any) -> None:
    setup = make_setup()
    resp = setup.client.post(
        "/v1/ask",
        json={"question": "And the year before?", "conversation_id": str(CONVERSATION)},
        headers=setup.auth(),
    )
    assert resp.status_code == 200, resp.text
    events = [block.split("\n") for block in resp.text.strip().split("\n\n")]
    first = json.loads(events[0][1].removeprefix("data: "))
    assert first["conversation_id"] == str(CONVERSATION)
    messages = setup.messages()
    assert [m.role for m in messages] == ["user", "assistant"]
    assert {m.conversation_id for m in messages} == {CONVERSATION}


def test_an_unknown_conversation_is_refused_before_the_rate_limit_counts(
    make_setup: Any,
) -> None:
    setup = make_setup(gateway_user_requests_per_minute=1)
    setup.db.rows = {}
    missing = {"question": "q", "conversation_id": str(uuid.uuid4()), "stream": False}
    assert setup.client.post("/v1/ask", json=missing, headers=setup.auth()).status_code == 404
    assert setup.probes.seen == []
    ask = {"question": "q", "stream": False, "save": False}
    assert setup.client.post("/v1/ask", json=ask, headers=setup.auth()).status_code == 200
    assert setup.client.post("/v1/ask", json=ask, headers=setup.auth()).status_code == 429


def test_search_is_rate_limited_and_holds_a_connection_only_to_search(make_setup: Any) -> None:
    setup = make_setup(gateway_search_requests_per_minute=1)
    first = setup.client.post("/v1/search", json={"query": "income"}, headers=setup.auth())
    assert first.status_code == 200, first.text
    assert first.json()["reranked"] is True
    assert setup.probes.seen == EXPECTED[:-1]
    again = setup.client.post("/v1/search", json={"query": "income"}, headers=setup.auth())
    assert again.status_code == 429
    assert int(again.headers["retry-after"]) >= 1
