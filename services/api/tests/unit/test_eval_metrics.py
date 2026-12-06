"""The evaluation suite's scoring functions."""

import math
from datetime import UTC, datetime

import pytest

from evals import metrics
from evals.suites import load_rag_cases, load_sql_cases

RANKED = ["b.md", "a.md", "c.md"]


def test_rank_metrics() -> None:
    assert metrics.first_rank(RANKED, "a.md") == 2
    assert metrics.first_rank(RANKED, "z.md") is None
    assert metrics.hit_at(RANKED, "a.md", 1) == 0.0
    assert metrics.hit_at(RANKED, "a.md", 2) == 1.0
    assert metrics.reciprocal_rank(RANKED, "a.md") == 0.5
    assert metrics.reciprocal_rank(RANKED, "z.md") == 0.0
    assert metrics.ndcg_at(RANKED, "b.md", 5) == 1.0
    assert metrics.ndcg_at(RANKED, "a.md", 5) == pytest.approx(1 / math.log2(3))
    assert metrics.ndcg_at(RANKED, "c.md", 2) == 0.0


def test_dedupe_keeps_first_positions() -> None:
    assert metrics.dedupe(["a", "b", "a", "c", "b"]) == ["a", "b", "c"]


@pytest.mark.parametrize(
    ("text", "expected", "found"),
    [
        ("Net income was $412 million.", ["412 million"], True),
        ("Wires over $10000 need two approvers", ["10,000"], True),
        ("Every 12  months", ["12 months"], True),
        ("Net income rose", ["412 million"], False),
        ("A and B", ["a", "b"], True),
        ("A only", ["a", "b"], False),
    ],
)
def test_contains_all(text: str, expected: list[str], found: bool) -> None:
    assert metrics.contains_all(text, expected) is found


def test_mean_and_percentile() -> None:
    assert metrics.mean([]) == 0.0
    assert metrics.mean([1.0, 2.0, 3.0]) == 2.0
    values = [float(v) for v in range(1, 101)]
    assert metrics.percentile(values, 50) == 50.0
    assert metrics.percentile(values, 95) == 95.0
    assert metrics.percentile([], 50) == 0.0


def test_same_result_is_lenient_about_shape_but_not_values() -> None:
    gold = [["retail", 300], ["corporate", 20]]
    assert metrics.same_result(gold, [[20, "corporate"], [300, "retail"]])  # order, columns
    assert metrics.same_result(gold, [["corporate", 20, 0.06], ["retail", 300, 0.94]])  # extra
    assert not metrics.same_result(gold, [["retail", 301], ["corporate", 20]])
    assert not metrics.same_result(gold, [["retail", 300]])
    # Two gold columns cannot both match the same result column.
    assert not metrics.same_result([[1, 1]], [[1, 9]])
    # Values must stay together in their rows, not only appear somewhere in the column.
    assert not metrics.same_result(gold, [["retail", 20], ["corporate", 300]])
    # Equal columns may be matched either way round.
    assert metrics.same_result([[5, 5], [7, 7]], [[7, 7], [5, 5]])
    assert metrics.same_result([], [])
    assert metrics.same_result([[1.004]], [[1.0]])  # money rounded to cents
    day = datetime(2026, 3, 1, tzinfo=UTC)
    assert metrics.same_result([[day, 4]], [["2026-03-01T00:00:00+00:00", 4]])


def test_datasets_are_well_formed() -> None:
    rag = load_rag_cases()
    assert len({c.id for c in rag}) == len(rag)
    assert all(c.expect for c in rag if c.doc)
    assert all(not c.expect for c in rag if c.category == "unanswerable")
    sql = load_sql_cases()
    assert len({c.id for c in sql}) == len(sql)
    assert all(c.gold.lower().startswith("select") for c in sql)
